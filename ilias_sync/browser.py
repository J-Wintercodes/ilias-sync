"""Persistent Playwright browser lifecycle management."""

from __future__ import annotations

import logging
import json
import os
import re
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlsplit

from ilias_sync.utils import ensure_private_directory, sanitize_url


logger = logging.getLogger(__name__)

try:
    from playwright.sync_api import (
        BrowserContext,
        Error as PlaywrightError,
        Page,
        Playwright,
        TimeoutError as PlaywrightTimeoutError,
        sync_playwright,
    )
except ImportError:  # Lets config/status modules remain importable before install.
    BrowserContext = Any  # type: ignore[assignment,misc]
    Page = Any  # type: ignore[assignment,misc]
    Playwright = Any  # type: ignore[assignment,misc]
    PlaywrightError = RuntimeError  # type: ignore[assignment,misc]
    PlaywrightTimeoutError = TimeoutError  # type: ignore[assignment,misc]
    sync_playwright = None


class BrowserError(RuntimeError):
    pass


class BrowserNavigationError(BrowserError):
    pass


class NetworkUnavailableError(BrowserNavigationError):
    """The ILIAS host stayed unreachable for the whole network wait window."""


# Indirection so tests can run retry paths without real waiting.
_sleep = time.sleep

# HTTP answers that typically disappear on their own (overload, gateway hiccup).
TRANSIENT_HTTP_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})
NAVIGATION_BACKOFF_SECONDS = (1.5, 3.0, 6.0, 12.0)
_MAX_RETRY_TIMEOUT_MS = 90_000
_DEAD_TARGET_MARKERS = (
    "target closed",
    "has been closed",
    "browser closed",
    "crashed",
    "connection closed",
)
_ERROR_CODE = re.compile(r"\b(NS_[A-Z_]+|net::ERR_[A-Z_]+)\b")


def is_dead_target_error(exc: BaseException) -> bool:
    """True when the tab, context or browser process is gone for good."""

    text = f"{type(exc).__name__} {exc}".casefold()
    return "targetclosederror" in text or any(marker in text for marker in _DEAD_TARGET_MARKERS)


def error_hint(exc: BaseException) -> str:
    """Short, non-sensitive reason such as ``NS_ERROR_UNKNOWN_HOST``."""

    match = _ERROR_CODE.search(str(exc))
    return match.group(1) if match else type(exc).__name__


def wait_for_network_ready(
    url_or_host: str,
    *,
    port: int = 443,
    max_wait_seconds: float = 180.0,
    on_wait: Callable[[str], None] | None = None,
) -> bool:
    """Wait until DNS and TCP connectivity to the target host are available.

    Right after standby Windows needs several seconds to rejoin a WLAN. Without
    this check every queued page fails within milliseconds with an opaque
    browser error instead of simply waiting for the network to come back.
    """

    parsed = urlsplit(url_or_host) if "://" in url_or_host else None
    host = (parsed.hostname if parsed else url_or_host) or ""
    try:
        effective_port = parsed.port if parsed and parsed.port else port
    except ValueError:
        effective_port = port
    if not host or host in {"localhost", "127.0.0.1", "::1"}:
        return True
    deadline = time.monotonic() + max_wait_seconds
    attempt = 0
    notified = False
    while True:
        try:
            with socket.create_connection((host, effective_port), timeout=3.5):
                if notified:
                    logger.info("Netzwerkverbindung zu %s wieder verfuegbar", host)
                return True
        except OSError:
            if time.monotonic() >= deadline:
                logger.warning("%s blieb %.0f Sekunden unerreichbar", host, max_wait_seconds)
                return False
            attempt += 1
            if not notified:
                message = f"⏳ Warte auf Netzwerkverbindung zu {host} …"
                logger.info(message)
                if on_wait is not None:
                    on_wait(message)
                notified = True
            _sleep(min(5.0, 1.0 * (1.5 ** min(attempt, 5))))


