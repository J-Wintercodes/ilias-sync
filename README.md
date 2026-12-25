# ILIAS Sync

[![Tests](https://github.com/J-Wintercodes/ilias-sync/actions/workflows/tests.yml/badge.svg)](https://github.com/J-Wintercodes/ilias-sync/actions/workflows/tests.yml)
[![Release](https://img.shields.io/github/v/release/J-Wintercodes/ilias-sync)](https://github.com/J-Wintercodes/ilias-sync/releases/latest)
[![Lizenz: MIT](https://img.shields.io/badge/Lizenz-MIT-blue.svg)](LICENSE)

Desktop-App für Windows und macOS, die Kursmaterialien aus dem ILIAS der
Universität Mannheim automatisch in einen lokalen Ordner lädt. Neue und
geänderte Dateien kommen dazu, Unverändertes wird übersprungen, lokal wird
nichts gelöscht.

*Desktop app that keeps course files from the University of Mannheim's ILIAS in sync with a local folder.*

> **Herkunft:** ILIAS Sync wurde von **Alexander Palme** entwickelt (bis
> Version 0.3.4, MIT-Lizenz). Dieses Repository ist eine Weiterentwicklung
> davon. Was hier dazugekommen ist, steht unter
> [Erweiterungen in diesem Repository](#erweiterungen-in-diesem-repository).

## Download

**[Installer für Windows x64 herunterladen](https://github.com/J-Wintercodes/ilias-sync/releases/latest)**.
Python und Browser sind enthalten, Administratorrechte sind nicht nötig.

1. Setup starten. Der Build ist nicht signiert, deshalb warnt Windows SmartScreen:
   „Weitere Informationen“ → „Trotzdem ausführen“.
2. Zielordner wählen, zum Beispiel einen OneDrive- oder Google-Drive-Ordner.
3. „Bei ILIAS anmelden“ und im geöffneten Fenster über die Uni-Seite einloggen.
4. Unter „Kurse“ die gewünschten Kurse anhaken und den Sync starten.

Schritt für Schritt: [docs/WINDOWS.md](docs/WINDOWS.md). Für macOS lässt sich die App
[selbst bauen](docs/HANDBUCH.md#eigenständige-macos-app-verteilen).

## Funktionen

- **Delta-Sync:** Ein SQLite-Katalog mit Objekt-ID, Version und Hash erkennt neue und geänderte Dateien.
- **Auswahl pro Kurs:** ganze Kurse oder einzelne Ordner, Dateitypen wie `.mp4` ausschließbar.
- **Hintergrundbetrieb:** Tray-App (Windows) oder Menüleiste (macOS) mit Intervall und Autostart.
- **Kommandozeile:** `login`, `status`, `list-courses`, `sync` und `inspect`.

## Datenschutz

- Die Anmeldung läuft nur über die offizielle SSO-Seite. Die App fragt das Passwort nicht ab und liest es nicht aus.
- Der Browser nutzt ein eigenes, isoliertes Profil, nicht das des Alltagsbrowsers.
- Session-, Token- und SSO-Parameter werden in Logs und Diagnoseberichten geschwärzt.
- Alles bleibt lokal. Die Build-Skripte prüfen, dass keine Konfiguration oder Sitzung im Installer landet.

## Erweiterungen in diesem Repository

Gegenüber Version 0.3.4:

- **Übungsblätter:** Der Crawler findet auch Dateien in ILIAS-Übungsobjekten, nicht nur in Ordnern.
- **Robustheit:** Netzausfälle, abgelaufene Sitzungen und Browser-Abstürze werden abgefangen. Wiederholt wird nur, was fehlgeschlagen ist.
- **Inline-Dateien:** Dateien, die der Browser anzeigen statt herunterladen würde, werden direkt geladen.
- **Windows:** verständlichere Fehlerhinweise; laufende Syncs lassen sich abbrechen, nach dem Standby wartet die App auf das Netz.
- **Tests:** zusätzliche Testfälle, vor allem für Wiederholungen und Fehlerfälle.

## Aufbau

| Modul | Aufgabe |
|---|---|
| `crawler.py` | findet Ordner, Dateien und Übungen in einem Kurs |
| `downloader.py` | lädt, prüft und speichert Dateien atomar |
| `database.py` | SQLite-Katalog und Sync-Verlauf |
| `browser.py`, `auth.py` | Playwright-Browser, Sitzung und SSO-Anmeldung |
| `cli.py` | Kommandozeile und Ablauf eines Syncs |
| `windows_app.py`, `menubar.py` | Oberflächen für Windows und macOS |

## Entwicklung

Benötigt Python 3.12 oder neuer.

```bash
git clone https://github.com/J-Wintercodes/ilias-sync.git
cd ilias-sync
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
playwright install firefox
pytest
```

Die Tests brauchen weder Netz noch ILIAS-Zugang. Konfiguration, alle Befehle und
die Builds beschreibt das [Handbuch](docs/HANDBUCH.md).

## Lizenz

[MIT](LICENSE), Copyright (c) 2026 Alexander Palme. Kein offizielles Angebot
der Universität Mannheim oder des ILIAS-Vereins.
