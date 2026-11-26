# ILIAS Sync unter Windows installieren

Diese Anleitung ist für Windows x64. Die Windows-Oberfläche ist implementiert;
der Installer muss auf einem Windows-Rechner gebaut werden. Ein macOS-DMG
funktioniert unter Windows nicht.

## Für Nutzer: fertige Windows-App

Wenn du eine `ILIAS-Sync-<Version>-Windows-x64-Setup.exe` vom Projektinhaber
erhalten hast:

1. Prüfe, dass die Datei aus einer vertrauenswürdigen Quelle stammt. Vergleiche
   nach Möglichkeit den SHA-256-Wert mit `SHA256SUMS-Windows.txt` aus demselben
   Release. In PowerShell geht das mit `Get-FileHash .\Dateiname.exe -Algorithm SHA256`.
2. Starte die `Setup.exe`. Sie installiert ILIAS Sync nur für dein Benutzerkonto;
   Administratorrechte sind nicht erforderlich. Eine Desktop-Verknüpfung ist
   optional.
3. Starte **ILIAS Sync** über das Startmenü. Das Fenster lässt sich später über
   das Symbol im Infobereich neben der Uhr wieder öffnen.
4. Wähle im ersten Einrichtungsfenster einen **bereits vorhandenen** lokalen
   Zielordner. Ein eingebundener Google-Drive-Ordner ist möglich, aber nicht
   erforderlich. Die App verwendet keine Google-Drive-API.
5. Klicke auf **Bei ILIAS anmelden** und melde dich im geöffneten Firefox-Fenster
   über die offizielle Uni-Mannheim-Seite an. Ein separat installiertes Firefox
   ist nicht nötig; die App bringt ihren eigenen Browser mit.
6. Lade unter **Kurse** die Kursliste aus ILIAS, hake die gewünschten Kurse und
   Ordner an und starte den ersten Sync manuell.
7. Aktiviere **Automatischer Sync** und **Beim Anmelden bei Windows starten**
   nur, wenn du beides möchtest. Beide Optionen sind anfangs ausgeschaltet.

Falls nur `ILIAS-Sync-<Version>-Windows-x64.zip` vorliegt: ZIP vollständig in
einen dauerhaften lokalen Ordner entpacken und darin `ILIAS Sync.exe` starten.
Die EXE darf nicht einzeln aus dem Ordner herauskopiert oder direkt im ZIP
gestartet werden, da sie die Dateien im Unterordner `_internal` benötigt. Die
portable ZIP-Version legt keine Startmenü-Verknüpfung an.

Die Anwendung und der eingebettete Browser enthalten **keine** Daten des
Entwicklers. Deine eigene Konfiguration, Cookies, Browser-Sitzung, Datenbank und
Logs bleiben lokal unter `%LOCALAPPDATA%\ILIAS Sync\`. Die App speichert das
Uni-Passwort nicht in YAML oder SQLite. Wenn du „Anmeldung merken“ aktivierst,
kann ausschließlich der Passwortspeicher des isolierten Browsers es speichern.

Nicht signierte Test-Builds können eine Windows-Sicherheitswarnung auslösen.
Prüfe Herkunft und Prüfsumme, bevor du einen solchen Build ausführst. Für eine
warnungsarme allgemeine Verteilung ist eine Windows-Code-Signatur nötig.

## Für Mitwirkende: aus dem privaten Repository bauen

Du brauchst einen GitHub-Zugang mit Zugriff auf das private Repository, Git,
Windows x64 und Python 3.12. Für einen normalen `Setup.exe`-Installer zusätzlich
[Inno Setup 6](https://jrsoftware.org/isinfo.php) installieren. Ohne Inno Setup
erzeugt das Skript trotzdem eine portable ZIP-Datei.

In PowerShell:

```powershell
git clone https://github.com/alex3r45u/ileas-sync.git
cd ileas-sync
.\scripts\build_windows_app.ps1
```

Das Skript erstellt die virtuelle Python-Umgebung selbst, installiert die
Abhängigkeiten und Playwright-Firefox und erzeugt die Ausgaben unter
`dist\release\`. Eine gebaute `Setup.exe` oder ZIP kann an Nutzer weitergegeben
werden; diese benötigen dann weder Python noch Firefox. Die Windows-Builds
werden **nicht** auf dem Mac erzeugt und sind noch nicht auf einem echten
Windows-Rechner verifiziert.

Für einen Start direkt aus dem Quellcode statt als gebaute App:

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .
.\.venv\Scripts\python.exe -m playwright install firefox
Copy-Item config.example.yaml config.yaml
notepad config.yaml
.\.venv\Scripts\python.exe -m ilias_sync --config .\config.yaml windows-ui
```

In `config.yaml` einen vorhandenen Zielordner eintragen. Diese Datei ist lokal
und durch `.gitignore` vom Repository ausgeschlossen. Bei der fertigen EXE legt
die App stattdessen beim ersten Start eine eigene Konfiguration automatisch an.

Änderungen bitte auf einem eigenen Branch hochladen und anschließend einen
Pull Request öffnen:

```powershell
git switch -c windows-verbesserungen
git add .
git commit -m "Windows-Version verbessern"
git push -u origin windows-verbesserungen
```

Der erste `git push` kann eine einmalige GitHub-Anmeldung verlangen. Danach
verwendet Git die gespeicherte Anmeldung; für jeden Push muss kein Browser
geöffnet werden. Zugangsdaten, `config.yaml`, Browserprofile, Logs und
heruntergeladene Kursdateien niemals committen.