_ORPHAN_SCRIPT = r"""
$ErrorActionPreference = 'SilentlyContinue'
$profileDir = $env:ILIAS_SYNC_PROFILE_DIR
$all = @(Get-CimInstance Win32_Process)
$alive = @{}
foreach ($p in $all) { $alive[[int]$p.ProcessId] = $p }
$browsers = '^(firefox|chrome|chromium|headless_shell)\.exe$'
$killed = 0
foreach ($p in $all) {
  if (-not $p.CommandLine) { continue }
  if ($p.Name -notmatch $browsers) { continue }
  if ($p.CommandLine.IndexOf($profileDir, [StringComparison]::OrdinalIgnoreCase) -lt 0) { continue }
  $parent = $alive[[int]$p.ParentProcessId]
  if ($null -ne $parent -and $parent.Name -match $browsers) { continue }
  $orphan = $null -eq $parent
  if (-not $orphan -and $parent.Name -match '^node\.exe$') {
    $orphan = $null -eq $alive[[int]$parent.ParentProcessId]
  }
  if ($orphan) { Stop-Process -Id $p.ProcessId -Force; $killed++ }
}
Write-Output $killed
"""


def kill_orphaned_profile_processes(profile_dir: Path) -> int:
    """Stop leftover browser processes that still lock this app's private profile.

    Only processes whose command line names exactly this profile directory and
    whose launching app no longer runs are touched; the user's own browser and
    a sync that is still active are never affected.
    """

    if sys.platform != "win32":
        return 0
    environment = dict(os.environ)
    environment["ILIAS_SYNC_PROFILE_DIR"] = str(profile_dir.resolve(strict=False))
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _ORPHAN_SCRIPT],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            env=environment,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        lines = (result.stdout or "").strip().splitlines()
        killed = int(lines[-1]) if lines else 0
    except (OSError, subprocess.SubprocessError, ValueError):
        return 0
    if killed:
        logger.warning("%d verwaiste Browserprozesse des App-Profils beendet", killed)
    return killed


def bundled_browser_executable(
    browser_engine: str,
    *,
    bundle_root: Path | None = None,
) -> Path | None:
    """Locate a browser embedded in a frozen macOS or Windows application."""

    if bundle_root is None:
        if not bool(getattr(sys, "frozen", False)):
            return None
        roots = [
            Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)),
            Path(sys.executable).absolute().parent,
        ]
        executable = Path(sys.executable).absolute()
        app_bundle = next(
            (item for item in executable.parents if item.suffix.casefold() == ".app"),
            None,
        )
        if app_bundle is not None:
            roots.extend(
                [
                    app_bundle / "Contents" / "Resources",
                    app_bundle / "Contents" / "Frameworks",
                ]
            )
    else:
        roots = [bundle_root]

    relative_candidates = {
        "firefox": (
            "playwright-browsers/firefox/Nightly.app/Contents/MacOS/firefox",
            "playwright-browsers/firefox/Firefox.app/Contents/MacOS/firefox",
            "playwright-browsers/firefox/firefox.exe",
        ),
        "chromium": (
            "playwright-browsers/chromium/Google Chrome for Testing.app/Contents/MacOS/Google Chrome for Testing",
            "playwright-browsers/chromium/chrome.exe",
            "playwright-browsers/chromium/chrome-win64/chrome.exe",
        ),
    }
    for root in roots:
        for relative in relative_candidates.get(browser_engine, ()):
            candidate = root / relative
            if candidate.is_file():
                return candidate
    return None


def available_browser_engines() -> tuple[str, ...]:
    """Return selectable engines for source runs or this frozen app edition."""

    engines = ("firefox", "chromium")
    if not bool(getattr(sys, "frozen", False)):
        return engines
    return tuple(
        engine for engine in engines if bundled_browser_executable(engine) is not None
    )


