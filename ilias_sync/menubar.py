"""Native macOS menu-bar controller backed by the existing CLI."""

from __future__ import annotations

import fcntl
import logging
import queue
import subprocess
import sys
import threading
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import IO, Any

import rumps
from AppKit import (
    NSAlert,
    NSAlertFirstButtonReturn,
    NSApplication,
    NSApplicationActivationPolicyAccessory,
    NSButton,
    NSControlStateValueOn,
    NSMakeRect,
    NSModalResponseOK,
    NSOpenPanel,
    NSScrollView,
    NSView,
)

from ilias_sync.config import (
    ConfigurationError,
    load_config,
    save_config,
    validate_course,
)
from ilias_sync.course_catalog import read_course_catalog
from ilias_sync.course_selection import apply_download_selection
from ilias_sync.database import (
    read_course_folders,
    read_database_status,
    read_latest_sync_summary,
)
from ilias_sync.error_guidance import ErrorGuidance, classify_job_error
from ilias_sync.file_filters import parse_extension_input
from ilias_sync.launch_agent import (
    is_launch_at_login_enabled,
    set_launch_at_login,
)
from ilias_sync.logging_config import sanitize_log_message
from ilias_sync.models import AppConfig, AppPaths, CourseConfig, DiscoveredCourse
from ilias_sync.notifications import format_sync_notification
from ilias_sync.runtime import command_for_cli
from ilias_sync.session_status import (
    LoginStatus,
    infer_local_login_status,
    login_button_title,
)
from ilias_sync.utils import get_app_paths


logger = logging.getLogger(__name__)
INSTAGRAM_URL = "https://www.instagram.com/alex3r45u/"
LOGIN_STATUS_FRESHNESS = timedelta(hours=1)


@dataclass(frozen=True, slots=True)
class JobResult:
    label: str
    return_code: int
    output: str
    refresh_discovered_courses: bool = False
    arguments: tuple[str, ...] = ()


class MenuBarAlreadyRunningError(RuntimeError):
    pass


