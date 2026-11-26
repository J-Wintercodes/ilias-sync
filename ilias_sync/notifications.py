"""Dependency-free formatting for concise macOS sync notifications."""

from __future__ import annotations

from ilias_sync.database import SyncRunSummary


def format_duration(seconds: float) -> str:
    total_seconds = max(0, round(seconds))
    minutes, remaining_seconds = divmod(total_seconds, 60)
    hours, minutes = divmod(minutes, 60)
    parts: list[str] = []
    if hours:
        parts.append(f"{hours} Std.")
    if minutes:
        parts.append(f"{minutes} Min.")
    if remaining_seconds or not parts:
        parts.append(f"{remaining_seconds} Sek.")
    return " ".join(parts)


def format_sync_notification(
    summary: SyncRunSummary,
    *,
    max_items: int = 5,
) -> tuple[str, str]:
    parts: list[str] = []
    if summary.new_files:
        parts.append(f"{summary.new_files} neu")
    if summary.updated_files:
        parts.append(f"{summary.updated_files} aktualisiert")
    if summary.errors:
        parts.append(f"{summary.errors} Fehler")
    title = "ILIAS Sync – " + (", ".join(parts) if parts else "keine Änderungen")

    if not summary.files:
        message = (
            "Keine neuen oder geänderten Dateien.\n"
            f"Dauer: {format_duration(summary.duration_seconds)}"
        )
        if summary.errors:
            message = (
                "Keine Datei erfolgreich geladen; Details über die Menüleiste.\n"
                f"Dauer: {format_duration(summary.duration_seconds)}"
            )
        return title, message

    lines: list[str] = []
    for item in summary.files[:max_items]:
        marker = "Neu" if item.change_type == "new" else "Aktualisiert"
        lines.append(f"{marker}: {item.display_path}")
    remaining = len(summary.files) - len(lines)
    if remaining:
        lines.append(f"… und {remaining} weitere Datei{'en' if remaining != 1 else ''}")
    if summary.errors:
        lines.append("Einige Vorgänge sind fehlgeschlagen; Details in der Menüleiste.")
    lines.append(f"Dauer: {format_duration(summary.duration_seconds)}")
    return title, "\n".join(lines)