class PersistentBrowser:
    """Own one persistent browser context backed by a private local profile."""

    def __init__(
        self,
        *,
        profile_dir: Path,
        downloads_dir: Path,
        headless: bool,
        browser_engine: str = "chromium",
        remember_browser_login: bool = False,
        timeout_ms: int = 30_000,
    ) -> None:
        self.profile_dir = profile_dir
        self.downloads_dir = downloads_dir
        self.headless = headless
        if browser_engine not in {"chromium", "firefox"}:
            raise BrowserError(f"Nicht unterstuetzte Browser-Engine: {browser_engine}")
        self.browser_engine = browser_engine
        self.remember_browser_login = remember_browser_login
        self.storage_state_path = profile_dir / "playwright-storage-state.json"
        self.timeout_ms = timeout_ms
        self._playwright: Playwright | None = None
        self.context: BrowserContext | None = None
        self._primary_page: Page | None = None
        # Optional progress callback for retry notices (CLI/UI output).
        self.retry_notice: Callable[[str], None] | None = None

    def start(self) -> "PersistentBrowser":
        if sync_playwright is None:
            raise BrowserError(
                "Playwright ist nicht installiert. Bitte 'pip install -e .' und danach "
                f"'playwright install {self.browser_engine}' ausfuehren."
            )
        ensure_private_directory(self.profile_dir)
        ensure_private_directory(self.profile_dir.parent)
        ensure_private_directory(self.downloads_dir)
        bundled_executable = bundled_browser_executable(self.browser_engine)
        if bundled_executable is None and bool(getattr(sys, "frozen", False)):
            raise BrowserError(
                f"{self.browser_engine} ist in dieser App-Ausgabe nicht enthalten"
            )
        attempts = 3
        for attempt in range(1, attempts + 1):
            try:
                return self._launch(bundled_executable)
            except BrowserError as exc:
                if not getattr(exc, "retryable", False) or attempt == attempts:
                    raise
                logger.warning(
                    "Browserstart fehlgeschlagen (Versuch %d/%d); bereinige Profil und versuche erneut",
                    attempt,
                    attempts,
                )
                kill_orphaned_profile_processes(self.profile_dir)
                _sleep((1.0, 3.0)[attempt - 1])
        raise BrowserError("Der Playwright-Browser konnte nicht gestartet werden.")

    def _launch(self, bundled_executable: Path | None) -> "PersistentBrowser":
        try:
            self._playwright = sync_playwright().start()
            browser_type = getattr(self._playwright, self.browser_engine)
            launch_options: dict[str, Any] = {}
            if bundled_executable is not None:
                launch_options["executable_path"] = str(bundled_executable)
            if self.browser_engine == "firefox":
                lock_file = self.profile_dir / "parent.lock"
                if lock_file.exists():
                    try:
                        lock_file.unlink(missing_ok=True)
                        logger.info("Stale parent.lock removed")
                    except OSError:
                        # A leftover headless Firefox still holds the profile.
                        logger.warning("parent.lock ist gesperrt; suche verwaiste Browserprozesse")
                        if kill_orphaned_profile_processes(self.profile_dir):
                            _sleep(1.0)
                            try:
                                lock_file.unlink(missing_ok=True)
                            except OSError:
                                pass
                launch_options["firefox_user_prefs"] = {
                    "signon.rememberSignons": self.remember_browser_login,
                    "signon.autofillForms": self.remember_browser_login,
                    "browser.formfill.enable": self.remember_browser_login,
                    # Hand PDFs to the download handler instead of the built-in
                    # viewer so no download event is swallowed by an inline tab.
                    "pdfjs.disabled": True,
                }
            self.context = browser_type.launch_persistent_context(
                user_data_dir=str(self.profile_dir),
                headless=self.headless,
                accept_downloads=True,
                downloads_path=str(self.downloads_dir),
                **launch_options,
            )
            self.context.set_default_timeout(self.timeout_ms)
            self.context.set_default_navigation_timeout(self.timeout_ms)
            self._primary_page = next(
                (page for page in self.context.pages if not page.is_closed()),
                None,
            )
            if self._primary_page is None:
                self._primary_page = self.context.new_page()
            self._restore_storage_state()
            # A profile recovered after an unclean shutdown may restore old
            # tabs. The app owns this isolated profile and needs only one.
            self.close_extra_pages()
            return self
        except PlaywrightError as exc:
            first_line = (str(exc).splitlines() or [type(exc).__name__])[0]
            logger.warning("Playwright-Browser-Startfehler: %s", sanitize_url(first_line)[:300])
            self.close()
            message = str(exc)
            if "Executable doesn't exist" in message or "executable doesn't exist" in message:
                raise BrowserError(
                    f"{self.browser_engine} fehlt. Bitte "
                    f"'playwright install {self.browser_engine}' ausfuehren."
                ) from None
            if "ProcessSingleton" in message or "user data directory is already in use" in message:
                error = BrowserError(
                    "Das ILIAS-Browserprofil wird bereits verwendet. Bitte ein noch "
                    "geoeffnetes ILIAS-Sync-Browserfenster schliessen."
                )
            else:
                error = BrowserError(
                    "Der Playwright-Browser konnte nicht gestartet werden. Mit --verbose stehen "
                    "weitere lokale Diagnoseinformationen im Log."
                )
            error.retryable = True  # type: ignore[attr-defined]
            raise error from None

    @property
    def page(self) -> Page:
        if self.context is None:
            raise BrowserError("Browser wurde noch nicht gestartet")
        if self._primary_page is not None and not self._primary_page.is_closed():
            return self._primary_page
        self._primary_page = next(
            (page for page in self.context.pages if not page.is_closed()),
            None,
        )
        if self._primary_page is None:
            self._primary_page = self.context.new_page()
        return self._primary_page

    def open_pages(self) -> tuple[Page, ...]:
        if self.context is None:
            return ()
        return tuple(page for page in self.context.pages if not page.is_closed())

    def close_extra_pages(self) -> None:
        """Keep the course tab; close popups left by SSO or downloads."""

        pages = self.open_pages()
        if not pages:
            return
        primary = self._primary_page
        if primary is None or primary.is_closed():
            primary = pages[0]
            self._primary_page = primary
        for page in pages:
            if page is primary:
                continue
            try:
                page.close()
            except PlaywrightError:
                logger.debug("Zusaetzlicher Browser-Tab konnte nicht geschlossen werden")

    def reset_page(self) -> None:
        """Replace a hanging or broken tab with a fresh one in the same context."""

        if self.context is None:
            self.start()
            return
        old_page = self._primary_page
        try:
            self._primary_page = self.context.new_page()
        except Exception as exc:
            logger.warning("Neuer Browser-Tab nicht moeglich (%s); starte Browser neu", error_hint(exc))
            self.restart()
            return
        if old_page is not None:
            try:
                if not old_page.is_closed():
                    old_page.close()
            except Exception:
                logger.debug("Haengender Browser-Tab konnte nicht geschlossen werden")
        self.close_extra_pages()

    def restart(self) -> None:
        """Tear down a crashed context completely and launch a fresh one."""

        logger.warning("Browser wird neu gestartet (Self-Healing)")
        self.close()
        self.start()

    def navigate(
        self,
        url: str,
        *,
        wait_until: str = "domcontentloaded",
        max_attempts: int = 4,
        on_retry: Callable[[str], None] | None = None,
        network_wait_seconds: float = 180.0,
    ) -> Any:
        """Open *url*, retrying only this URL on transient failures.

        Timeouts get a fresh tab and a longer timeout (large ILIAS folders can
        take more than 30 s to render), dead tabs/browsers are rebuilt and
        network outages are waited out before the next attempt.
        """

        on_retry = on_retry or self.retry_notice
        safe_url = sanitize_url(url)
        last_message = f"Seite nicht erreichbar ({safe_url})"
        timeouts = 0
        attempts = max(1, max_attempts)
        for attempt in range(1, attempts + 1):
            goto_timeout = self.timeout_ms
            if timeouts:
                goto_timeout = min(
                    _MAX_RETRY_TIMEOUT_MS, int(self.timeout_ms * (1.5 ** timeouts))
                )
            kind = "error"
            try:
                response = self.page.goto(url, wait_until=wait_until, timeout=goto_timeout)
            except PlaywrightTimeoutError:
                timeouts += 1
                kind = "timeout"
                last_message = f"Zeitueberschreitung beim Oeffnen von {safe_url}"
            except BrowserError as exc:
                kind = "dead"
                last_message = f"Seite nicht erreichbar ({safe_url}; {exc})"
            except PlaywrightError as exc:
                kind = "dead" if is_dead_target_error(exc) else "error"
                last_message = f"Seite nicht erreichbar ({safe_url}; {error_hint(exc)})"
            else:
                status = getattr(response, "status", None)
                if status not in TRANSIENT_HTTP_STATUS:
                    if attempt > 1:
                        logger.info("Nachladen erfolgreich: %s (Versuch %d)", safe_url, attempt)
                    return response
                kind = "http"
                last_message = f"ILIAS antwortet mit HTTP {status} ({safe_url})"

            if attempt >= attempts:
                break
            notice = f"↻ {last_message} – lade nur diese Seite erneut ({attempt + 1}/{attempts})"
            logger.warning(notice)
            if on_retry is not None:
                on_retry(notice)
            if not wait_for_network_ready(
                url, max_wait_seconds=network_wait_seconds, on_wait=on_retry
            ):
                raise NetworkUnavailableError(
                    f"Keine Netzwerkverbindung zu {urlsplit(url).hostname or safe_url}"
                )
            try:
                if kind == "dead":
                    self.restart()
                elif kind in {"timeout", "error"}:
                    # A timed-out goto leaves the tab mid-navigation; reusing it
                    # makes the next goto fail at once with NS_BINDING_ABORTED.
                    self.reset_page()
            except BrowserError as exc:
                last_message = str(exc)
            _sleep(NAVIGATION_BACKOFF_SECONDS[min(attempt - 1, len(NAVIGATION_BACKOFF_SECONDS) - 1)])
        raise BrowserNavigationError(last_message)

    def close(self) -> None:
        if self.context is not None:
            self._save_storage_state()
            try:
                self.context.close()
            except Exception:
                pass
            self.context = None
            self._primary_page = None
        if self._playwright is not None:
            try:
                self._playwright.stop()
            except Exception:
                pass
            self._playwright = None

    def _restore_storage_state(self) -> None:
        if self.context is None or not self.storage_state_path.is_file():
            return
        try:
            payload = json.loads(self.storage_state_path.read_text(encoding="utf-8"))
            cookies = payload.get("cookies", [])
            if isinstance(cookies, list) and cookies:
                self.context.add_cookies(cookies)
        except (OSError, ValueError, TypeError, PlaywrightError):
            logger.warning("Lokaler Browser-Sessionstatus konnte nicht geladen werden")

    def _save_storage_state(self) -> None:
        if self.context is None:
            return
        descriptor, temporary_name = tempfile.mkstemp(
            dir=self.profile_dir,
            prefix=".playwright-storage-state.",
            suffix=".tmp",
        )
        os.close(descriptor)
        try:
            self.context.storage_state(path=temporary_name)
            os.chmod(temporary_name, 0o600)
            os.replace(temporary_name, self.storage_state_path)
        except (OSError, PlaywrightError):
            logger.warning("Lokaler Browser-Sessionstatus konnte nicht gespeichert werden")
        finally:
            try:
                os.unlink(temporary_name)
            except FileNotFoundError:
                pass

    def __enter__(self) -> "PersistentBrowser":
        return self.start()

    def __exit__(self, _exc_type: Any, _exc: Any, _traceback: Any) -> None:
        self.close()
