"""Native-feeling Windows tray application backed by the existing CLI."""

from __future__ import annotations

import os
import queue
import subprocess
import sys
import threading
import webbrowser
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

from ilias_sync import winapi
from ilias_sync.bootstrap import DEFAULT_ILIAS_URL
from ilias_sync.config import (
    ConfigurationError,
    load_config,
    save_config,
    validate_course,
)
from ilias_sync.course_catalog import read_course_catalog
from ilias_sync.course_selection import apply_download_selection
from ilias_sync.error_guidance import classify_job_error
from ilias_sync.database import (
    read_course_folders,
    read_database_status,
    read_latest_sync_summary,
)
from ilias_sync.file_filters import parse_extension_input
from ilias_sync.logging_config import sanitize_log_message
from ilias_sync.models import AppConfig, AppPaths, CourseConfig, DiscoveredCourse
from ilias_sync.notifications import format_sync_notification
from ilias_sync.runtime import command_for_cli, resource_path
from ilias_sync.utils import sanitize_filename
from ilias_sync.windows_autostart import (
    is_windows_autostart_enabled,
    set_windows_autostart,
)


INSTAGRAM_URL = "https://www.instagram.com/alex3r45u/"
SETUP_COURSE_NAME = "ILIAS Mannheim (Kursauswahl)"
INTERVALS = {
    "Aus": 0,
    "Jede Stunde": 60,
    "Alle 3 Stunden": 180,
    "Alle 6 Stunden": 360,
    "Alle 12 Stunden": 720,
    "Einmal täglich": 1440,
}


# Standby detection: the 200 ms poll loop pauses while the PC sleeps.
WAKEUP_GAP_SECONDS = 15
WAKEUP_GRACE_SECONDS = 20


@dataclass(frozen=True, slots=True)
class JobLine:
    text: str


@dataclass(frozen=True, slots=True)
class JobResult:
    label: str
    return_code: int
    output: str
    refresh_courses: bool = False


class WindowsAppAlreadyRunningError(RuntimeError):
    pass


