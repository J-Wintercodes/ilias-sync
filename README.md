# ILIAS Sync

Ein lokales Tool für Windows und macOS für den sicheren Datei-Sync mit dem
ILIAS der Universität Mannheim. Die Anmeldung erfolgt ausschließlich im
offiziellen SSO-Flow. Das Tool schreibt Uni-ID und Passwort niemals in YAML,
SQLite, Logs oder Quellcode. Optional kann ausschließlich der Passwortspeicher
des isolierten Playwright-Firefox-Profils verwendet werden.

## ⬇️ Download für Windows (einfachster Weg)

Du brauchst **weder Python noch Firefox** – alles ist in der fertigen Windows-App enthalten:

1. **Installer herunterladen:**  
   👉 **[ILIAS-Sync-0.3.5-Windows-x64-Setup.exe direkt herunterladen](https://github.com/J-Wintercodes/ilias-sync/releases/latest/download/ILIAS-Sync-0.3.5-Windows-x64-Setup.exe)**  
   *(Alle Dateien inkl. portabler ZIP-Version und Prüfsummen findest du auf der [Releases-Seite](https://github.com/J-Wintercodes/ilias-sync/releases/latest).)*
2. **Installieren:** `ILIAS-Sync-0.3.5-Windows-x64-Setup.exe` starten (keine Admin-Rechte nötig).  
   *Hinweis:* Falls Windows SmartScreen eine Warnung anzeigt (da der Build nicht kostenpflichtig code-signiert ist), auf **„Weitere Informationen“ → „Trotzdem ausführen“** klicken.
3. **Starten & Ordner wählen:** **ILIAS Sync** über das Startmenü öffnen und einen vorhandenen Zielordner für die Kursdateien wählen (z. B. ein normaler Ordner oder ein lokal eingebundener Google-Drive-/OneDrive-Ordner).
4. **Anmelden:** Auf **„Bei ILIAS anmelden“** klicken und im sich öffnenden Firefox-Fenster über den normalen Uni-Mannheim-Login anmelden.
5. **Kurse synchronisieren:** Unter **„Kurse“** die Kursliste laden, gewünschte Kurse/Ordner anhaken und Sync starten. Optional danach **Automatischer Sync** und **Beim Anmelden bei Windows starten** aktivieren.

Weitere Details stehen in [docs/WINDOWS.md](docs/WINDOWS.md).

## Aktueller Stand

Implementiert sind:

- validierte YAML-Konfiguration und Kursauswahl
- Typer-CLI mit `login`, `status`, `list-courses`, `sync` und `inspect`
- persistente lokale Playwright-Profile für Firefox oder Chromium unter
  `~/.ilias-sync/browser-profile/`
- automatische Wiederverwendung einer vorhandenen Session
- sichtbarer Firefox-/Chromium-Fallback für einen manuellen Login
- native macOS-Menüleiste mit Status, Kursen, zentralen Einstellungen,
  Hintergrundjobs und optionalem Start bei der Anmeldung
- eigenständiger macOS-App-Build mit eingebettetem Python und Playwright-Firefox
- native Windows-Tray-App mit Hauptfenster, Autostart und eingebettetem Firefox
- benutzerspezifische Ersteinrichtung unter `~/.ilias-sync/`, ohne mitgelieferte
  Entwicklerpfade, Cookies, Zugangsdaten oder Kursauswahl
- rotierendes, redigiertes Log unter `~/.ilias-sync/logs/ilias-sync.log`
- sicherer Diagnosebericht mit sichtbarem Linktext, `href`, `aria-label`,
  `title` und möglichen Objekt-IDs
- rekursive Erkennung der real untersuchten Mannheim-ILIAS-Ordner- und
  Dateiobjektrouten, ohne geratene ILIAS-CSS-Klassen
- authentifizierte Downloads über die vorhandene Playwright-Session
- serverseitiger Originaldateiname, Prüfung ausgeschlossener Endungen und
  atomisches Ablegen in der erhaltenen Kursordnerstruktur
- SQLite-Dateikatalog mit ILIAS-Objekt-ID, Version, lokalem Hash und Zeitstempeln
- Delta-Sync: neue und geänderte Dateien laden, unveränderte überspringen und
  entfernte ILIAS-Dateien lokal nicht löschen
- Dateitypen wie `.mp4` direkt in den App-Einstellungen vom Download ausschließen

## Voraussetzungen und Installation unter macOS

- Python 3.12 oder neuer
- ein lokal eingebundener Google-Drive-Ordner

Die folgenden Schritte sind nur für die Entwicklung aus dem Quellcode nötig.
Nutzer der gebündelten App benötigen weder Python noch Playwright.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e .
# Je nach gewähltem Browser (beide sind möglich):
playwright install firefox
playwright install chromium
```

Für die Entwicklung einschließlich Tests:

```bash
pip install -e '.[dev]'
```

Dann die Konfiguration anlegen:

```bash
cp config.example.yaml config.yaml
```

In `config.yaml` müssen `google_drive_path` und alle Kurs-URLs angepasst werden.
Der Zielordner muss bereits existieren; das Tool bindet Google Drive nicht
selbst ein.

```yaml
google_drive_path: "/Users/DEIN_BENUTZERNAME/Documents/ILIAS Downloads"
headless: true
browser: "firefox"
remember_browser_login: false
auto_submit_saved_login: false
sync_interval_minutes: 0
notifications: true
excluded_extensions: []
courses:
  - name: "Formale Grundlagen der Informatik"
    url: "https://ILIAS-HOST/REALE-KURS-URL"
    target_folder: "Formale Grundlagen der Informatik"
```

`config.yaml` ist von Git ausgeschlossen, weil sie persönliche lokale Pfade
und Kurs-URLs enthält.

## Verwendung

### Manuelle Anmeldung

```bash
ilias-sync login
```

Der konfigurierte Playwright-Browser wird sichtbar geöffnet. Falls erforderlich, dort über die offizielle
Uni-Mannheim-SSO-Seite anmelden. Die erfolgreiche Rückkehr zur Kurs-Domain wird
automatisch erkannt. Das Tool selbst fragt das Passwort nicht ab und verarbeitet
es nicht.

Das Browserprofil ist ein lokales Geheimnis: Es enthält die Session-Cookies und
darf weder geteilt noch in Git eingecheckt werden. Wenn der Browser meldet, dass
das Profil bereits verwendet wird, zuerst ein noch geöffnetes ILIAS-Sync-
Browserfenster schließen.

Firefox und Chromium verwenden getrennte Profile. Auch bei `browser: "firefox"`
wird nicht das alltägliche Firefox-Profil gelesen oder verändert, sondern ein
isoliertes Playwright-Profil unter `~/.ilias-sync/browser-profile/firefox/`.

Mit `remember_browser_login: true` beziehungsweise dem gleichnamigen Schalter
in der Menüleiste darf Firefox die Zugangsdaten in diesem isolierten Profil
speichern und automatisch ausfüllen. Die Voreinstellung der Vorlage ist aus.

Mit `auto_submit_saved_login: true` kann das Tool zusätzlich einen eindeutigen
„Anmelden“-Knopf automatisch betätigen. Das geschieht ausschließlich über HTTPS
auf `uni-mannheim.de` oder einer Subdomain und bei einem Passwortformular nur,
wenn Firefox es bereits ausgefüllt hat. Der Passwortinhalt wird weder ausgelesen
noch an Python übergeben. Mehrdeutige Seiten und MFA bleiben zur manuellen
Bestätigung sichtbar.

Die App hält den Kurs-Tab auch dann fest, wenn der SSO-Flow weitere Tabs öffnet.
Nach erfolgreicher Anmeldung werden zusätzliche Tabs geschlossen. Zum Schutz
vor fehlerhaften Weiterleitungsschleifen bricht die Anmeldung bei ungewöhnlich
vielen Tabs oder wiederholten automatischen Anmeldeaktionen mit einer klaren
Fehlermeldung ab.
Wenn für einen Sync die Anmeldung sichtbar erfolgen musste, schließt die App
das Anmeldefenster anschließend und setzt den eigentlichen Sync wieder im
Hintergrund fort (`headless: true`).

### macOS-Menüleiste

```bash
ilias-sync menubar --background
```

Danach erscheint `ILIAS` oben in der macOS-Menüleiste. Dort stehen zur Verfügung:

- übersichtlicher Status mit letztem und nächstem Sync
- kompletter oder kursbezogener Sync und ILIAS-Anmeldung
- sichtbarer Anmeldestatus direkt am Login-Knopf, ohne zusätzliche Hintergrundabfragen
- angemeldete Kurse und Gruppen direkt vom ILIAS-Dashboard laden
- mehrere Kurse in einem eigenen Checkbox-Fenster gemeinsam auswählen
- pro Kurs nur ausgewählte ILIAS-Ordner rekursiv prüfen; nicht ausgewählte
  Hauptordner werden gar nicht geöffnet
- Kurse zusätzlich manuell hinzufügen, den lokalen Ordner ändern oder entfernen
- Anmeldung merken, Benachrichtigungen und Autostart umschalten
- Dateitypen wie `.mp4` unter „Einstellungen → Dateitypen ausschließen“ festlegen
- automatischer Sync: aus, alle 1/3/6/12 Stunden oder einmal täglich
- einen beliebigen Zielordner über den nativen macOS-Ordnerdialog auswählen
- Zielordner öffnen und bei Problemen das letzte Ergebnis anzeigen
- verständliche Fehlerhinweise mit direkter Anmeldung, Speicherortauswahl oder Wiederholung

Alle Einstellungen werden atomar in dieselbe `config.yaml` geschrieben. Externe
Änderungen an dieser Datei erkennt die laufende Menüleisten-App automatisch.
Der automatische Sync läuft, solange die Menüleisten-App aktiv ist. Die Option
„Beim Anmelden am Mac starten“ legt ausschließlich
`~/Library/LaunchAgents/de.uni-mannheim.ilias-sync.plist` an; beim Abschalten
wird genau diese Datei wieder entfernt.

Der Kurs-Crawler öffnet bewusst immer nur eine ILIAS-Seite gleichzeitig. Zur
Beschleunigung werden bereits geladene Kursseiten wiederverwendet und lokale
SQLite-Aktualisierungen gesammelt; parallele ILIAS-Anfragen gibt es nicht.
Im Leerlauf erfolgen aufwendigere Statusprüfungen nur einmal pro Minute.
Vollständig geladene große Dateien werden auf demselben Dateisystem ohne
zusätzliche Kopie atomisch in den Zielordner verschoben. Wenn Google Drive
einen direkten Dateiverschub nicht erlaubt, nutzt die App weiterhin eine sichere
Kopie als Ersatz.

Ausgeschlossene Dateiendungen gelten ab dem nächsten Sync und löschen keine
bereits gespeicherten Dateien. Wenn ILIAS die Endung im Kurs noch nicht zeigt,
prüft die App den vom Server gemeldeten Dateinamen beim Downloadbeginn und
bricht einen ausgeschlossenen Download sofort ab. Das Ergebnis wird lokal
gemerkt, damit spätere Syncs dieselbe Datei nicht erneut anfragen. Im
`--dry-run` ist ein noch unbekannter Server-Dateiname naturgemäß nicht prüfbar.

Die zentrale Logdatei rotiert bei 2 MB mit drei Sicherungen. Start-, Standardausgabe-
und Fehlerausgabe-Logs werden ab 1 MB mit zwei Sicherungen rotiert. Dadurch bleibt
der gesamte lokale Logspeicher dauerhaft begrenzt.

Unter `Kurse → Kursliste aus ILIAS laden/aktualisieren …` liest das Tool ausschließlich
sichtbare Mannheim-ILIAS-Objektlinks (`/goto.php/crs/<ID>` und
`/goto.php/grp/<ID>`) aus. `Kurse auswählen …` zeigt anschließend ein
eigenes Fenster, in dem mehrere Mitgliedschaften angehakt und gemeinsam
gespeichert werden können. Neu
ausgewählte Kurse erhalten zunächst einen lokalen Zielordner aus ihrem Namen;
dieser kann unter „Ausgewählte Kurse verwalten“ geändert werden.

Unter `Kurse → Ausgewählte Kurse verwalten → [Kurs] → Ordnerauswahl` kann
dauerhaft zwischen allen Ordnern und einzelnen Hauptordnern gewählt werden.
Dateien direkt auf der Kursstartseite bleiben aktiv. Die Ordnerliste stammt aus
dem letzten Kurslauf; nach dem ersten Sync ist sie automatisch verfügbar.

### Status und Kurse

```bash
ilias-sync status
ilias-sync list-courses
```

`status` öffnet keinen Browser. Es zeigt Dateizahl, letzten Download, letzte
Synchronisation und die letzten gespeicherten Fehler.

### Dateien synchronisieren

```bash
ilias-sync sync
ilias-sync sync --course "Formale Grundlagen der Informatik"
ilias-sync sync --course "Formale Grundlagen der Informatik" --folder "Vorlesung"
ilias-sync sync --dry-run
```

`sync` lädt neue oder geänderte Dateien der aktivierten Kurse. Ein eindeutig
erkanntes ILIAS-Dateiobjekt wird unabhängig von seiner Dateiendung gespeichert;
das Tool öffnet oder führt die Datei nicht aus. Der Originaldateiname
einschließlich Endung kommt erst beim Download vom ILIAS-Server. Downloads
werden zunächst vollständig in `~/.ilias-sync/tmp/`
gespeichert, gehasht und anschließend über eine temporäre Datei auf demselben
Zieldateisystem atomar eingesetzt. Erst danach wird der Erfolg in SQLite
gespeichert.

`--dry-run` durchsucht ILIAS und zeigt neue bzw. geänderte Dateiobjekte, verändert
aber weder Zieldateien noch SQLite. Bei abgelaufener Session wechselt das Tool
von headless zu einem sichtbaren Browser und wartet auf den manuellen Login. Ein
Kurs- oder Dateifehler beendet die übrige Synchronisation nicht.

`--folder` kann für einen einmaligen Lauf mehrfach angegeben werden und erwartet
den exakten Namen eines Hauptordners. Die Auswahl verändert `config.yaml` nicht;
für eine dauerhafte Auswahl dienen die Checkboxen in der Menüleiste.

Globale Optionen stehen vor dem Unterbefehl:

```bash
ilias-sync --verbose sync
ilias-sync --config /absoluter/pfad/config.yaml status
```

### ILIAS-Struktur untersuchen

```bash
ilias-sync inspect --course "Formale Grundlagen der Informatik"
```

Der Bericht landet standardmäßig unter `~/.ilias-sync/inspections/`. Angezeigt
und gespeichert werden ausschließlich die semantisch relevanten Daten
sichtbarer Links:

- sichtbarer Text
- bereinigte URL (`href`)
- `aria-label` und `title`, sofern vorhanden
- Kandidat für eine explizite ILIAS-Objekt-ID
- ein neu aufgebauter, bereinigter `<a>`-Ausschnitt

Nicht gespeichert werden rohes Seiten-HTML, Cookies, Local Storage,
Session Storage oder Request-Header. Typische Session-, Token-, CSRF- und
SSO-Parameter werden in URLs mit `[REDACTED]` ersetzt. Vor dem Teilen sollte der
JSON-Bericht trotzdem kurz auf persönliche Kurs- oder Nutzernamen geprüft
werden.

Das Browserprofil, `sync.db` und die Logdatei bitte **nicht** teilen.

## Eigenständige macOS-App verteilen

Der App-Build enthält Python, alle Python-Abhängigkeiten und einen passenden
Playwright-Firefox. Die Freunde müssen deshalb kein Python installieren. Beim
ersten Doppelklick legt die App ausschließlich im jeweiligen Benutzerkonto
`~/.ilias-sync/config.yaml` an. Automatischer Sync, gespeicherter Browser-Login
und Start bei der Anmeldung sind zunächst ausgeschaltet.

Die Ersteinrichtung erscheint automatisch in der Menüleiste:

1. lokalen Zielordner auswählen
2. „Bei ILIAS anmelden …“ öffnen und über die offizielle SSO-Seite anmelden
3. unter „Kurse → Kursliste aus ILIAS laden/aktualisieren …“ Mitgliedschaften laden
4. gewünschte Kurse und Ordner anhaken
5. optional „Einstellungen → Beim Anmelden am Mac starten“ aktivieren

Der optionale Autostart wird pro Benutzer angelegt und öffnet genau die in
`/Applications` installierte App. Wird die App direkt aus einem DMG gestartet,
verweigert sie das Aktivieren des Autostarts und fordert zuerst zum Verschieben
in den Programme-Ordner auf.

### Lokalen Release-Build erzeugen

```bash
source .venv/bin/activate
pip install -e '.[dev]'
python -m playwright install firefox
./scripts/build_macos_app.sh
```

Das Skript erzeugt unter `dist/release/` ein DMG, ein ZIP und eine
`SHA256SUMS.txt`. Es prüft außerdem, dass keine `config.yaml`, SQLite-Datenbank
oder Browser-Session im App-Bundle steckt.

Für lokale Tests ohne neues DMG oder ZIP genügt
`./scripts/build_macos_app.sh --app-only`.

Ein Build enthält den Browser für genau die Architektur des Build-Macs:

- Apple-Silicon-Mac: `macos-arm64`
- Intel-Mac: `macos-x86_64`

Für beide Mac-Typen werden daher zwei Releases gebaut. Der Quellcode ist
derselbe; nur das eingebettete Firefox-Binary unterscheidet sich.

Ohne Apple-Developer-Zertifikat wird lokal ad-hoc signiert. Das funktioniert
zum Testen, aber Gatekeeper zeigt auf fremden Macs eine Warnung. Für eine
warnungsfreie Weitergabe sind ein „Developer ID Application“-Zertifikat und
Apples Notarisierung nötig. Das Build-Skript unterstützt beides:

```bash
ILIAS_SYNC_CODESIGN_IDENTITY="Developer ID Application: NAME (TEAMID)" \
ILIAS_SYNC_NOTARY_PROFILE="ilias-sync-notary" \
./scripts/build_macos_app.sh
```

Das Notary-Profil wird einmalig mit `xcrun notarytool store-credentials`
im macOS-Schlüsselbund angelegt. Zertifikate oder Apple-Zugangsdaten gehören
niemals in das Repository.

## Windows-App

Eine Schritt-für-Schritt-Anleitung für Installation, erste Einrichtung,
portable ZIP, Windows-Build und Mitwirkung steht in
[docs/WINDOWS.md](docs/WINDOWS.md).

Unter Windows läuft ILIAS Sync im **Infobereich neben der Uhr**. Ein Klick auf
das Icon öffnet ein normales Fenster mit drei übersichtlichen Bereichen:

- **Übersicht:** Status, letzter und nächster Sync, Anmeldung, Speicherort und
  das letzte Ergebnis
- **Kurse:** Kursliste aus ILIAS laden, mehrere Kurse anhaken, einzelne Kurse
  synchronisieren sowie ILIAS-Ordner und lokale Zielordner auswählen
- **Einstellungen:** automatisches Intervall, Anmeldung merken,
  ausgeschlossene Dateiendungen, Benachrichtigungen und optionaler Start bei
  der Windows-Anmeldung

Ein Rechtsklick auf das Tray-Icon bietet die wichtigsten Schnellaktionen. Beim
Schließen des Fensters läuft die App neben der Uhr weiter; beendet wird sie über
das Tray-Menü.

Persönliche Daten liegen unter `%LOCALAPPDATA%\ILIAS Sync`. Der optionale
Autostart wird nur für das aktuelle Windows-Benutzerkonto eingerichtet und
benötigt keine Administratorrechte.

### Windows-Version bauen

Der Windows-Build muss auf einem Windows-x64-Rechner ausgeführt werden:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1
.\scripts\build_windows_app.ps1
```

Das Skript bündelt Python und Playwright-Firefox und erzeugt unter
`dist\release` mindestens eine portable ZIP-Datei. Wenn
[Inno Setup 6](https://jrsoftware.org/isinfo.php) installiert ist, entsteht
zusätzlich eine normale `Setup.exe`. Auf dem Zielrechner werden weder Python
noch Firefox vorausgesetzt.

Die Windows-App verwendet das 2D-Symbol mit Universitätsgebäude, Dokument und
Sync-Pfeilen aus `assets/ilias-sync.png`. Der Build prüft, dass keine
Konfiguration, Browserprofile, Cookies oder Sync-Datenbank mitgeliefert werden.

## Lokale Daten und Sicherheit

| Pfad | Inhalt |
|---|---|
| `~/.ilias-sync/browser-profile/firefox/` | isoliertes Firefox-Profil und Session-Cookies |
| `~/.ilias-sync/browser-profile/chromium/` | isoliertes Chromium-Profil und Session-Cookies |
| `~/.ilias-sync/inspections/` | bereinigte Diagnoseberichte |
| `~/.ilias-sync/logs/ilias-sync.log` | rotierendes, redigiertes Log |
| `~/.ilias-sync/tmp/` | temporäre, noch nicht bestätigte Downloads |
| `~/.ilias-sync/sync.db` | SQLite-Dateikatalog und Sync-Verlauf |

Unter Windows liegen dieselben Inhalte entsprechend unter
`%LOCALAPPDATA%\ILIAS Sync\`.

Das Tool verwendet keine Google-Drive-API. Downloads werden direkt in den lokal
eingebundenen Ordner geschrieben; Google Drive übernimmt danach selbst die
Cloud-Synchronisierung.

## Tests

```bash
pytest
```

Die Tests decken unter anderem Konfigurationsvalidierung, Pfadsicherheit,
URL-Redaktion, die beobachteten ILIAS-Routen, atomisches Ablegen und den
SQLite-Delta-Status ab.

## Noch geplante Erweiterungen

- zusätzliche ILIAS-Darstellungsvarianten anhand weiterer echter
  `inspect`-Berichte unterstützen
- Dateigröße und Änderungsdatum übernehmen, sobald sie in der jeweiligen
  ILIAS-Ansicht zuverlässig semantisch verfügbar sind
- Update-Mechanismus und weitergehende Fehlerbehandlung

PDF-Verarbeitung, Anki und Obsidian bleiben spätere Erweiterungen.
