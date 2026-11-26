"""Typer command-line interface."""

from __future__ import annotations

import logging
import subprocess
import sys
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from time import monotonic, sleep
from typing import Annotated
from urllib.parse import urlsplit, urlunsplit

import typer
from rich.console import Console
from rich.table import Table

from ilias_sync.auth import (
    AuthState,
    inspect_auth_state,
    login_interactively,
    open_authenticated_browser,
)
from ilias_sync.browser import (
    BrowserError,
    BrowserNavigationError,
    NetworkUnavailableError,
    PersistentBrowser,
    wait_for_network_ready,
)
from ilias_sync.config import ConfigurationError, load_config, select_course
from ilias_sync.crawler import (
    discover_files,
    inspect_course_page,
    retry_failed_crawl_targets,
)
from ilias_sync.course_catalog import discover_memberships, write_course_catalog
from ilias_sync.database import SyncDatabase, read_database_status
from ilias_sync.downloader import (
    DownloadError,
    DownloadExcluded,
    cleanup_stale_temp_downloads,
    download_remote_file,
    download_remote_file_with_retry,
)
from ilias_sync.file_filters import excluded_extension
from ilias_sync.logging_config import configure_logging
from ilias_sync.models import AppConfig, CourseConfig, FailedCrawlTarget, RemoteFile
from ilias_sync.runtime import command_for_cli
from ilias_sync.utils import atomic_write_json, get_app_paths, safe_join, slugify