class WindowsDesktopApp:
    def __init__(
        self,
        config: AppConfig,
        paths: AppPaths,
        *,
        show_welcome: bool = False,
        start_hidden: bool = False,
    ) -> None:
        self.config = config
        self.paths = paths
        self.discovered_courses = read_course_catalog(paths.discovered_courses)
        self._events: queue.Queue[JobResult | JobLine] = queue.Queue()
        self._current_process: subprocess.Popen[str] | None = None
        self._busy = False
        self._last_output = "Noch kein Vorgang gestartet."
        self._next_auto_sync: datetime | None = None
        self._last_poll_at = datetime.now()
        self._last_status_refresh = datetime.min
        self._tray_icon: Any = None
        self._course_vars: dict[str, tk.BooleanVar] = {}
        self._visible_courses: tuple[CourseConfig, ...] = ()

        self.root = tk.Tk()
        self.root.title("ILIAS Sync")
        self.root.geometry("760x650")
        self.root.minsize(680, 560)
        self.root.protocol("WM_DELETE_WINDOW", self.hide_window)
        self._configure_style()
        self._apply_window_icon()

        self.status_var = tk.StringVar(value="Status wird geladen …")
        self.last_sync_var = tk.StringVar(value="Letzter Sync: –")
        self.next_sync_var = tk.StringVar(value="Automatischer Sync: aus")
        self.target_var = tk.StringVar(value=str(config.google_drive_path))
        self.job_var = tk.StringVar(value="Bereit")
        self.interval_var = tk.StringVar(value=self._interval_label(config.sync_interval_minutes))
        self.remember_var = tk.BooleanVar(
            value=config.remember_browser_login and config.auto_submit_saved_login
        )
        self.notifications_var = tk.BooleanVar(value=config.notifications)
        self.excluded_extensions_var = tk.StringVar(
            value=", ".join(config.excluded_extensions)
        )
        self.autostart_var = tk.BooleanVar(value=is_windows_autostart_enabled())

        self._build_ui()
        self._rebuild_course_checkboxes()
        self._rebuild_configured_courses()
        self._reset_auto_sync()
        self._refresh_status()
        self._start_tray()
        self.root.after(400, self._poll)

        if start_hidden and not show_welcome:
            self.root.withdraw()
        if show_welcome:
            self.root.after(500, self._show_welcome)

    def _configure_style(self) -> None:
        style = ttk.Style(self.root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
        style.configure("Title.TLabel", font=("Segoe UI", 20, "bold"))
        style.configure("Heading.TLabel", font=("Segoe UI", 11, "bold"))
        style.configure("Status.TLabel", font=("Segoe UI", 10))
        style.configure("Primary.TButton", font=("Segoe UI", 10, "bold"), padding=(14, 9))
        style.configure("TButton", padding=(10, 7))

    def _apply_window_icon(self) -> None:
        try:
            self.root.iconbitmap(default=str(resource_path("assets/ilias-sync.ico")))
        except (OSError, tk.TclError):
            pass

    def _build_ui(self) -> None:
        outer = ttk.Frame(self.root, padding=18)
        outer.pack(fill="both", expand=True)

        header = ttk.Frame(outer)
        header.pack(fill="x", pady=(0, 14))
        try:
            image = tk.PhotoImage(file=str(resource_path("assets/ilias-sync.png")))
            factor = max(1, image.width() // 64)
            self._header_image = image.subsample(factor, factor)
            ttk.Label(header, image=self._header_image).pack(side="left", padx=(0, 12))
        except tk.TclError:
            self._header_image = None
        title = ttk.Frame(header)
        title.pack(side="left", fill="x", expand=True)
        ttk.Label(title, text="ILIAS Sync", style="Title.TLabel").pack(anchor="w")
        ttk.Label(title, textvariable=self.job_var, style="Status.TLabel").pack(anchor="w")

        notebook = ttk.Notebook(outer)
        notebook.pack(fill="both", expand=True)
        overview = ttk.Frame(notebook, padding=16)
        courses = ttk.Frame(notebook, padding=16)
        settings = ttk.Frame(notebook, padding=16)
        notebook.add(overview, text="Übersicht")
        notebook.add(courses, text="Kurse")
        notebook.add(settings, text="Einstellungen")

        self._build_overview(overview, notebook, courses)
        self._build_courses(courses)
        self._build_settings(settings)

    def _build_overview(self, parent: ttk.Frame, notebook: ttk.Notebook, courses: ttk.Frame) -> None:
        status_box = ttk.LabelFrame(parent, text="Status", padding=14)
        status_box.pack(fill="x", pady=(0, 14))
        ttk.Label(status_box, textvariable=self.status_var, style="Heading.TLabel").pack(anchor="w")
        ttk.Label(status_box, textvariable=self.last_sync_var).pack(anchor="w", pady=(6, 0))
        ttk.Label(status_box, textvariable=self.next_sync_var).pack(anchor="w", pady=(3, 0))

        actions = ttk.Frame(parent)
        actions.pack(fill="x", pady=(0, 14))
        self.sync_button = ttk.Button(
            actions,
            text="Jetzt synchronisieren",
            style="Primary.TButton",
            command=lambda: self._start_job("Synchronisation", ["sync"]),
        )
        self.sync_button.pack(side="left", padx=(0, 8))
        self.login_button = ttk.Button(
            actions,
            text="Bei ILIAS anmelden",
            command=lambda: self._start_job("ILIAS-Anmeldung", ["login"]),
        )
        self.login_button.pack(side="left", padx=(0, 8))
        self.cancel_button = ttk.Button(
            actions,
            text="Abbrechen",
            command=self._cancel_current_job,
            state="disabled",
        )
        self.cancel_button.pack(side="left", padx=(0, 8))
        ttk.Button(
            actions,
            text="Kurse auswählen",
            command=lambda: notebook.select(courses),
        ).pack(side="left")

        target_box = ttk.LabelFrame(parent, text="Speicherort", padding=14)
        target_box.pack(fill="x", pady=(0, 14))
        ttk.Label(target_box, textvariable=self.target_var, wraplength=650).pack(anchor="w")
        target_actions = ttk.Frame(target_box)
        target_actions.pack(fill="x", pady=(10, 0))
        ttk.Button(target_actions, text="Ändern …", command=self._choose_target).pack(
            side="left", padx=(0, 8)
        )
        ttk.Button(target_actions, text="Ordner öffnen", command=self._open_target).pack(
            side="left"
        )

        details_box = ttk.LabelFrame(parent, text="Letztes Ergebnis", padding=10)
        details_box.pack(fill="both", expand=True)
        self.details = tk.Text(
            details_box,
            height=9,
            wrap="word",
            relief="flat",
            background="#f5f6f8",
            font=("Segoe UI", 9),
        )
        self.details.pack(fill="both", expand=True)
        self._set_details(self._last_output)

    def _build_courses(self, parent: ttk.Frame) -> None:
        toolbar = ttk.Frame(parent)
        toolbar.pack(fill="x", pady=(0, 10))
        self.discover_button = ttk.Button(
            toolbar,
            text="Kursliste aus ILIAS laden/aktualisieren",
            command=lambda: self._start_job(
                "Kurse aus ILIAS laden",
                ["discover-courses"],
                refresh_courses=True,
            ),
        )
        self.discover_button.pack(side="left", padx=(0, 8))
        ttk.Button(toolbar, text="Auswahl speichern", command=self._save_course_selection).pack(
            side="left"
        )

        available_box = ttk.LabelFrame(parent, text="Verfügbare Kurse", padding=8)
        available_box.pack(fill="both", expand=True, pady=(0, 12))
        self.course_canvas = tk.Canvas(available_box, height=210, highlightthickness=0)
        scrollbar = ttk.Scrollbar(available_box, orient="vertical", command=self.course_canvas.yview)
        self.course_list_frame = ttk.Frame(self.course_canvas)
        self.course_list_frame.bind(
            "<Configure>",
            lambda _event: self.course_canvas.configure(
                scrollregion=self.course_canvas.bbox("all")
            ),
        )
        self.course_canvas.create_window((0, 0), window=self.course_list_frame, anchor="nw")
        self.course_canvas.configure(yscrollcommand=scrollbar.set)
        self.course_canvas.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")

        configured_box = ttk.LabelFrame(parent, text="Ausgewählte Kurse verwalten", padding=8)
        configured_box.pack(fill="both", expand=True)
        self.configured_list = tk.Listbox(
            configured_box,
            height=6,
            exportselection=False,
            font=("Segoe UI", 10),
        )
        self.configured_list.pack(fill="both", expand=True)
        course_actions = ttk.Frame(configured_box)
        course_actions.pack(fill="x", pady=(8, 0))
        ttk.Button(course_actions, text="Nur diesen Kurs synchronisieren", command=self._sync_selected_course).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(course_actions, text="Ordner auswählen …", command=self._choose_course_folders).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(course_actions, text="Lokalen Ordner ändern …", command=self._rename_target_folder).pack(
            side="left", padx=(0, 6)
        )
        ttk.Button(course_actions, text="Entfernen", command=self._remove_selected_course).pack(
            side="left"
        )
        ttk.Button(parent, text="Kurs manuell hinzufügen …", command=self._add_course).pack(
            anchor="w", pady=(10, 0)
        )

    def _build_settings(self, parent: ttk.Frame) -> None:
        ttk.Label(parent, text="Automatischer Sync", style="Heading.TLabel").pack(anchor="w")
        interval = ttk.Combobox(
            parent,
            textvariable=self.interval_var,
            values=tuple(INTERVALS),
            state="readonly",
            width=28,
        )
        interval.pack(anchor="w", pady=(6, 18))
        interval.bind("<<ComboboxSelected>>", lambda _event: self._change_interval())

        ttk.Checkbutton(
            parent,
            text="Anmeldung merken und automatisch fortsetzen",
            variable=self.remember_var,
            command=self._change_remember_login,
        ).pack(anchor="w", pady=5)
        ttk.Checkbutton(
            parent,
            text="Windows-Benachrichtigungen anzeigen",
            variable=self.notifications_var,
            command=self._change_notifications,
        ).pack(anchor="w", pady=5)
        ttk.Checkbutton(
            parent,
            text="Beim Anmelden bei Windows starten",
            variable=self.autostart_var,
            command=self._change_autostart,
        ).pack(anchor="w", pady=5)

        ttk.Label(parent, text="Dateitypen ausschließen", style="Heading.TLabel").pack(
            anchor="w", pady=(22, 3)
        )
        ttk.Label(
            parent,
            text="Endungen mit Komma trennen, z. B. .mp4, .mov. Leeres Feld erlaubt alle Typen.",
        ).pack(anchor="w")
        excluded_row = ttk.Frame(parent)
        excluded_row.pack(fill="x", pady=(7, 0))
        ttk.Entry(
            excluded_row,
            textvariable=self.excluded_extensions_var,
            width=42,
        ).pack(side="left", padx=(0, 8))
        ttk.Button(
            excluded_row,
            text="Speichern",
            command=self._change_excluded_extensions,
        ).pack(side="left")

        ttk.Separator(parent).pack(fill="x", pady=22)
        ttk.Button(parent, text="Speicherort auswählen …", command=self._choose_target).pack(
            anchor="w"
        )
        ttk.Label(parent, text="Made by Alexander Palme").pack(anchor="w", pady=(30, 3))
        instagram = ttk.Label(
            parent,
            text="📷  Instagram: @alex3r45u",
            foreground="#1264e8",
            cursor="hand2",
        )
        instagram.pack(anchor="w")
        instagram.bind("<Button-1>", lambda _event: webbrowser.open(INSTAGRAM_URL))

    @staticmethod
    def _interval_label(minutes: int) -> str:
        return next((label for label, value in INTERVALS.items() if value == minutes), "Aus")

    @staticmethod
    def _format_timestamp(value: str | None) -> str:
        if not value:
            return "–"
        try:
            return datetime.fromisoformat(value).astimezone().strftime("%d.%m.%Y %H:%M")
        except ValueError:
            return value

    def _refresh_status(self) -> None:
        status = read_database_status(self.paths.database)
        active = sum(course.enabled for course in self.config.courses)
        if not self.config.google_drive_path.is_dir():
            self.status_var.set("Bitte einen gültigen Speicherort auswählen")
        elif self._busy:
            self.status_var.set("Vorgang läuft …")
        else:
            self.status_var.set(f"Bereit – {active} Kurse ausgewählt")
        self.last_sync_var.set(f"Letzter Sync: {self._format_timestamp(status.last_sync)}")
        self.target_var.set(str(self.config.google_drive_path))
        if self._next_auto_sync is None:
            self.next_sync_var.set("Automatischer Sync: aus")
        else:
            self.next_sync_var.set(
                f"Nächster Sync: {self._next_auto_sync.strftime('%d.%m. %H:%M')} Uhr"
            )
        self._last_status_refresh = datetime.now()

    def _reset_auto_sync(self) -> None:
        minutes = self.config.sync_interval_minutes
        self._next_auto_sync = (
            datetime.now() + timedelta(minutes=minutes) if minutes else None
        )
        self._refresh_status()

    def _poll(self) -> None:
        while True:
            try:
                event = self._events.get_nowait()
            except queue.Empty:
                break
            if isinstance(event, JobLine):
                self._append_details(event.text)
                if "Anmeldung erforderlich" in event.text or "geöffneten Firefox" in event.text:
                    self.status_var.set("Bitte im Firefox-Fenster anmelden …")
            elif isinstance(event, JobResult):
                self._finish_job(event)

        now = datetime.now()
        if (now - self._last_poll_at).total_seconds() > WAKEUP_GAP_SECONDS:
            # The 200 ms poll loop stood still: the PC was in standby. Give
            # Windows time to rejoin the WLAN before a due auto-sync starts.
            if self._next_auto_sync is not None:
                self._next_auto_sync = max(
                    self._next_auto_sync,
                    now + timedelta(seconds=WAKEUP_GRACE_SECONDS),
                )
                self._refresh_status()
        self._last_poll_at = now
        if self._next_auto_sync is not None and now >= self._next_auto_sync and not self._busy:
            self._start_job("Automatische Synchronisation", ["sync"])
            self._reset_auto_sync()
        if (now - self._last_status_refresh).total_seconds() >= 10:
            self._refresh_status()
        self.root.after(200, self._poll)

    def _cancel_current_job(self) -> None:
        if not self._busy:
            return
        proc = self._current_process
        if proc is not None:
            try:
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    creationflags=creationflags,
                    check=False,
                )
            except Exception:
                try:
                    proc.terminate()
                except OSError:
                    pass
        self._events.put(
            JobResult(
                "Abgebrochen",
                1,
                "Vorgang wurde vom Benutzer abgebrochen.",
            )
        )

    def _append_details(self, text: str) -> None:
        self.details.configure(state="normal")
        self.details.insert("end", text)
        self.details.see("end")
        self.details.configure(state="disabled")

    def _start_job(
        self,
        label: str,
        arguments: list[str],
        *,
        refresh_courses: bool = False,
    ) -> None:
        if self._busy:
            messagebox.showinfo("ILIAS Sync", "Es läuft bereits ein Vorgang.")
            return
        self._busy = True
        self.job_var.set(label)
        for button in (self.sync_button, self.login_button, self.discover_button):
            button.configure(state="disabled")
        self.cancel_button.configure(state="normal")
        if label == "ILIAS-Anmeldung":
            self.status_var.set("Browser öffnet … Bitte im Firefox anmelden")
        else:
            self._refresh_status()
        self._set_details(f"[{label}] Vorgang wird gestartet …\n")
        command = command_for_cli(self.config.source_path, *arguments)

        def worker() -> None:
            collected: list[str] = []
            return_code = 0
            try:
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                env = os.environ.copy()
                env["PYTHONIOENCODING"] = "utf-8"
                proc = subprocess.Popen(
                    command,
                    cwd=self.config.source_path.parent,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    creationflags=creationflags,
                    env=env,
                )
                self._current_process = proc

                if proc.stdout is not None:
                    for line in iter(proc.stdout.readline, ""):
                        if not line:
                            break
                        collected.append(line)
                        self._events.put(JobLine(line))
                    proc.stdout.close()

                proc.wait()
                return_code = proc.returncode
            except (OSError, subprocess.SubprocessError) as exc:
                msg = str(exc) + "\n"
                collected.append(msg)
                self._events.put(JobLine(msg))
                return_code = 1
            finally:
                self._current_process = None

            full_output = "".join(collected)
            event = JobResult(
                label,
                return_code,
                sanitize_log_message(full_output or "Keine Ausgabe."),
                refresh_courses,
            )
            self._events.put(event)

        threading.Thread(target=worker, name="ilias-sync-windows-job", daemon=True).start()

    def _finish_job(self, result: JobResult) -> None:
        self._busy = False
        self._last_output = result.output[-20_000:]
        self._set_details(self._last_output)
        if result.return_code == 0:
            self.job_var.set("Bereit")
        else:
            # Wie in der macOS-App: verständlicher Grund + was zu tun ist
            guidance = classify_job_error(result.output, job_label=result.label)
            self.job_var.set(f"Fehlgeschlagen: {guidance.title}")
        for button in (self.sync_button, self.login_button, self.discover_button):
            button.configure(state="normal")
        self.cancel_button.configure(state="disabled")
        if result.return_code == 0 and result.refresh_courses:
            self.discovered_courses = read_course_catalog(self.paths.discovered_courses)
            self._rebuild_course_checkboxes()
        self._refresh_status()
        self._notify_result(result)

    def _notify_result(self, result: JobResult) -> None:
        if not self.config.notifications or self._tray_icon is None:
            return
        if result.return_code == 0 and "Synchronisation" in result.label:
            summary = read_latest_sync_summary(self.paths.database)
        else:
            summary = None
        if result.return_code != 0:
            guidance = classify_job_error(result.output, job_label=result.label)
            title, message = guidance.title, guidance.message
        elif summary is not None:
            title, message = format_sync_notification(summary)
        else:
            title = "ILIAS Sync"
            message = (
                f"{result.label} abgeschlossen."
                if result.return_code == 0
                else f"{result.label} fehlgeschlagen."
            )
        try:
            self._tray_icon.notify(message, title)
        except Exception:
            pass

    def _set_details(self, text: str) -> None:
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("1.0", text)
        self.details.configure(state="disabled")

    def _configured_for(self, discovered: DiscoveredCourse) -> CourseConfig | None:
        return next(
            (course for course in self.config.courses if course.url == discovered.url),
            None,
        )

    def _rebuild_course_checkboxes(self) -> None:
        for child in self.course_list_frame.winfo_children():
            child.destroy()
        self._course_vars.clear()
        if not self.discovered_courses:
            ttk.Label(
                self.course_list_frame,
                text="Noch keine Kursliste geladen. Bitte zuerst bei ILIAS anmelden.",
            ).pack(anchor="w", padx=6, pady=8)
            return
        for discovered in self.discovered_courses:
            configured = self._configured_for(discovered)
            variable = tk.BooleanVar(value=bool(configured and configured.enabled))
            self._course_vars[discovered.url] = variable
            kind = "Kurs" if discovered.object_type == "course" else "Gruppe"
            ttk.Checkbutton(
                self.course_list_frame,
                text=f"{discovered.name}  [{kind}]",
                variable=variable,
            ).pack(anchor="w", fill="x", padx=6, pady=3)

    def _save_course_selection(self) -> None:
        if not self.discovered_courses:
            messagebox.showinfo(
                "Kursauswahl",
                "Bitte zuerst die Kursliste aus ILIAS laden.",
            )
            return
        selected = {url for url, variable in self._course_vars.items() if variable.get()}
        courses = apply_download_selection(
            self.config.courses,
            self.discovered_courses,
            selected,
        )
        if self._persist(replace(self.config, courses=courses)):
            self.job_var.set("Kursauswahl gespeichert")

    def _rebuild_configured_courses(self) -> None:
        self._visible_courses = tuple(
            course for course in self.config.courses if course.name != SETUP_COURSE_NAME
        )
        self.configured_list.delete(0, "end")
        for course in self._visible_courses:
            marker = "✓" if course.enabled else "–"
            self.configured_list.insert("end", f"{marker}  {course.name}")

    def _selected_course(self) -> CourseConfig | None:
        selection = self.configured_list.curselection()
        if not selection:
            messagebox.showinfo("Kurs auswählen", "Bitte zuerst einen Kurs markieren.")
            return None
        return self._visible_courses[int(selection[0])]

    def _sync_selected_course(self) -> None:
        course = self._selected_course()
        if course is not None:
            self._start_job(
                "Kurs-Synchronisation",
                ["sync", "--course", course.name],
            )

    def _choose_course_folders(self) -> None:
        course = self._selected_course()
        if course is None:
            return
        names = set(read_course_folders(self.paths.database, course.name))
        names.update(course.include_folders or ())
        if not names:
            messagebox.showinfo(
                "Ordnerauswahl",
                "Die Ordner erscheinen nach der ersten Synchronisation dieses Kurses.",
            )
            return

        dialog = tk.Toplevel(self.root)
        dialog.title(f"Ordner – {course.name}")
        dialog.transient(self.root)
        dialog.grab_set()
        body = ttk.Frame(dialog, padding=16)
        body.pack(fill="both", expand=True)
        all_var = tk.BooleanVar(value=course.include_folders is None)
        variables: dict[str, tk.BooleanVar] = {}

        def select_all() -> None:
            if all_var.get():
                for variable in variables.values():
                    variable.set(True)

        ttk.Checkbutton(
            body,
            text="Alle Ordner",
            variable=all_var,
            command=select_all,
        ).pack(anchor="w", pady=(0, 8))
        for name in sorted(names, key=str.casefold):
            variable = tk.BooleanVar(
                value=course.include_folders is None or name in course.include_folders
            )
            variables[name] = variable

            def changed(value: tk.BooleanVar = variable) -> None:
                if not value.get():
                    all_var.set(False)

            ttk.Checkbutton(body, text=name, variable=variable, command=changed).pack(
                anchor="w", pady=2
            )

        def save() -> None:
            selected = tuple(name for name, variable in variables.items() if variable.get())
            include = None if all_var.get() or len(selected) == len(variables) else selected
            courses = tuple(
                replace(item, include_folders=include)
                if item.name == course.name
                else item
                for item in self.config.courses
            )
            if self._persist(replace(self.config, courses=courses)):
                dialog.destroy()

        ttk.Button(body, text="Speichern", command=save).pack(anchor="e", pady=(14, 0))

    def _rename_target_folder(self) -> None:
        course = self._selected_course()
        if course is None:
            return
        target = simpledialog.askstring(
            "Lokaler Kursordner",
            f"Ordnername für „{course.name}“:",
            initialvalue=course.target_folder,
            parent=self.root,
        )
        if target is None:
            return
        try:
            updated = validate_course(
                name=course.name,
                url=course.url,
                target_folder=target,
                enabled=course.enabled,
                include_folders=course.include_folders,
            )
        except ConfigurationError as exc:
            messagebox.showerror("Ungültiger Ordnername", str(exc))
            return
        courses = tuple(
            updated if item.name == course.name else item for item in self.config.courses
        )
        self._persist(replace(self.config, courses=courses))

    def _remove_selected_course(self) -> None:
        course = self._selected_course()
        if course is None:
            return
        if not messagebox.askyesno(
            "Kurs entfernen",
            f"„{course.name}“ aus der Auswahl entfernen?\n\nLokale Dateien bleiben erhalten.",
        ):
            return
        courses = tuple(item for item in self.config.courses if item.name != course.name)
        if not courses:
            messagebox.showerror("Kurs entfernen", "Mindestens ein Kurs muss erhalten bleiben.")
            return
        self._persist(replace(self.config, courses=courses))

    def _add_course(self) -> None:
        name = simpledialog.askstring("Kurs hinzufügen", "Name des Kurses:", parent=self.root)
        if not name:
            return
        url = simpledialog.askstring(
            "Kurs hinzufügen",
            "Vollständige ILIAS-Kurs-URL:",
            initialvalue=DEFAULT_ILIAS_URL,
            parent=self.root,
        )
        if not url:
            return
        target = simpledialog.askstring(
            "Kurs hinzufügen",
            "Lokaler Ordnername:",
            initialvalue=sanitize_filename(name),
            parent=self.root,
        )
        if not target:
            return
        try:
            course = validate_course(
                name=name,
                url=url,
                target_folder=target,
                enabled=True,
            )
        except ConfigurationError as exc:
            messagebox.showerror("Ungültiger Kurs", str(exc))
            return
        if any(item.name.casefold() == course.name.casefold() for item in self.config.courses):
            messagebox.showerror("Kurs hinzufügen", "Dieser Kursname existiert bereits.")
            return
        self._persist(replace(self.config, courses=(*self.config.courses, course)))

    def _persist(self, config: AppConfig) -> bool:
        try:
            save_config(config)
            self.config = load_config(config.source_path)
        except (ConfigurationError, OSError) as exc:
            messagebox.showerror("Einstellung nicht gespeichert", str(exc))
            return False
        self.interval_var.set(self._interval_label(self.config.sync_interval_minutes))
        self.remember_var.set(
            self.config.remember_browser_login and self.config.auto_submit_saved_login
        )
        self.notifications_var.set(self.config.notifications)
        self.excluded_extensions_var.set(", ".join(self.config.excluded_extensions))
        self._rebuild_configured_courses()
        self._rebuild_course_checkboxes()
        self._reset_auto_sync()
        return True

    def _choose_target(self) -> None:
        selected = filedialog.askdirectory(
            parent=self.root,
            title="Speicherort für ILIAS-Dateien auswählen",
            initialdir=(
                str(self.config.google_drive_path)
                if self.config.google_drive_path.exists()
                else str(Path.home())
            ),
            mustexist=False,
        )
        if selected:
            self._persist(
                replace(self.config, google_drive_path=Path(selected).resolve(strict=False))
            )

    def _open_target(self) -> None:
        target = self.config.google_drive_path
        if not target.is_dir():
            messagebox.showerror("Speicherort", f"Ordner nicht gefunden:\n{target}")
            return
        os.startfile(str(target))

    def _change_interval(self) -> None:
        self._persist(
            replace(
                self.config,
                sync_interval_minutes=INTERVALS.get(self.interval_var.get(), 0),
            )
        )

    def _change_remember_login(self) -> None:
        enable = self.remember_var.get()
        if enable and not messagebox.askokcancel(
            "Anmeldung merken",
            "Der nur für ILIAS verwendete Browser darf die Anmeldung lokal speichern "
            "und den offiziellen Anmelden-Knopf automatisch betätigen. Das Passwort "
            "wird nicht in der App-Konfiguration gespeichert.",
        ):
            self.remember_var.set(False)
            return
        self._persist(
            replace(
                self.config,
                remember_browser_login=enable,
                auto_submit_saved_login=enable,
            )
        )

    def _change_notifications(self) -> None:
        self._persist(replace(self.config, notifications=self.notifications_var.get()))

    def _change_excluded_extensions(self) -> None:
        try:
            extensions = parse_extension_input(self.excluded_extensions_var.get())
        except ValueError as exc:
            messagebox.showerror("Ungültige Dateiendung", str(exc))
            return
        self._persist(replace(self.config, excluded_extensions=extensions))

    def _change_autostart(self) -> None:
        try:
            set_windows_autostart(
                self.autostart_var.get(),
                config_path=self.config.source_path,
            )
        except OSError as exc:
            self.autostart_var.set(is_windows_autostart_enabled())
            messagebox.showerror("Windows-Autostart", str(exc))

    def _promote_tray_icon_until_found(self, attempt: int = 0) -> None:
        """Windows legt den Registry-Eintrag erst kurz nach dem ersten Anzeigen des
        Symbols an. Statt alle 10 s für immer die Registry zu durchsuchen: so lange
        nachfassen, bis der Eintrag gefunden ist – höchstens eine Minute lang."""
        if self._promote_tray_icon() or attempt >= 11:
            return
        self.root.after(5000, lambda: self._promote_tray_icon_until_found(attempt + 1))

    def _promote_tray_icon(self) -> bool:
        found = False
        try:
            import winreg

            base = r"Control Panel\NotifyIconSettings"
            with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER, base, 0, winreg.KEY_READ | winreg.KEY_WRITE
            ) as root_key:
                num_subkeys = winreg.QueryInfoKey(root_key)[0]
                for i in range(num_subkeys):
                    try:
                        subkey_name = winreg.EnumKey(root_key, i)
                        with winreg.OpenKey(
                            root_key, subkey_name, 0, winreg.KEY_READ | winreg.KEY_SET_VALUE
                        ) as subkey:
                            try:
                                exe_path, _ = winreg.QueryValueEx(subkey, "ExecutablePath")
                                if "ILIAS Sync" in exe_path or "ilias-sync" in exe_path:
                                    winreg.SetValueEx(
                                        subkey, "IsPromoted", 0, winreg.REG_DWORD, 1
                                    )
                                    found = True
                            except OSError:
                                pass
                    except OSError:
                        pass
        except Exception:
            pass
        return found

    def _start_tray(self) -> None:
        import pystray
        from PIL import Image

        try:
            user32 = winapi.user32()
            hdesk = user32.OpenDesktopW("Default", 0, False, 0x01FF)
            if hdesk:
                user32.SetThreadDesktop(hdesk)
                import pystray._base
                import pystray._win32

                orig_run = pystray._win32.Icon._run

                def desktop_run(s):
                    user32.SetThreadDesktop(hdesk)
                    return orig_run(s)

                pystray._win32.Icon._run = desktop_run

                orig_start_setup = pystray._base.Icon._start_setup

                def desktop_start_setup(s, setup):
                    def wrap_setup(icon):
                        user32.SetThreadDesktop(hdesk)
                        if setup:
                            setup(icon)
                        else:
                            icon.visible = True

                    return orig_start_setup(s, wrap_setup)

                pystray._base.Icon._start_setup = desktop_start_setup
        except Exception:
            pass

        raw_image = Image.open(resource_path("assets/ilias-sync.png")).convert("RGBA")
        image = raw_image.resize((64, 64), Image.Resampling.LANCZOS)

        def dispatch(callback: Any) -> Any:
            return lambda _icon=None, _item=None: self.root.after(0, callback)

        menu = pystray.Menu(
            pystray.MenuItem("ILIAS Sync öffnen", dispatch(self.show_window), default=True),
            pystray.MenuItem(
                "Jetzt synchronisieren",
                dispatch(lambda: self._start_job("Synchronisation", ["sync"])),
            ),
            pystray.MenuItem(
                "Bei ILIAS anmelden",
                dispatch(lambda: self._start_job("ILIAS-Anmeldung", ["login"])),
            ),
            pystray.MenuItem("Speicherort öffnen", dispatch(self._open_target)),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Beenden", dispatch(self.quit)),
        )
        self._tray_icon = pystray.Icon("ilias-sync", image, "ILIAS Sync", menu)
        self._tray_icon.run_detached()
        self.root.after(1000, self._promote_tray_icon_until_found)

    def _show_welcome(self) -> None:
        messagebox.showinfo(
            "Willkommen bei ILIAS Sync",
            "1. Wähle einen Speicherort.\n"
            "2. Melde dich bei ILIAS an.\n"
            "3. Lade im Bereich ‚Kurse‘ deine Kursliste und setze die gewünschten Haken.\n\n"
            "Automatischer Sync und Windows-Autostart sind zunächst ausgeschaltet.",
            parent=self.root,
        )
        self._choose_target()

    def show_window(self) -> None:
        self.root.deiconify()
        self.root.lift()
        self.root.attributes("-topmost", True)
        self.root.attributes("-topmost", False)
        self.root.focus_force()

    def hide_window(self) -> None:
        self.root.withdraw()

    def quit(self) -> None:
        proc = self._current_process
        if proc is not None:
            try:
                creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
                subprocess.run(
                    ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                    capture_output=True,
                    creationflags=creationflags,
                    check=False,
                )
            except Exception:
                try:
                    proc.terminate()
                except OSError:
                    pass
        if self._tray_icon is not None:
            self._tray_icon.stop()
        self.root.destroy()

    def run(self) -> None:
        self.root.mainloop()


