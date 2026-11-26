"""User-facing explanations and recovery actions for background job failures."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal


RecoveryAction = Literal[
    "login",
    "choose_target",
    "refresh_courses",
    "retry",
    "details",
]


@dataclass(frozen=True, slots=True)
class ErrorGuidance:
    title: str
    message: str
    action: RecoveryAction
    action_label: str


def classify_job_error(output: str, *, job_label: str = "") -> ErrorGuidance:
    """Translate sanitized CLI output into a concise recovery suggestion."""

    text = f"{job_label}\n{output}".casefold()

    if any(
        marker in text
        for marker in (
            "ungewöhnlich viele browser-tabs",
            "ungewoehnlich viele browser-tabs",
            "wiederholt zur kursseite umgeleitet",
        )
    ):
        return ErrorGuidance(
            title="Anmeldeschleife gestoppt",
            message=(
                "Die ILIAS-Anmeldung hat wiederholt Tabs oder Weiterleitungen "
                "geöffnet. Schalte unter Einstellungen die automatische Anmeldung "
                "vorübergehend aus und melde dich dann manuell an."
            ),
            action="login",
            action_label="Anmeldung öffnen",
        )

    if any(
        marker in text
        for marker in (
            "zielordner fehlt",
            "speicherort nicht verfügbar",
            "speicherort nicht verfuegbar",
            "google drive nicht verfügbar",
            "google drive nicht verfuegbar",
        )
    ):
        return ErrorGuidance(
            title="Speicherort nicht verfügbar",
            message=(
                "Der ausgewählte Zielordner ist gerade nicht erreichbar. Prüfe, ob "
                "Google Drive läuft, oder wähle einen anderen Speicherort."
            ),
            action="choose_target",
            action_label="Speicherort auswählen",
        )

    if any(
        marker in text
        for marker in (
            "session ist für diesen kurs nicht gültig",
            "session ist während der kursprüfung abgelaufen",
            "session abgelaufen",
            "bitte erneut anmelden",
            "anmeldung erforderlich",
            "login fehlgeschlagen",
        )
    ):
        return ErrorGuidance(
            title="Anmeldung erforderlich",
            message=(
                "Deine ILIAS-Sitzung ist abgelaufen oder nicht mehr gültig. Öffne "
                "die Anmeldung und melde dich über die offizielle Uni-Seite an."
            ),
            action="login",
            action_label="Bei ILIAS anmelden",
        )

    if any(
        marker in text
        for marker in (
            "browserprofil wird bereits verwendet",
            "user data directory is already in use",
            "processsingleton",
        )
    ):
        return ErrorGuidance(
            title="ILIAS-Browser ist bereits geöffnet",
            message=(
                "Schließe ein noch geöffnetes ILIAS-Sync-Browserfenster und versuche "
                "es anschließend erneut."
            ),
            action="retry",
            action_label="Erneut versuchen",
        )

    if any(
        marker in text
        for marker in (
            "seite nicht erreichbar",
            "zeitueberschreitung",
            "zeitüberschreitung",
            "net::err_",
            "connection refused",
            "name not resolved",
            "internetverbindung",
        )
    ):
        return ErrorGuidance(
            title="ILIAS ist nicht erreichbar",
            message=(
                "Prüfe deine Internetverbindung und versuche es später erneut. "
                "Möglicherweise ist ILIAS vorübergehend nicht verfügbar."
            ),
            action="retry",
            action_label="Erneut versuchen",
        )

    if any(
        marker in text
        for marker in (
            "kurs konnte nicht geprüft werden",
            "kurs konnte nicht geprueft werden",
            "http-status 401",
            "http-status 403",
            "http-status 404",
            "unbekannter kurs",
        )
    ):
        return ErrorGuidance(
            title="Kurs nicht erreichbar",
            message=(
                "Der Kurslink ist möglicherweise nicht mehr gültig oder du hast keinen "
                "Zugriff mehr. Lade deine Kursliste erneut aus ILIAS."
            ),
            action="refresh_courses",
            action_label="Kursliste aktualisieren",
        )

    if any(
        marker in text
        for marker in (
            "keine kurs- oder gruppenlinks",
            "keine ilias-liste",
        )
    ):
        return ErrorGuidance(
            title="Kurse konnten nicht geladen werden",
            message=(
                "Auf der geöffneten ILIAS-Seite wurde keine Kursliste erkannt. "
                "Versuche es erneut oder öffne die Details für die Diagnose."
            ),
            action="retry",
            action_label="Erneut versuchen",
        )

    if "download" in text and any(
        marker in text for marker in ("fehlgeschlagen", "konnte nicht", "unvollständig")
    ):
        return ErrorGuidance(
            title="Datei konnte nicht geladen werden",
            message=(
                "ILIAS oder die Internetverbindung hat den Download unterbrochen. "
                "Unvollständige Dateien wurden nicht übernommen."
            ),
            action="retry",
            action_label="Erneut versuchen",
        )

    if any(
        marker in text
        for marker in (
            "konfigurationsfehler",
            "konfigurationsdatei nicht gefunden",
            "config.",
        )
    ):
        return ErrorGuidance(
            title="Einstellungen sind ungültig",
            message=(
                "Mindestens eine Einstellung konnte nicht gelesen werden. In den "
                "Fehlerdetails steht, welcher Eintrag korrigiert werden muss."
            ),
            action="details",
            action_label="Details anzeigen",
        )

    return ErrorGuidance(
        title="Vorgang fehlgeschlagen",
        message=(
            "ILIAS Sync konnte den Vorgang nicht abschließen. Du kannst ihn erneut "
            "versuchen oder die technischen Details anzeigen."
        ),
        action="retry",
        action_label="Erneut versuchen",
    )