class IliasSyncMenuBar(rumps.App):
    def __init__(
        self,
        config: AppConfig,
        paths: AppPaths,
        *,
        show_welcome: bool = False,
    ) -> None:
        super().__init__(
            "ILIAS Sync",
            title="ILIAS ○",
            quit_button="Beenden",
        )
        self.config = config
        self.paths = paths
        self.discovered_courses = read_course_catalog(paths.discovered_courses)
        self._events: queue.Queue[JobResult] = queue.Queue()
        self._busy = False
        self._last_output = "Noch kein Vorgang gestartet."
        self._last_failed_job: JobResult | None = None
        self._last_result_ok: bool | None = None
        self._login_status = infer_local_login_status(
            paths.browser_profile,
            config.browser,
        )
        self._login_checked_at: datetime | None = None
        self._last_status_refresh = datetime.min
        self._last_config_check = datetime.min
        self._next_auto_sync: datetime | None = None
        self._config_mtime_ns = self._mtime()

        self.status_item = self._info_item("Status: wird geladen …")
        self.target_item = rumps.MenuItem(
            "Zielordner: wird geprüft …", callback=self._choose_target
        )
        self.last_sync_item = self._info_item("Letzter Sync: –")
        self.next_sync_item = self._info_item("Automatischer Sync: aus")

        self.sync_item = rumps.MenuItem("Jetzt synchronisieren", callback=self._sync_all)
        self.login_item = rumps.MenuItem(
            login_button_title(self._login_status),
            callback=self._login,
        )
        self.last_output_item = rumps.MenuItem(
            "Letztes Ergebnis anzeigen …", callback=self._show_last_output
        )
        self.courses_menu = rumps.MenuItem("Kurse")
        self.settings_menu = rumps.MenuItem("Einstellungen")

        self.menu = [
            self.sync_item,
            self.courses_menu,
            self.login_item,
            rumps.separator,
            self.status_item,
            self.last_sync_item,
            self.next_sync_item,
            rumps.separator,
            self.target_item,
            rumps.MenuItem("Zielordner öffnen", callback=self._open_target),
            self.settings_menu,
            self.last_output_item,
            rumps.separator,
            self._info_item("Made by Alexander Palme"),
            rumps.MenuItem("📷  Instagram: @alex3r45u", callback=self._open_instagram),
        ]

        self._rebuild_courses()
        self._rebuild_settings()
        self._reset_auto_sync()
        self._refresh_status()
        self._timer = rumps.Timer(self._poll, 1)
        self._timer.start()
        self._welcome_timer: rumps.Timer | None = None
        if show_welcome:
            self._welcome_timer = rumps.Timer(self._show_welcome, 0.5)
            self._welcome_timer.start()

    def _show_welcome(self, timer: rumps.Timer) -> None:
        timer.stop()
        self._welcome_timer = None
        answer = rumps.alert(
            "Willkommen bei ILIAS Sync",
            "Die App läuft oben in der macOS-Menüleiste.\n\n"
            "1. Wähle zuerst deinen lokalen Zielordner.\n"
            "2. Melde dich danach bei ILIAS an.\n"
            "3. Lade unter ‚Kurse‘ deine Kursliste und wähle die gewünschten Kurse aus.\n\n"
            "Automatischer Sync und Start bei der Anmeldung sind standardmäßig aus.",
            ok="Zielordner wählen",
            cancel="Später",
        )
        if answer == 1:
            self._choose_target(None)

    @staticmethod
    def _info_item(title: str) -> rumps.MenuItem:
        return rumps.MenuItem(title, callback=None)

    def _mtime(self) -> int | None:
        try:
            return self.config.source_path.stat().st_mtime_ns
        except OSError:
            return None

    @staticmethod
    def _format_timestamp(value: str | None) -> str:
        if not value:
            return "–"
        try:
            return datetime.fromisoformat(value).astimezone().strftime("%d.%m.%Y %H:%M")
        except ValueError:
            return value

    def _set_busy(self, busy: bool, label: str | None = None) -> None:
        self._busy = busy
        self.sync_item.set_callback(None if busy else self._sync_all)
        self.login_item.set_callback(None if busy else self._login)
        if busy:
            self.title = "ILIAS …"
            self.status_item.title = f"Status: {label or 'beschäftigt'}"
        else:
            self.title = "ILIAS ✓" if self._last_result_ok is not False else "ILIAS ⚠"

    def _refresh_status(self) -> None:
        database = read_database_status(self.paths.database)
        target_exists = self.config.google_drive_path.is_dir()
        active_count = sum(course.enabled for course in self.config.courses)
        if not self._busy:
            if self._last_result_ok is False:
                self.status_item.title = "Status: letzter Vorgang fehlgeschlagen"
            elif target_exists:
                self.status_item.title = f"Status: bereit – {active_count} Kurse ausgewählt"
            else:
                self.status_item.title = "Status: Bitte Zielordner auswählen"
            self.title = "ILIAS ✓" if target_exists and self._last_result_ok is not False else "ILIAS ⚠"
        self.target_item.title = (
            f"Speicherort: {self.config.google_drive_path.name} …"
            if target_exists
            else "Speicherort auswählen …"
        )
        self.last_sync_item.title = (
            f"Letzter Sync: {self._format_timestamp(database.last_sync)}"
        )
        self._update_next_sync_title()
        self._last_status_refresh = datetime.now()

    def _update_next_sync_title(self) -> None:
        if self._next_auto_sync is None:
            self.next_sync_item.title = "Automatischer Sync: aus"
        else:
            self.next_sync_item.title = (
                f"Nächster Sync: {self._next_auto_sync.strftime('%H:%M')} Uhr"
            )

    def _reset_auto_sync(self) -> None:
        interval = self.config.sync_interval_minutes
        self._next_auto_sync = (
            datetime.now() + timedelta(minutes=interval) if interval else None
        )
        self._update_next_sync_title()

    def _poll(self, _timer: Any) -> None:
        while True:
            try:
                result = self._events.get_nowait()
            except queue.Empty:
                break
            self._finish_job(result)

        now = datetime.now()
        if (now - self._last_config_check).total_seconds() >= 10:
            self._last_config_check = now
            current_mtime = self._mtime()
            if current_mtime is not None and current_mtime != self._config_mtime_ns:
                self._reload_config(show_error=True)
        if (
            self._login_status is LoginStatus.VERIFIED
            and self._login_checked_at is not None
            and now - self._login_checked_at >= LOGIN_STATUS_FRESHNESS
        ):
            self._set_login_status(
                LoginStatus.SAVED_UNVERIFIED,
                checked_at=self._login_checked_at,
            )
        if self._next_auto_sync is not None and now >= self._next_auto_sync and not self._busy:
            self._start_job("Automatische Synchronisation", ["sync"])
            self._reset_auto_sync()

        if (now - self._last_status_refresh).total_seconds() >= 60:
            self._refresh_status()

    def _start_job(
        self,
        label: str,
        arguments: list[str],
        *,
        refresh_discovered_courses: bool = False,
    ) -> None:
        if self._busy:
            rumps.alert("ILIAS Sync", "Es läuft bereits ein Vorgang.")
            return
        self._set_busy(True, label)
        command = command_for_cli(self.config.source_path, *arguments)

        def worker() -> None:
            try:
                result = subprocess.run(
                    command,
                    cwd=self.config.source_path.parent,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    timeout=3_900,
                    check=False,
                )
                output = sanitize_log_message(result.stdout or "Keine Ausgabe.")
                event = JobResult(
                    label=label,
                    return_code=result.returncode,
                    output=output[-20_000:],
                    refresh_discovered_courses=refresh_discovered_courses,
                    arguments=tuple(arguments),
                )
            except (OSError, subprocess.SubprocessError) as exc:
                event = JobResult(
                    label=label,
                    return_code=1,
                    output=sanitize_log_message(str(exc)),
                    refresh_discovered_courses=refresh_discovered_courses,
                    arguments=tuple(arguments),
                )
            self._events.put(event)

        threading.Thread(target=worker, name="ilias-sync-job", daemon=True).start()

    def _finish_job(self, result: JobResult) -> None:
        self._last_output = result.output
        self._last_result_ok = result.return_code == 0
        if result.return_code == 0:
            self._set_login_status(LoginStatus.VERIFIED, checked_at=datetime.now())
            self._last_failed_job = None
            self.last_output_item.title = "Letztes Ergebnis anzeigen …"
            self.last_output_item.set_callback(self._show_last_output)
        else:
            self._last_failed_job = result
            guidance = classify_job_error(result.output, job_label=result.label)
            if guidance.action == "login":
                self._set_login_status(LoginStatus.REQUIRED)
            self.last_output_item.title = f"Problem lösen: {guidance.title} …"
            self.last_output_item.set_callback(self._show_last_problem)
        if result.return_code == 0 and result.refresh_discovered_courses:
            self.discovered_courses = read_course_catalog(self.paths.discovered_courses)
        self._rebuild_courses()
        self._set_busy(False)
        self._refresh_status()
        if self.config.notifications:
            try:
                if result.return_code != 0:
                    guidance = classify_job_error(result.output, job_label=result.label)
                    title, message = guidance.title, guidance.message
                elif "Synchronisation" in result.label:
                    summary = read_latest_sync_summary(self.paths.database)
                    if summary is not None:
                        title, message = format_sync_notification(summary)
                    else:
                        title, message = "ILIAS Sync", "Erfolgreich abgeschlossen."
                else:
                    title, message = "ILIAS Sync", "Erfolgreich abgeschlossen."
                rumps.notification(title, result.label, message, sound=False)
            except Exception as exc:
                logger.warning("Benachrichtigung fehlgeschlagen: %s", exc)
        if result.return_code != 0 and result.label != "Automatische Synchronisation":
            self._present_job_error(result)

    def _sync_all(self, _sender: Any) -> None:
        self._start_job("Synchronisation", ["sync"])

    def _login(self, _sender: Any) -> None:
        self._start_job("ILIAS-Login", ["login"])

    def _set_login_status(
        self,
        status: LoginStatus,
        *,
        checked_at: datetime | None = None,
    ) -> None:
        self._login_status = status
        self._login_checked_at = checked_at
        self.login_item.title = login_button_title(status, checked_at=checked_at)

    def _sync_course(self, course_name: str) -> None:
        self._start_job("Kurs-Synchronisation", ["sync", "--course", course_name])

    def _discover_courses(self, _sender: Any) -> None:
        self._start_job(
            "Kurse aus ILIAS laden",
            ["discover-courses"],
            refresh_discovered_courses=True,
        )

    def _show_last_output(self, _sender: Any) -> None:
        rumps.alert("Letztes Ergebnis", self._last_output[-4_000:])

    def _show_last_problem(self, _sender: Any) -> None:
        if self._last_failed_job is None:
            self._show_last_output(_sender)
            return
        self._present_job_error(self._last_failed_job)

    def _present_job_error(self, result: JobResult) -> None:
        guidance = classify_job_error(result.output, job_label=result.label)
        alert = NSAlert.alloc().init()
        alert.setMessageText_(guidance.title)
        alert.setInformativeText_(guidance.message)
        alert.addButtonWithTitle_(guidance.action_label)
        if guidance.action != "details":
            alert.addButtonWithTitle_("Details anzeigen")
        alert.addButtonWithTitle_("Schließen")
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        response = alert.runModal()
        if response == NSAlertFirstButtonReturn:
            self._run_recovery_action(guidance, result)
        elif guidance.action != "details" and response == NSAlertFirstButtonReturn + 1:
            self._show_last_output(None)

    def _run_recovery_action(
        self,
        guidance: ErrorGuidance,
        result: JobResult,
    ) -> None:
        if guidance.action == "login":
            self._login(None)
        elif guidance.action == "choose_target":
            self._choose_target(None)
        elif guidance.action == "refresh_courses":
            self._discover_courses(None)
        elif guidance.action == "retry":
            self._start_job(
                result.label,
                list(result.arguments),
                refresh_discovered_courses=result.refresh_discovered_courses,
            )
        else:
            self._show_last_output(None)

    def _rebuild_courses(self) -> None:
        if len(self.courses_menu):
            self.courses_menu.clear()
        active_count = sum(course.enabled for course in self.config.courses)
        self.courses_menu.title = f"Kurse ({active_count} ausgewählt)"
        self.courses_menu.add(
            rumps.MenuItem(
                "Kursliste aus ILIAS laden/aktualisieren …",
                callback=self._discover_courses,
            )
        )

        if self.discovered_courses:
            self.courses_menu.add(
                rumps.MenuItem(
                    f"Kurse auswählen … ({len(self.discovered_courses)} verfügbar)",
                    callback=self._open_course_selection,
                )
            )
        else:
            self.courses_menu.add(self._info_item("Noch keine ILIAS-Liste geladen"))
        self.courses_menu.add(rumps.separator)

        configured_menu = rumps.MenuItem("Ausgewählte Kurse verwalten")
        visible_courses = tuple(
            course
            for course in self.config.courses
            if course.name != "ILIAS Mannheim (Kursauswahl)"
        )
        for course in visible_courses:
            marker = "✓" if course.enabled else "–"
            course_item = rumps.MenuItem(f"{marker} {course.name}")
            course_item.add(
                rumps.MenuItem(
                    "Synchronisieren",
                    callback=lambda _sender, name=course.name: self._sync_course(name),
                )
            )
            folder_names = set(read_course_folders(self.paths.database, course.name))
            if course.include_folders is not None:
                folder_names.update(course.include_folders)
            sorted_folders = tuple(sorted(folder_names, key=str.casefold))
            selection_label = (
                "alle"
                if course.include_folders is None
                else f"{len(course.include_folders)} ausgewählt"
            )
            folder_menu = rumps.MenuItem(f"Ordnerauswahl ({selection_label})")
            all_folders = rumps.MenuItem(
                "Alle Ordner",
                callback=lambda _sender, name=course.name: self._select_all_course_folders(name),
            )
            all_folders.state = int(course.include_folders is None)
            folder_menu.add(all_folders)
            folder_menu.add(rumps.separator)
            if sorted_folders:
                for folder_name in sorted_folders:
                    folder_item = rumps.MenuItem(
                        folder_name,
                        callback=lambda _sender, course_name=course.name, value=folder_name: (
                            self._toggle_course_folder(course_name, value)
                        ),
                    )
                    folder_item.state = int(
                        course.include_folders is None
                        or folder_name in course.include_folders
                    )
                    folder_menu.add(folder_item)
            else:
                folder_menu.add(
                    self._info_item("Ordner erscheinen nach dem ersten Kurs-Sync")
                )
            folder_menu.add(rumps.separator)
            folder_menu.add(self._info_item("Dateien direkt im Kurs bleiben aktiv"))
            course_item.add(folder_menu)
            course_item.add(rumps.separator)
            course_item.add(
                rumps.MenuItem(
                    "Lokalen Ordner ändern …",
                    callback=lambda _sender, name=course.name: self._edit_target_folder(name),
                )
            )
            course_item.add(
                rumps.MenuItem(
                    "Entfernen …",
                    callback=lambda _sender, name=course.name: self._remove_course(name),
                )
            )
            configured_menu.add(course_item)
        if not visible_courses:
            configured_menu.add(self._info_item("Noch keine Kurse ausgewählt"))
        configured_menu.add(rumps.separator)
        configured_menu.add(rumps.MenuItem("Kurs manuell hinzufügen …", callback=self._add_course))
        self.courses_menu.add(configured_menu)

    def _configured_for_discovered(
        self, discovered: DiscoveredCourse
    ) -> CourseConfig | None:
        return next(
            (course for course in self.config.courses if course.url == discovered.url),
            None,
        )

    def _is_discovered_enabled(self, discovered: DiscoveredCourse) -> bool:
        configured = self._configured_for_discovered(discovered)
        return configured.enabled if configured is not None else False

    def _open_course_selection(self, _sender: Any) -> None:
        if not self.discovered_courses:
            rumps.alert(
                "Kursauswahl",
                "Bitte zuerst „Aus ILIAS aktualisieren …“ ausführen.",
            )
            return

        width = 560
        row_height = 28
        content_height = max(row_height, len(self.discovered_courses) * row_height)
        visible_height = min(content_height, 420)
        document = NSView.alloc().initWithFrame_(
            NSMakeRect(0, 0, width, content_height)
        )
        checkboxes: list[tuple[DiscoveredCourse, Any]] = []
        for index, discovered in enumerate(self.discovered_courses):
            kind = "Kurs" if discovered.object_type == "course" else "Gruppe"
            checkbox = NSButton.checkboxWithTitle_target_action_(
                f"{discovered.name}  [{kind}]", None, None
            )
            checkbox.setFrame_(
                NSMakeRect(
                    4,
                    content_height - ((index + 1) * row_height),
                    width - 12,
                    row_height,
                )
            )
            checkbox.setState_(
                NSControlStateValueOn if self._is_discovered_enabled(discovered) else 0
            )
            document.addSubview_(checkbox)
            checkboxes.append((discovered, checkbox))

        scroll = NSScrollView.alloc().initWithFrame_(
            NSMakeRect(0, 0, width, visible_height)
        )
        scroll.setHasVerticalScroller_(content_height > visible_height)
        scroll.setAutohidesScrollers_(True)
        scroll.setDocumentView_(document)

        alert = NSAlert.alloc().init()
        alert.setMessageText_("Welche Kurse sollen synchronisiert werden?")
        alert.setInformativeText_(
            "Du kannst mehrere Kurse auswählen. Erst mit „Speichern“ wird die Auswahl übernommen."
        )
        alert.setAccessoryView_(scroll)
        alert.addButtonWithTitle_("Speichern")
        alert.addButtonWithTitle_("Abbrechen")
        NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        if alert.runModal() != NSAlertFirstButtonReturn:
            return

        selected_urls = {
            discovered.url
            for discovered, checkbox in checkboxes
            if checkbox.state() == NSControlStateValueOn
        }
        courses = apply_download_selection(
            self.config.courses,
            self.discovered_courses,
            selected_urls,
        )
        self._persist(replace(self.config, courses=courses))

    def _select_all_course_folders(self, course_name: str) -> None:
        courses = tuple(
            replace(course, include_folders=None)
            if course.name == course_name
            else course
            for course in self.config.courses
        )
        self._persist(replace(self.config, courses=courses))

    def _toggle_course_folder(self, course_name: str, folder_name: str) -> None:
        current = next(course for course in self.config.courses if course.name == course_name)
        known = set(read_course_folders(self.paths.database, course_name))
        known.update(current.include_folders or ())
        known.add(folder_name)
        if current.include_folders is None:
            selected = known - {folder_name}
        else:
            selected = set(current.include_folders)
            if folder_name in selected:
                selected.remove(folder_name)
            else:
                selected.add(folder_name)
        include_folders = (
            None if selected == known else tuple(sorted(selected, key=str.casefold))
        )
        courses = tuple(
            replace(course, include_folders=include_folders)
            if course.name == course_name
            else course
            for course in self.config.courses
        )
        self._persist(replace(self.config, courses=courses))

    def _rebuild_settings(self) -> None:
        if len(self.settings_menu):
            self.settings_menu.clear()

        notifications = rumps.MenuItem(
            "Benachrichtigungen anzeigen", callback=self._toggle_notifications
        )
        notifications.state = int(self.config.notifications)
        remember_login = rumps.MenuItem(
            "Anmeldung merken und automatisch fortsetzen",
            callback=self._toggle_remember_login,
        )
        remember_login.state = int(
            self.config.remember_browser_login and self.config.auto_submit_saved_login
        )

        interval_menu = rumps.MenuItem("Automatischer Sync")
        intervals = (
            (0, "Aus"),
            (60, "Jede Stunde"),
            (180, "Alle 3 Stunden"),
            (360, "Alle 6 Stunden"),
            (720, "Alle 12 Stunden"),
            (1440, "Einmal täglich"),
        )
        for value, label in intervals:
            item = rumps.MenuItem(
                label,
                callback=lambda _sender, minutes=value: self._set_interval(minutes),
            )
            item.state = int(self.config.sync_interval_minutes == value)
            interval_menu.add(item)

        launch_item = rumps.MenuItem(
            "Beim Anmelden am Mac starten", callback=self._toggle_launch_at_login
        )
        launch_item.state = int(is_launch_at_login_enabled())

        self.settings_menu.add(remember_login)
        self.settings_menu.add(notifications)
        self.settings_menu.add(interval_menu)
        self.settings_menu.add(
            rumps.MenuItem(
                f"Dateitypen ausschließen ({len(self.config.excluded_extensions)}) …",
                callback=self._edit_excluded_extensions,
            )
        )
        self.settings_menu.add(launch_item)
        self.settings_menu.add(rumps.separator)
        self.settings_menu.add(
            rumps.MenuItem("Speicherort auswählen …", callback=self._choose_target)
        )

    def _persist(self, config: AppConfig) -> bool:
        try:
            save_config(config)
            self.config = load_config(config.source_path)
            self._config_mtime_ns = self._mtime()
            self._rebuild_courses()
            self._rebuild_settings()
            self._reset_auto_sync()
            self._refresh_status()
            return True
        except (ConfigurationError, OSError) as exc:
            rumps.alert("Einstellung nicht gespeichert", str(exc))
            return False

    def _toggle_notifications(self, _sender: Any) -> None:
        self._persist(replace(self.config, notifications=not self.config.notifications))

    def _toggle_remember_login(self, _sender: Any) -> None:
        currently_enabled = (
            self.config.remember_browser_login and self.config.auto_submit_saved_login
        )
        enable = not currently_enabled
        if enable:
            answer = rumps.alert(
                "Anmeldung merken",
                "Der nur für ILIAS verwendete Browser darf die Anmeldung lokal speichern "
                "und den offiziellen Anmelden-Knopf künftig automatisch betätigen. "
                "Zugangsdaten werden nicht in der App-Konfiguration gespeichert.",
                ok="Aktivieren",
                cancel="Abbrechen",
            )
            if answer != 1:
                return
        self._persist(
            replace(
                self.config,
                remember_browser_login=enable,
                auto_submit_saved_login=enable,
            )
        )

    def _set_interval(self, minutes: int) -> None:
        self._persist(replace(self.config, sync_interval_minutes=minutes))

    def _edit_excluded_extensions(self, _sender: Any) -> None:
        entered = self._prompt(
            "Dateitypen ausschließen",
            "Endungen mit Komma trennen, z. B. .mp4, .mov.\n"
            "Leeres Feld: alle Dateitypen erlauben. Vorhandene Dateien bleiben erhalten.",
            ", ".join(self.config.excluded_extensions),
        )
        if entered is None:
            return
        try:
            extensions = parse_extension_input(entered)
        except ValueError as exc:
            rumps.alert("Ungültige Dateiendung", str(exc))
            return
        self._persist(replace(self.config, excluded_extensions=extensions))

    def _toggle_launch_at_login(self, _sender: Any) -> None:
        enabled = not is_launch_at_login_enabled()
        try:
            set_launch_at_login(
                enabled,
                config_path=self.config.source_path,
                app_paths=self.paths,
            )
            self._rebuild_settings()
        except OSError as exc:
            rumps.alert("Start bei Anmeldung", f"Einstellung fehlgeschlagen: {exc}")

    def _choose_target(self, _sender: Any) -> None:
        panel = NSOpenPanel.openPanel()
        panel.setCanChooseDirectories_(True)
        panel.setCanChooseFiles_(False)
        panel.setAllowsMultipleSelection_(False)
        panel.setCanCreateDirectories_(True)
        panel.setDirectoryURL_(None)
        if panel.runModal() != NSModalResponseOK:
            return
        selected_url = panel.URL()
        if selected_url is not None:
            self._persist(
                replace(self.config, google_drive_path=Path(str(selected_url.path())))
            )

    @staticmethod
    def _prompt(title: str, message: str, default: str = "") -> str | None:
        response = rumps.Window(
            title=title,
            message=message,
            default_text=default,
            ok="Weiter",
            cancel="Abbrechen",
            dimensions=(520, 24),
        ).run()
        return response.text.strip() if response.clicked else None

    def _collect_course(self, existing: CourseConfig | None = None) -> CourseConfig | None:
        name = self._prompt(
            "ILIAS-Kurs",
            "Anzeigename des Kurses",
            existing.name if existing else "",
        )
        if name is None:
            return None
        url = self._prompt(
            "ILIAS-Kurs",
            "Vollständige ILIAS-Kurs-URL",
            existing.url if existing else "https://ilias.uni-mannheim.de/",
        )
        if url is None:
            return None
        target = self._prompt(
            "ILIAS-Kurs",
            "Lokaler Zielordner (relativ zum Google-Drive-Ziel)",
            existing.target_folder if existing else name,
        )
        if target is None:
            return None
        try:
            course = validate_course(
                name=name,
                url=url,
                target_folder=target,
                enabled=existing.enabled if existing is not None else True,
                include_folders=(
                    existing.include_folders if existing is not None else None
                ),
            )
        except ConfigurationError as exc:
            rumps.alert("Ungültiger Kurs", str(exc))
            return None
        duplicate = next(
            (
                item
                for item in self.config.courses
                if item.name.casefold() == course.name.casefold()
                and (existing is None or item.name.casefold() != existing.name.casefold())
            ),
            None,
        )
        if duplicate:
            rumps.alert("Ungültiger Kurs", "Ein Kurs mit diesem Namen existiert bereits.")
            return None
        return course

    def _add_course(self, _sender: Any) -> None:
        course = self._collect_course()
        if course is not None:
            self._persist(replace(self.config, courses=(*self.config.courses, course)))

    def _edit_target_folder(self, course_name: str) -> None:
        current = next(course for course in self.config.courses if course.name == course_name)
        target = self._prompt(
            "Lokaler Kursordner",
            f"Ordnername für „{current.name}“",
            current.target_folder,
        )
        if target is None:
            return
        try:
            updated = validate_course(
                name=current.name,
                url=current.url,
                target_folder=target,
                enabled=current.enabled,
                include_folders=current.include_folders,
            )
        except ConfigurationError as exc:
            rumps.alert("Ungültiger Ordnername", str(exc))
            return
        courses = tuple(
            updated if item.name == course_name else item
            for item in self.config.courses
        )
        self._persist(replace(self.config, courses=courses))

    def _remove_course(self, course_name: str) -> None:
        if len(self.config.courses) == 1:
            rumps.alert("Kurs entfernen", "Mindestens ein Kurs muss konfiguriert bleiben.")
            return
        answer = rumps.alert(
            "Kurs entfernen",
            f"Soll „{course_name}“ aus der Konfiguration entfernt werden?\n"
            "Lokale Dateien werden nicht gelöscht.",
            ok="Entfernen",
            cancel="Abbrechen",
        )
        if answer == 1:
            courses = tuple(item for item in self.config.courses if item.name != course_name)
            self._persist(replace(self.config, courses=courses))

    def _reload_config(self, *, show_error: bool) -> None:
        try:
            previous_interval = self.config.sync_interval_minutes
            self.config = load_config(self.config.source_path)
            self._config_mtime_ns = self._mtime()
            self._rebuild_courses()
            self._rebuild_settings()
            if previous_interval != self.config.sync_interval_minutes:
                self._reset_auto_sync()
            self._refresh_status()
        except ConfigurationError as exc:
            if show_error:
                rumps.alert("Konfiguration kann nicht geladen werden", str(exc))

    @staticmethod
    def _open_path(path: Path, *, require_exists: bool = True) -> None:
        if require_exists and not path.exists():
            rumps.alert("ILIAS Sync", f"Pfad nicht gefunden:\n{path}")
            return
        try:
            subprocess.Popen(
                ["open", str(path)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            rumps.alert("ILIAS Sync", f"Pfad konnte nicht geöffnet werden: {exc}")

    def _open_target(self, _sender: Any) -> None:
        self._open_path(self.config.google_drive_path)

    @staticmethod
    def _open_instagram(_sender: Any) -> None:
        try:
            subprocess.Popen(
                ["open", INSTAGRAM_URL],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        except OSError as exc:
            rumps.alert("Instagram", f"Profil konnte nicht geöffnet werden: {exc}")


def run_menubar(
    config: AppConfig,
    paths: AppPaths | None = None,
    *,
    show_welcome: bool = False,
) -> None:
    if sys.platform != "darwin":
        raise RuntimeError("Die Menüleisten-App ist nur unter macOS verfügbar")
    # A menu-bar-only helper must not appear as a regular Python application in
    # the Dock or in the Cmd+Tab application switcher.
    NSApplication.sharedApplication().setActivationPolicy_(
        NSApplicationActivationPolicyAccessory
    )
    resolved_paths = paths or get_app_paths()
    lock_path = resolved_paths.root / "menubar.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    lock_handle: IO[str] = lock_path.open("a+", encoding="utf-8")
    try:
        fcntl.flock(lock_handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock_handle.close()
        raise MenuBarAlreadyRunningError("ILIAS Sync läuft bereits in der Menüleiste") from None
    try:
        IliasSyncMenuBar(config, resolved_paths, show_welcome=show_welcome).run()
    finally:
        lock_handle.close()