def run_windows_app(
    config: AppConfig,
    paths: AppPaths,
    *,
    show_welcome: bool = False,
    start_hidden: bool = False,
) -> None:
    if sys.platform != "win32":
        raise RuntimeError("Die Windows-Oberfläche ist nur unter Windows verfügbar")

    kernel32 = winapi.kernel32()
    event_name = "Local\\ILIASSyncShowWindowEvent"
    mutex = kernel32.CreateMutexW(None, False, "Local\\ILIASSyncDesktopApp")
    already_running = winapi.last_error() == winapi.ERROR_ALREADY_EXISTS
    if not mutex:
        raise OSError("Windows-App-Sperre konnte nicht angelegt werden")
    if already_running:
        kernel32.CloseHandle(mutex)
        h_event = kernel32.OpenEventW(winapi.EVENT_MODIFY_STATE, False, event_name)
        if h_event:
            kernel32.SetEvent(h_event)
            kernel32.CloseHandle(h_event)
        raise WindowsAppAlreadyRunningError("ILIAS Sync läuft bereits")

    show_event = kernel32.CreateEventW(None, False, False, event_name)
    app = WindowsDesktopApp(
        config,
        paths,
        show_welcome=show_welcome,
        start_hidden=start_hidden,
    )

    def event_listener() -> None:
        while True:
            res = kernel32.WaitForSingleObject(show_event, winapi.INFINITE)
            if res == winapi.WAIT_OBJECT_0:
                app.root.after(0, app.show_window)
            else:
                break

    threading.Thread(target=event_listener, name="ilias-sync-show-listener", daemon=True).start()

    try:
        app.run()
    finally:
        kernel32.CloseHandle(show_event)
        kernel32.CloseHandle(mutex)