app = typer.Typer(
    name="ilias-sync",
    help="Lokaler ILIAS-Dateisync mit manueller SSO-Anmeldung.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)

if sys.platform == "win32":
    try:
        if sys.stdout is not None and hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        if sys.stderr is not None and hasattr(sys.stderr, "reconfigure"):
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass

console = Console(highlight=False, legacy_windows=False)
logger = logging.getLogger(__name__)


@dataclass(slots=True)
class CliState:
    config_path: Path
    verbose: bool
    logging_configured: bool = False


@app.callback()
def application(
    context: typer.Context,
    config_path: Annotated[
        Path,
        typer.Option(
            "--config",
            "-c",
            help="Pfad zur YAML-Konfiguration.",
            dir_okay=False,
        ),
    ] = Path("config.yaml"),
    verbose: Annotated[
        bool,
        typer.Option("--verbose", "-v", help="DEBUG-Logging aktivieren."),
    ] = False,
) -> None:
    context.obj = CliState(config_path=config_path, verbose=verbose)


def _state(context: typer.Context) -> CliState:
    return context.ensure_object(CliState)


def _config_or_exit(context: typer.Context) -> AppConfig:
    state = _state(context)
    if not state.logging_configured:
        try:
            configure_logging(get_app_paths().logs, verbose=state.verbose)
            state.logging_configured = True
        except OSError as exc:
            console.print(f"✗ Log-Verzeichnis kann nicht angelegt werden: {exc}", style="red", markup=False)
            raise typer.Exit(code=1) from None
    try:
        return load_config(state.config_path)
    except ConfigurationError as exc:
        logger.error("Konfigurationsfehler: %s", exc)
        console.print(f"✗ {exc}", style="red", markup=False)
        raise typer.Exit(code=2) from None


def _manual_login_notice(timeout_seconds: int, browser_engine: str) -> None:
    browser_label = "Firefox" if browser_engine == "firefox" else "Chromium"
    console.print(
        f"\nAnmeldung erforderlich. Bitte im geöffneten {browser_label}-Fenster "
        "ausschließlich über die offizielle Uni-Mannheim-SSO-Seite anmelden.",
        style="yellow",
    )
    console.print(
        f"Das Tool wartet bis zu {timeout_seconds // 60} Minuten und erfasst das Passwort nicht.",
        markup=False,
    )


def _open_session(
    config: AppConfig,
    course: CourseConfig,
    *,
    timeout_seconds: int,
) -> PersistentBrowser:
    paths = get_app_paths()
    browser, manual_login = open_authenticated_browser(
        profile_dir=paths.browser_profile,
        downloads_dir=paths.temporary_downloads,
        requested_url=course.url,
        prefer_headless=config.headless,
        browser_engine=config.browser,
        remember_browser_login=config.remember_browser_login,
        auto_submit_saved_login=config.auto_submit_saved_login,
        timeout_seconds=timeout_seconds,
        on_manual_login=lambda: _manual_login_notice(timeout_seconds, config.browser),
    )
    if manual_login:
        console.print("✓ Anmeldung erkannt; Session wurde lokal gespeichert.", style="green")
    else:
        console.print("✓ Session gültig", style="green")
    return browser


@app.command()
def login(
    context: typer.Context,
    timeout: Annotated[
        int,
        typer.Option(min=30, max=3600, help="Wartezeit für manuellen Login in Sekunden."),
    ] = 600,
) -> None:
    """Sichtbaren Browser für eine manuelle SSO-Anmeldung öffnen."""

    config = _config_or_exit(context)
    course = config.courses[0]
    paths = get_app_paths()
    console.print(f"Öffne: {course.name}", markup=False)
    browser: PersistentBrowser | None = None
    try:
        browser = login_interactively(
            profile_dir=paths.browser_profile,
            downloads_dir=paths.temporary_downloads,
            requested_url=course.url,
            browser_engine=config.browser,
            remember_browser_login=config.remember_browser_login,
            auto_submit_saved_login=config.auto_submit_saved_login,
            timeout_seconds=timeout,
            on_manual_login=lambda: _manual_login_notice(timeout, config.browser),
        )
        console.print("✓ Session ist gültig und im lokalen Browserprofil gespeichert.", style="green")
        logger.info("Manuelle Anmeldung erfolgreich erkannt")
    except (BrowserError, BrowserNavigationError) as exc:
        logger.error("Login fehlgeschlagen: %s", exc)
        console.print(f"✗ Login fehlgeschlagen: {exc}", style="red", markup=False)
        raise typer.Exit(code=1) from None
    finally:
        if browser is not None:
            browser.close()


@app.command("list-courses")
def list_courses(context: typer.Context) -> None:
    """Konfigurierte Kurse und lokale Zielordner anzeigen."""

    config = _config_or_exit(context)
    table = Table(title="Konfigurierte ILIAS-Kurse")
    table.add_column("Kurs")
    table.add_column("Aktiv")
    table.add_column("Zielordner")
    table.add_column("Host")
    for course in config.courses:
        from urllib.parse import urlsplit

        table.add_row(
            course.name,
            "ja" if course.enabled else "nein",
            course.target_folder,
            urlsplit(course.url).hostname or "–",
        )
    console.print(table)


@app.command("discover-courses")
def discover_courses(
    context: typer.Context,
    timeout: Annotated[
        int,
        typer.Option(min=30, max=3600, help="Wartezeit für manuellen Login in Sekunden."),
    ] = 600,
) -> None:
    """Angemeldete ILIAS-Kurse und -Gruppen vom Dashboard erfassen."""

    config = _config_or_exit(context)
    source = config.courses[0]
    parsed = urlsplit(source.url)
    dashboard_url = urlunsplit((parsed.scheme, parsed.netloc, "/", "", ""))
    dashboard = replace(source, name="ILIAS-Mitgliedschaften", url=dashboard_url)
    browser: PersistentBrowser | None = None
    try:
        browser = _open_session(config, dashboard, timeout_seconds=timeout)
        browser.page.wait_for_timeout(500)
        courses = discover_memberships(
            browser.page,
            expected_hostname=parsed.hostname or "",
        )
        if not courses:
            console.print(
                "✗ Keine Kurs- oder Gruppenlinks auf dem ILIAS-Dashboard erkannt.",
                style="red",
            )
            raise typer.Exit(code=1)
        write_course_catalog(get_app_paths().discovered_courses, courses)
        table = Table(title="ILIAS-Mitgliedschaften")
        table.add_column("Typ")
        table.add_column("Name")
        table.add_column("Objekt-ID")
        for course in courses:
            table.add_row(
                "Kurs" if course.object_type == "course" else "Gruppe",
                course.name,
                course.object_id,
            )
        console.print(table)
        console.print(
            f"✓ {len(courses)} Einträge lokal für die Menüauswahl gespeichert.",
            style="green",
        )
        logger.info("%s ILIAS-Mitgliedschaften erkannt", len(courses))
    except (BrowserError, BrowserNavigationError) as exc:
        logger.error("Kursabfrage fehlgeschlagen: %s", exc)
        console.print(f"✗ Kursabfrage fehlgeschlagen: {exc}", style="red", markup=False)
        raise typer.Exit(code=1) from None
    finally:
        if browser is not None:
            browser.close()


@app.command()
def menubar(
    context: typer.Context,
    background: Annotated[
        bool,
        typer.Option("--background", help="Im Hintergrund starten und Terminal freigeben."),
    ] = False,
    welcome: Annotated[
        bool,
        typer.Option(
            "--welcome",
            help="Einmalige Ersteinrichtung nach dem ersten App-Start anzeigen.",
            hidden=True,
        ),
    ] = False,
) -> None:
    """Native macOS-Menüleisten-App starten."""

    config = _config_or_exit(context)
    if sys.platform != "darwin":
        console.print("✗ Die Menüleisten-App ist nur unter macOS verfügbar.", style="red")
        raise typer.Exit(code=1)

    if background:
        paths = get_app_paths()
        command = command_for_cli(config.source_path, "menubar")
        launch_log = paths.logs / "menubar-launch.log"
        try:
            with launch_log.open("a", encoding="utf-8") as handle:
                subprocess.Popen(
                    command,
                    cwd=config.source_path.parent,
                    stdin=subprocess.DEVNULL,
                    stdout=handle,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
        except OSError as exc:
            console.print(f"✗ Menüleiste konnte nicht gestartet werden: {exc}", style="red", markup=False)
            raise typer.Exit(code=1) from None
        console.print("✓ ILIAS Sync wurde in der Menüleiste gestartet.", style="green")
        return

    try:
        from ilias_sync.menubar import MenuBarAlreadyRunningError, run_menubar

        run_menubar(config, get_app_paths(), show_welcome=welcome)
    except ImportError as exc:
        logger.error("Menüleisten-Abhängigkeit fehlt: %s", exc)
        console.print(
            "✗ Menüleisten-Abhängigkeiten fehlen. Bitte 'pip install -e .' ausführen.",
            style="red",
        )
        raise typer.Exit(code=1) from None
    except MenuBarAlreadyRunningError as exc:
        console.print(f"ℹ {exc}", style="yellow", markup=False)
        raise typer.Exit(code=0) from None


@app.command("windows-ui")
def windows_ui(
    context: typer.Context,
    background: Annotated[
        bool,
        typer.Option(
            "--background",
            help="Nur im Windows-Infobereich starten.",
            hidden=True,
        ),
    ] = False,
    welcome: Annotated[
        bool,
        typer.Option(
            "--welcome",
            help="Einmalige Ersteinrichtung nach dem ersten App-Start anzeigen.",
            hidden=True,
        ),
    ] = False,
) -> None:
    """Windows-App im Infobereich neben der Uhr starten."""

    config = _config_or_exit(context)
    if sys.platform != "win32":
        console.print("✗ Die Windows-Oberfläche ist nur unter Windows verfügbar.", style="red")
        raise typer.Exit(code=1)
    try:
        from ilias_sync.windows_app import WindowsAppAlreadyRunningError, run_windows_app

        run_windows_app(
            config,
            get_app_paths(),
            show_welcome=welcome,
            start_hidden=background,
        )
    except ImportError as exc:
        logger.error("Windows-Oberflächen-Abhängigkeit fehlt: %s", exc)
        console.print(
            "✗ Windows-Abhängigkeiten fehlen. Bitte die App erneut installieren.",
            style="red",
        )
        raise typer.Exit(code=1) from None
    except WindowsAppAlreadyRunningError as exc:
        console.print(f"ℹ {exc}", style="yellow", markup=False)
        raise typer.Exit(code=0) from None


@app.command()
def status(context: typer.Context) -> None:
    """Lokalen Setup- und Datenbankstatus anzeigen; startet keinen Browser."""

    config = _config_or_exit(context)
    paths = get_app_paths()
    database_status = read_database_status(paths.database)

    table = Table(title="ILIAS Sync – Status")
    table.add_column("Bereich")
    table.add_column("Status")
    table.add_row("Konfiguration", str(config.source_path))
    active_count = sum(course.enabled for course in config.courses)
    table.add_row("Kurse", f"{active_count} aktiv / {len(config.courses)} konfiguriert")
    table.add_row(
        "Ausgeschlossene Dateitypen",
        ", ".join(config.excluded_extensions) or "keine",
    )
    table.add_row(
        "Zielordner",
        "vorhanden" if config.google_drive_path.is_dir() else "fehlt",
    )
    table.add_row(
        "Browserprofil",
        "vorhanden" if paths.browser_profile.is_dir() else "noch nicht angelegt",
    )
    table.add_row(
        "Bekannte Dateien",
        str(database_status.known_files)
        if database_status.known_files is not None
        else "noch nicht verfügbar",
    )
    table.add_row("Letzter Download", database_status.last_downloaded or "–")
    table.add_row("Letzte Synchronisation", database_status.last_sync or "–")
    table.add_row("Sync-Datenbank", database_status.note)
    table.add_row(
        "Letzte Fehler",
        "\n".join(database_status.last_errors) if database_status.last_errors else "–",
    )
    table.add_row("Log", str(paths.logs / "ilias-sync.log"))
    console.print(table)


@app.command()
def inspect(
    context: typer.Context,
    course_name: Annotated[
        str,
        typer.Option("--course", help="Exakter Kursname aus config.yaml."),
    ],
    url: Annotated[
        str | None,
        typer.Option(
            "--url",
            help="Optional eine Unterordner-URL desselben ILIAS-Hosts untersuchen.",
        ),
    ] = None,
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", help="Optionaler Pfad für den JSON-Bericht."),
    ] = None,
    limit: Annotated[
        int,
        typer.Option(min=1, max=5000, help="Maximale Zahl sichtbarer Links."),
    ] = 500,
    timeout: Annotated[
        int,
        typer.Option(min=30, max=3600, help="Wartezeit für manuellen Login in Sekunden."),
    ] = 600,
) -> None:
    """Sichtbare Links sicher erfassen, ohne rohes HTML oder Sessiondaten."""

    config = _config_or_exit(context)
    try:
        course = select_course(config, course_name)
    except ConfigurationError as exc:
        console.print(f"✗ {exc}", style="red", markup=False)
        raise typer.Exit(code=2) from None

    if url is not None:
        override = urlsplit(url)
        original = urlsplit(course.url)
        if (
            override.scheme not in {"http", "https"}
            or not override.hostname
            or override.hostname.casefold() != (original.hostname or "").casefold()
        ):
            console.print(
                "✗ --url muss eine vollständige URL auf demselben ILIAS-Host sein.",
                style="red",
            )
            raise typer.Exit(code=2)
        course = replace(course, url=url)

    browser: PersistentBrowser | None = None
    try:
        browser = _open_session(config, course, timeout_seconds=timeout)
        report = inspect_course_page(browser.page, course, limit=limit)
        if output is None:
            timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            from ilias_sync.utils import ensure_private_directory

            ensure_private_directory(get_app_paths().root)
            ensure_private_directory(get_app_paths().inspections)
            output_path = (
                get_app_paths().inspections
                / f"{slugify(course.name)}-{timestamp}.json"
            )
        else:
            output_path = output.expanduser().resolve(strict=False)
        atomic_write_json(output_path, report.to_dict())

        table = Table(title=f"Inspect: {course.name}")
        table.add_column("#", justify="right")
        table.add_column("Text", max_width=42, overflow="ellipsis")
        table.add_column("aria-label", max_width=28, overflow="ellipsis")
        table.add_column("href", max_width=70, overflow="fold")
        for link in report.links[:100]:
            table.add_row(
                str(link.index),
                link.text or "–",
                link.aria_label or "–",
                link.href,
            )
        console.print(table)
        if len(report.links) > 100:
            console.print(f"… {len(report.links) - 100} weitere Links stehen im JSON-Bericht.")
        console.print(f"✓ Bereinigter Bericht: {output_path}", style="green", markup=False)
        if report.truncated:
            console.print(
                f"⚠ Bericht wurde bei {limit} Links abgeschnitten; --limit kann erhöht werden.",
                style="yellow",
            )
        logger.info("Inspect-Bericht fuer Kurs '%s' erstellt", course.name)
    except (BrowserError, BrowserNavigationError) as exc:
        logger.error("Inspect fehlgeschlagen: %s", exc)
        console.print(f"✗ Inspect fehlgeschlagen: {exc}", style="red", markup=False)
        raise typer.Exit(code=1) from None
    finally:
        if browser is not None:
            browser.close()


RETRY_ROUND_BACKOFF_SECONDS = (2.0, 4.0, 8.0, 15.0, 30.0)
_RETRY_NETWORK_WAIT_SECONDS = 90.0
# Indirection so tests can run the retry loop without real waiting.
_sleep = sleep


class _FatalSyncError(BrowserError):
    """A problem no automatic retry can fix (e.g. manual login not completed)."""


class _PermanentCourseError(BrowserError):
    """This one course cannot be synced (404/403, no access) – do not retry it."""


class _SessionExpired(BrowserError):
    pass


@dataclass(slots=True)
class _PendingDownload:
    course: CourseConfig
    target: Path
    remote: RemoteFile
    replace_path: Path | None
    change: str
    error: str


def _is_transient_session_error(exc: BrowserError) -> bool:
    return isinstance(exc, BrowserNavigationError) or bool(getattr(exc, "retryable", False))


class _SyncRun:
    """One sync run with a targeted, self-healing retry engine.

    Everything that works is saved immediately. Only the exact units that
    failed – a course root, a single subfolder/exercise/assignment page or a
    single file – are queued and loaded again in later rounds until they work,
    the retry rounds are used up or a permanent problem is detected.
    """

    def __init__(
        self,
        *,
        config: AppConfig,
        courses: tuple[CourseConfig, ...],
        database: SyncDatabase,
        run_id: int | None,
        dry_run: bool,
        timeout: int,
        max_retry_rounds: int,
    ) -> None:
        self.config = config
        self.courses = courses
        self.database = database
        self.run_id = run_id
        self.dry_run = dry_run
        self.timeout = timeout
        self.max_retry_rounds = max_retry_rounds
        self.browser: PersistentBrowser | None = None
        self.root_loaded_for: str | None = None
        self.new_files = 0
        self.new_file_names: list[str] = []
        self.updated_files = 0
        self.skipped_files = 0
        self.errors = 0
        self.recovered = 0
        self.offline = False
        self.fatal: str | None = None
        self.pending_courses: list[tuple[CourseConfig, str]] = []
        self.pending_targets: dict[str, tuple[CourseConfig, list[FailedCrawlTarget]]] = {}
        self.pending_downloads: list[_PendingDownload] = []
        self.known_files: dict[str, set[str]] = {}
        self.known_containers: dict[str, set[str]] = {}

    # ------------------------------------------------------------ output
    @staticmethod
    def notice(message: str) -> None:
        console.print(message, style="yellow", markup=False)

    def _item_name(self, course: CourseConfig, label: str) -> str:
        return f"{course.name}: {label}" if len(self.courses) > 1 else label

    # ------------------------------------------------------------ session
    def ensure_browser(self, course: CourseConfig) -> PersistentBrowser:
        if self.browser is None:
            try:
                self.browser = _open_session(self.config, course, timeout_seconds=self.timeout)
            except BrowserError as exc:
                if _is_transient_session_error(exc):
                    raise
                raise _FatalSyncError(str(exc)) from None
            self.root_loaded_for = course.url
            try:
                self.browser.retry_notice = self.notice
            except AttributeError:
                pass
        return self.browser

    def close_browser(self) -> None:
        if self.browser is not None:
            try:
                self.browser.close()
            except Exception:
                pass
        self.browser = None
        self.root_loaded_for = None

    def renew_session(self, course: CourseConfig) -> PersistentBrowser:
        console.print("↻ ILIAS-Sitzung abgelaufen – melde erneut an …", style="yellow")
        logger.warning("Session waehrend des Syncs abgelaufen; erneuere Anmeldung")
        self.close_browser()
        return self.ensure_browser(course)

    def require_authenticated(self, course: CourseConfig, *, renew: bool) -> None:
        browser = self.ensure_browser(course)
        check = inspect_auth_state(browser.page, course.url)
        if check.state is AuthState.AUTHENTICATED:
            return
        if check.state is AuthState.LOGIN_REQUIRED and renew:
            browser = self.renew_session(course)
            self.root_loaded_for = None
            check = inspect_auth_state(browser.page, course.url)
            if check.state is AuthState.AUTHENTICATED:
                return
        if check.state is AuthState.LOGIN_REQUIRED:
            raise _SessionExpired(
                "Session ist für diesen Kurs nicht gültig; bitte 'ilias-sync login' ausführen"
            )
        raise BrowserNavigationError("ILIAS-Kursseite wurde nicht vollständig geladen")

    def check_session_kept(self, course: CourseConfig) -> None:
        """After crawling, fail only on a real login loss.

        The tab may legitimately show about:blank after a self-healing tab
        reset, which must not discard an otherwise healthy crawl.
        """

        browser = self.ensure_browser(course)
        if inspect_auth_state(browser.page, course.url).state is AuthState.LOGIN_REQUIRED:
            raise _SessionExpired("Session ist während der Kursprüfung abgelaufen")

    def open_course_root(self, course: CourseConfig) -> None:
        browser = self.ensure_browser(course)
        if self.root_loaded_for == course.url:
            self.root_loaded_for = None
            return
        self.root_loaded_for = None
        response = browser.navigate(course.url)
        status = getattr(response, "status", None)
        if status is not None and status in {401, 403, 404, 410}:
            raise _PermanentCourseError(f"HTTP-Status {status}")
        if status is not None and status >= 400:
            raise BrowserNavigationError(f"HTTP-Status {status}")

    def heal_browser(self) -> None:
        browser = self.browser
        if browser is not None and getattr(browser, "context", True) is None:
            self.close_browser()

    # ------------------------------------------------------------ queues
    def has_pending(self) -> bool:
        return bool(self.pending_courses or self.pending_targets or self.pending_downloads)

    def queue_course(self, course: CourseConfig, error: str) -> None:
        self.pending_courses.append((course, error))

    def queue_targets(self, course: CourseConfig, targets: tuple[FailedCrawlTarget, ...] | list[FailedCrawlTarget]) -> None:
        if not targets:
            return
        _course, queued = self.pending_targets.setdefault(course.name, (course, []))
        queued.extend(targets)
        for item in targets:
            console.print(
                f"↻ {item.label}: {item.error} – wird gezielt nachgeladen",
                style="yellow",
                markup=False,
            )

    def record_final_error(self, course_name: str, message: str) -> None:
        self.errors += 1
        self.database.record_error(self.run_id, course_name, message)
        logger.error("'%s': %s", course_name, message)
        console.print(f"✗ {message}", style="red", markup=False)

    # ------------------------------------------------------------ files
    def _remember(self, course: CourseConfig, remote: RemoteFile) -> None:
        self.known_files.setdefault(course.name, set()).add(
            remote.ilias_object_id or remote.download_url
        )

    def process_files(
        self, course: CourseConfig, target: Path, remote_files: tuple[RemoteFile, ...]
    ) -> None:
        config = self.config
        database = self.database
        unchanged_remotes: list[RemoteFile] = []
        for remote in remote_files:
            self._remember(course, remote)
            label = "/".join(part for part in (remote.remote_path, remote.filename) if part)
            record = database.find(remote)
            cached_exclusion = (
                database.find_excluded(remote) if config.excluded_extensions else None
            )
            excluded_name = (
                remote.filename
                if excluded_extension(remote.filename, config.excluded_extensions)
                else None
            )
            if (
                excluded_name is None
                and record is not None
                and record.remote_version == remote.remote_version
                and record.remote_path == remote.remote_path
                and excluded_extension(record.filename, config.excluded_extensions)
            ):
                excluded_name = record.filename
            if (
                excluded_name is None
                and cached_exclusion is not None
                and cached_exclusion.remote_filename == remote.filename
                and cached_exclusion.remote_version == remote.remote_version
                and cached_exclusion.remote_path == remote.remote_path
                and excluded_extension(cached_exclusion.server_filename, config.excluded_extensions)
            ):
                excluded_name = cached_exclusion.server_filename
            if excluded_name is not None:
                self.skipped_files += 1
                if record is not None:
                    unchanged_remotes.append(remote)
                console.print(
                    f"⊘ {label:<55} ausgeschlossen ({excluded_name})",
                    style="yellow",
                    markup=False,
                )
                continue
            change = database.classify(remote, record)
            if change == "unchanged":
                self.skipped_files += 1
                unchanged_remotes.append(remote)
                console.print(f"✓ {label:<55} vorhanden", style="green", markup=False)
                continue

            if self.dry_run:
                if change == "new":
                    self.new_files += 1
                    self.new_file_names.append(self._item_name(course, label))
                    description = "neu"
                else:
                    self.updated_files += 1
                    description = "aktualisiert"
                console.print(f"- {label:<55} {description}", style="cyan", markup=False)
                continue

            pending = _PendingDownload(
                course=course,
                target=target,
                remote=remote,
                replace_path=record.local_path if record is not None else None,
                change=change,
                error="",
            )
            if self.offline:
                pending.error = "Keine Netzwerkverbindung"
                self.pending_downloads.append(pending)
                continue
            self.download(pending, attempts=3)
        database.touch_seen_many(unchanged_remotes)

    def download(self, item: _PendingDownload, *, attempts: int, retry: bool = False) -> bool:
        remote = item.remote
        label = "/".join(part for part in (remote.remote_path, remote.filename) if part)
        browser = self.ensure_browser(item.course)
        try:
            downloaded = download_remote_file_with_retry(
                browser,
                remote,
                max_attempts=attempts,
                on_retry=self.notice,
                download=download_remote_file,
                home_url=item.course.url,
                course_root=item.target,
                replace_path=item.replace_path,
                excluded_extensions=self.config.excluded_extensions,
            )
        except DownloadExcluded as exc:
            self.skipped_files += 1
            self.database.record_excluded(remote, exc.filename)
            console.print(
                f"⊘ {label:<55} ausgeschlossen ({exc.filename})",
                style="yellow",
                markup=False,
            )
            return True
        except DownloadError as exc:
            item.error = str(exc)
            self.pending_downloads.append(item)
            logger.warning("Download '%s' in '%s' fehlgeschlagen: %s", label, item.course.name, exc)
            console.print(
                f"↻ {label}: {exc} – Datei wird später erneut geladen",
                style="yellow",
                markup=False,
            )
            if not wait_for_network_ready(remote.download_url, max_wait_seconds=5.0):
                self.offline = True
            return False

        self.database.record_download(remote, downloaded)
        self.database.record_run_file(self.run_id, remote, downloaded, item.change)
        try:
            downloaded_rel = downloaded.local_path.relative_to(item.target).as_posix()
            downloaded_label = str(downloaded.local_path.relative_to(item.target))
        except ValueError:
            downloaded_rel = downloaded_label = downloaded.local_path.name
        if item.change == "new":
            self.new_files += 1
            self.new_file_names.append(self._item_name(item.course, downloaded_rel))
            description = "neu"
        else:
            self.updated_files += 1
            description = "aktualisiert"
        if retry:
            self.recovered += 1
            description += " (nachgeladen)"
        console.print(f"↓ {downloaded_label:<55} {description}", style="green", markup=False)
        return True

    # ------------------------------------------------------------ units of work
    def _handle_unit_error(self, exc: BaseException, course: CourseConfig, requeue) -> None:
        if isinstance(exc, _FatalSyncError):
            self.fatal = str(exc)
            requeue(str(exc))
            return
        if isinstance(exc, NetworkUnavailableError):
            self.offline = True
            requeue(str(exc))
            self.notice(f"⏳ {exc} – wird automatisch erneut versucht")
            return
        if isinstance(exc, (BrowserError, BrowserNavigationError)):
            message = str(exc)
        else:
            message = f"Unerwarteter Fehler ({type(exc).__name__})"
            logger.exception("Unerwarteter Fehler in Kurs '%s'", course.name)
        requeue(message)
        logger.warning("'%s' wird erneut geladen: %s", course.name, message)
        self.notice(f"↻ {message} – wird später erneut geladen")

    def attempt_course(self, course: CourseConfig, *, retry: bool = False) -> None:
        console.print(f"\n{course.name}", style="bold", markup=False)
        if self.offline or self.fatal is not None:
            self.queue_course(course, self.fatal or "Keine Netzwerkverbindung")
            console.print("• Wird nach Wiederherstellung der Verbindung geladen.", style="yellow")
            return
        target = safe_join(self.config.google_drive_path, course.target_folder)
        course_started = monotonic()
        pages_visited = 0
        try:
            self.open_course_root(course)
            self.require_authenticated(course, renew=True)
            crawl_result = discover_files(self.ensure_browser(course), course, root_already_loaded=True)
            pages_visited = crawl_result.pages_visited
            self.known_containers.setdefault(course.name, set()).update(
                getattr(crawl_result, "container_ids", ())
            )
            self.database.record_course_folders(course.name, crawl_result.top_level_folders)
            self.check_session_kept(course)
            if retry:
                self.recovered += 1
            if not crawl_result.files and not crawl_result.failed_targets:
                console.print("• Keine unterstützbaren ILIAS-Dateiobjekte gefunden.", style="yellow")
                return
            # Healthy parts are synced right away; only failures are queued.
            self.process_files(course, target, crawl_result.files)
            self.queue_targets(course, crawl_result.failed_targets)
        except _PermanentCourseError as exc:
            self.record_final_error(course.name, f"Kurs konnte nicht geprüft werden: {exc}")
        except _SessionExpired as exc:
            self.close_browser()
            self.queue_course(course, str(exc))
            self.notice(f"↻ {exc}")
        except Exception as exc:
            self._handle_unit_error(exc, course, lambda message: self.queue_course(course, message))
        finally:
            logger.info(
                "Kurs '%s' seriell geprueft: %d Seiten in %.1f Sekunden",
                course.name,
                pages_visited,
                monotonic() - course_started,
            )

    def attempt_targets(self, course: CourseConfig, targets: list[FailedCrawlTarget]) -> None:
        console.print(
            f"\n{course.name}: {len(targets)} Ordner/Seite(n) gezielt nachladen",
            style="bold",
            markup=False,
        )
        if self.offline or self.fatal is not None:
            self.queue_targets(course, targets)
            return
        target = safe_join(self.config.google_drive_path, course.target_folder)
        try:
            browser = self.ensure_browser(course)
            self.root_loaded_for = None
            result = retry_failed_crawl_targets(
                browser,
                course,
                targets,
                known_file_ids=self.known_files.get(course.name, set()),
                known_container_ids=self.known_containers.get(course.name, set()),
            )
            self.known_containers.setdefault(course.name, set()).update(
                getattr(result, "container_ids", ())
            )
            self.check_session_kept(course)
            healed = len(targets) - len(result.failed_targets)
            self.recovered += max(0, healed)
            if healed > 0:
                console.print(
                    f"✓ {healed} von {len(targets)} Ordner/Seite(n) erfolgreich nachgeladen",
                    style="green",
                )
            self.process_files(course, target, result.files)
            remaining = result.failed_targets
            if remaining:
                _course, queued = self.pending_targets.setdefault(course.name, (course, []))
                queued.extend(remaining)
        except _SessionExpired as exc:
            self.close_browser()
            self.queue_targets(course, targets)
            self.notice(f"↻ {exc}")
        except Exception as exc:
            def requeue(message: str) -> None:
                _course, queued = self.pending_targets.setdefault(course.name, (course, []))
                queued.extend(targets)

            self._handle_unit_error(exc, course, requeue)

    def attempt_downloads(self, items: list[_PendingDownload]) -> None:
        by_course: dict[str, list[_PendingDownload]] = {}
        for item in items:
            by_course.setdefault(item.course.name, []).append(item)
        for course_items in by_course.values():
            course = course_items[0].course
            console.print(
                f"\n{course.name}: {len(course_items)} Datei(en) gezielt nachladen",
                style="bold",
                markup=False,
            )
            if self.offline or self.fatal is not None:
                self.pending_downloads.extend(course_items)
                continue
            try:
                # A same-origin course page with a verified session is the
                # reliable starting point for authenticated downloads.
                self.open_course_root(course)
                self.require_authenticated(course, renew=True)
            except _PermanentCourseError as exc:
                for item in course_items:
                    label = "/".join(
                        part for part in (item.remote.remote_path, item.remote.filename) if part
                    )
                    self.record_final_error(course.name, f"{label}: {exc}")
                continue
            except _SessionExpired as exc:
                self.close_browser()
                self.pending_downloads.extend(course_items)
                self.notice(f"↻ {exc}")
                continue
            except Exception as exc:
                self._handle_unit_error(
                    exc, course, lambda _message, batch=course_items: self.pending_downloads.extend(batch)
                )
                continue
            for index, item in enumerate(course_items):
                if self.offline:
                    self.pending_downloads.extend(course_items[index:])
                    break
                self.download(item, attempts=2, retry=True)

    # ------------------------------------------------------------ main loop
    def run(self) -> None:
        cleanup_stale_temp_downloads(get_app_paths().temporary_downloads)
        for course in self.courses:
            self.attempt_course(course)
        self.retry_loop()
        self.finalize()

    def _first_pending_url(self) -> str:
        if self.pending_courses:
            return self.pending_courses[0][0].url
        if self.pending_targets:
            return next(iter(self.pending_targets.values()))[0].url
        if self.pending_downloads:
            return self.pending_downloads[0].remote.download_url
        return self.courses[0].url

    def retry_loop(self) -> None:
        round_number = 0
        while self.has_pending() and self.fatal is None and round_number < self.max_retry_rounds:
            round_number += 1
            course_count = len(self.pending_courses)
            target_count = sum(len(targets) for _course, targets in self.pending_targets.values())
            download_count = len(self.pending_downloads)
            message = (
                f"↻ Nachlade-Runde {round_number}/{self.max_retry_rounds}: "
                f"{course_count} Kurs(e), {target_count} Ordner/Seite(n), "
                f"{download_count} Datei(en) werden erneut geladen …"
            )
            console.print(f"\n{message}", style="cyan", markup=False)
            logger.info(message)
            _sleep(RETRY_ROUND_BACKOFF_SECONDS[min(round_number - 1, len(RETRY_ROUND_BACKOFF_SECONDS) - 1)])
            if not wait_for_network_ready(
                self._first_pending_url(),
                max_wait_seconds=_RETRY_NETWORK_WAIT_SECONDS,
                on_wait=self.notice,
            ):
                self.offline = True
                self.notice("⚠ Weiterhin keine Netzwerkverbindung zu ILIAS.")
                continue
            self.offline = False
            self.heal_browser()

            courses, self.pending_courses = self.pending_courses, []
            targets, self.pending_targets = self.pending_targets, {}
            downloads, self.pending_downloads = self.pending_downloads, []
            for course, _error in courses:
                self.attempt_course(course, retry=True)
            for course, course_targets in targets.values():
                self.attempt_targets(course, course_targets)
            self.attempt_downloads(downloads)

    def finalize(self) -> None:
        if not self.has_pending():
            return
        if self.fatal is not None:
            # One root cause (e.g. login not completed) – report it once.
            names = list(
                dict.fromkeys(
                    [course.name for course, _error in self.pending_courses]
                    + [course.name for course, _targets in self.pending_targets.values()]
                    + [item.course.name for item in self.pending_downloads]
                )
            )
            self.record_final_error(
                names[0], f"Synchronisation konnte nicht gestartet werden: {self.fatal}"
            )
            for name in names:
                console.print(f"  • nicht synchronisiert: {name}", style="red", markup=False)
            self.pending_courses, self.pending_targets, self.pending_downloads = [], {}, []
            return
        for course, error in self.pending_courses:
            self.record_final_error(course.name, f"Kurs konnte nicht geprüft werden: {error}")
        for course, targets in self.pending_targets.values():
            for item in targets:
                kind = {"folder": "Ordner", "exercise": "Übung", "assignment": "Aufgabe"}.get(
                    item.kind, item.kind
                )
                self.record_final_error(course.name, f"{kind} '{item.label}': {item.error}")
        for item in self.pending_downloads:
            label = "/".join(
                part for part in (item.remote.remote_path, item.remote.filename) if part
            )
            self.record_final_error(item.course.name, f"{label}: {item.error}")
        self.pending_courses, self.pending_targets, self.pending_downloads = [], {}, []


@app.command()
def sync(
    context: typer.Context,
    course_name: Annotated[
        str | None,
        typer.Option("--course", help="Optional nur einen Kurs prüfen."),
    ] = None,
    folder: Annotated[
        list[str] | None,
        typer.Option(
            "--folder",
            help="Nur diesen Hauptordner prüfen; mehrfach möglich und nur mit --course.",
        ),
    ] = None,
    dry_run: Annotated[
        bool,
        typer.Option("--dry-run", help="Keine Dateien oder Sync-Daten verändern."),
    ] = False,
    timeout: Annotated[
        int,
        typer.Option(min=30, max=3600, help="Wartezeit für manuellen Login in Sekunden."),
    ] = 600,
    max_retries: Annotated[
        int,
        typer.Option(
            "--max-retries",
            min=0,
            max=50,
            help="Nachlade-Runden für fehlgeschlagene Kurse, Ordner und Dateien.",
        ),
    ] = 10,
) -> None:
    """Neue und geänderte ILIAS-Dateien herunterladen."""

    config = _config_or_exit(context)
    if not config.google_drive_path.is_dir():
        message = f"Zielordner fehlt: {config.google_drive_path}"
        logger.error(message)
        console.print(f"✗ {message}", style="red", markup=False)
        raise typer.Exit(code=1)

    try:
        if folder and course_name is None:
            raise ConfigurationError("--folder kann nur zusammen mit --course verwendet werden")
        if course_name is not None:
            selected_course = select_course(config, course_name)
            if folder:
                selected_course = replace(
                    selected_course,
                    include_folders=tuple(dict.fromkeys(folder)),
                )
            courses = (selected_course,)
        else:
            courses = tuple(course for course in config.courses if course.enabled)
    except ConfigurationError as exc:
        console.print(f"✗ {exc}", style="red", markup=False)
        raise typer.Exit(code=2) from None

    if not courses:
        console.print(
            "✗ Es ist kein Kurs aktiviert. Auswahl über die Menüleiste öffnen.",
            style="red",
        )
        raise typer.Exit(code=2)

    console.rule("ILIAS Sync")
    if dry_run:
        console.print("Dry-run: Es werden keine Dateien oder Sync-Daten verändert.", style="cyan")
        if config.excluded_extensions:
            console.print(
                "Hinweis: Bei ILIAS-Links ohne Dateiendung ist der Dateityp "
                "im Dry-run noch nicht erkennbar.",
                style="yellow",
            )

    paths = get_app_paths()
    database = SyncDatabase(paths.database, writable=not dry_run)
    run_id = database.start_run()
    run = _SyncRun(
        config=config,
        courses=courses,
        database=database,
        run_id=run_id,
        dry_run=dry_run,
        timeout=timeout,
        max_retry_rounds=max_retries,
    )
    try:
        run.run()
    finally:
        run.close_browser()
        database.finish_run(
            run_id,
            new_files=run.new_files,
            updated_files=run.updated_files,
            skipped_files=run.skipped_files,
            errors=run.errors,
        )
        database.close()

    console.print("\nErgebnis:", style="bold")
    console.print(f"{run.new_files} neue Dateien", markup=False)
    for name in run.new_file_names:
        console.print(f"  • {name}", markup=False)
    console.print(f"{run.updated_files} aktualisierte Dateien", markup=False)
    console.print(f"{run.skipped_files} übersprungene Dateien", markup=False)
    if run.recovered:
        console.print(
            f"{run.recovered} zunächst fehlgeschlagene Elemente automatisch nachgeladen",
            style="green",
            markup=False,
        )
    if run.errors:
        console.print(f"{run.errors} Fehler", style="red", markup=False)
        raise typer.Exit(code=1)


def main() -> None:
    app()
