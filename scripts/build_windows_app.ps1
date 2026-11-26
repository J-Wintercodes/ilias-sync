$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$ProjectDir = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $ProjectDir

$Python = Join-Path $ProjectDir ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    py -3.12 -m venv .venv
}

& $Python -m pip install -e ".[dev]"
& $Python -m playwright install firefox
$Version = (& $Python -c "from importlib.metadata import version; print(version('ilias-sync'))").Trim()

& $Python -c @"
from PIL import Image
image = Image.open(r'assets/ilias-sync.png').convert('RGBA')
image.save(r'assets/ilias-sync.ico', sizes=[(16,16),(24,24),(32,32),(48,48),(64,64),(128,128),(256,256)])
"@

if (Test-Path "dist\ILIAS Sync") {
    Remove-Item -Recurse -Force "dist\ILIAS Sync" -ErrorAction SilentlyContinue
}
# Dateiversion der .exe aus pyproject.toml übernehmen (sonst veraltet version_info.txt)
& $Python scripts\sync_version_info.py
if ($LASTEXITCODE -ne 0) { throw "Versionsabgleich fehlgeschlagen." }
& $Python -m PyInstaller --noconfirm "ILIAS Sync Windows.spec"

$BrowserCache = if ($env:PLAYWRIGHT_BROWSERS_PATH) {
    $env:PLAYWRIGHT_BROWSERS_PATH
} else {
    Join-Path $env:LOCALAPPDATA "ms-playwright"
}
$FirefoxPackage = Get-ChildItem $BrowserCache -Directory -Filter "firefox-*" |
    Sort-Object LastWriteTime |
    Select-Object -Last 1
if (-not $FirefoxPackage) {
    throw "Playwright Firefox wurde nicht gefunden."
}
$FirefoxSource = Join-Path $FirefoxPackage.FullName "firefox"
if (-not (Test-Path (Join-Path $FirefoxSource "firefox.exe"))) {
    throw "firefox.exe wurde im Playwright-Paket nicht gefunden."
}
$FirefoxDestination = Join-Path $ProjectDir "dist\ILIAS Sync\_internal\playwright-browsers\firefox"
New-Item -ItemType Directory -Force -Path $FirefoxDestination | Out-Null
Copy-Item (Join-Path $FirefoxSource "*") $FirefoxDestination -Recurse -Force

$Forbidden = @("config.yaml", "sync.db", "playwright-storage-state.json")
foreach ($Name in $Forbidden) {
    if (Get-ChildItem "dist\ILIAS Sync" -Recurse -File -Filter $Name) {
        throw "Persönliche oder sensible Datei im App-Paket: $Name"
    }
}

$ReleaseDir = Join-Path $ProjectDir "dist\release"
New-Item -ItemType Directory -Force -Path $ReleaseDir | Out-Null
$ZipPath = Join-Path $ReleaseDir "ILIAS-Sync-$Version-Windows-x64.zip"
if (Test-Path $ZipPath) { Remove-Item $ZipPath -Force }
try {
    Compress-Archive -Path "dist\ILIAS Sync" -DestinationPath $ZipPath -CompressionLevel Optimal -ErrorAction Stop
} catch {
    Write-Warning "Compress-Archive Fehler: $_. Versuche .NET ZipFile..."
    Add-Type -AssemblyName "System.IO.Compression.FileSystem"
    [System.IO.Compression.ZipFile]::CreateFromDirectory((Join-Path $ProjectDir "dist\ILIAS Sync"), $ZipPath)
}

$IsccCandidates = @(
    @(
        $env:ILIAS_SYNC_ISCC,
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe",
        "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe",
        "$env:ProgramFiles\Inno Setup 6\ISCC.exe"
    ) | Where-Object { $_ -and (Test-Path $_) }
)
if ($IsccCandidates.Count -gt 0) {
    & $IsccCandidates[0] "/DMyAppVersion=$Version" "windows\ILIAS Sync.iss"
} else {
    Write-Warning "Inno Setup 6 ist nicht installiert; ZIP wurde erstellt, Setup.exe nicht."
}

Get-ChildItem $ReleaseDir -File |
    Where-Object { $_.Name -match "Windows-x64(?:-Setup)?\.(zip|exe)$" } |
    Get-FileHash -Algorithm SHA256 |
    ForEach-Object { "$($_.Hash.ToLower())  $($_.Path)" } |
    Set-Content (Join-Path $ReleaseDir "SHA256SUMS-Windows.txt") -Encoding ascii

Write-Host "Windows-App: dist\ILIAS Sync\ILIAS Sync.exe"
Write-Host "ZIP: $ZipPath"

# Installierte App direkt aktualisieren, damit Fixes nicht nur im Quellcode
# landen (Deployment-Drift). Mit -SkipDeploy bzw. ILIAS_SYNC_SKIP_DEPLOY=1 aus.
$InstalledDir = Join-Path $env:LOCALAPPDATA "Programs\ILIAS Sync"
$SkipDeploy = ($args -contains "-SkipDeploy") -or ($env:ILIAS_SYNC_SKIP_DEPLOY -eq "1")
if (-not $SkipDeploy -and (Test-Path (Join-Path $InstalledDir "ILIAS Sync.exe"))) {
    Write-Host "Aktualisiere installierte App: $InstalledDir"
    Stop-Process -Name "ILIAS Sync" -Force -ErrorAction SilentlyContinue
    # Gebündelte Firefox-Prozesse der installierten App sperren sonst _internal.
    Get-Process -Name "firefox" -ErrorAction SilentlyContinue |
        Where-Object { $_.Path -and $_.Path.StartsWith($InstalledDir, [StringComparison]::OrdinalIgnoreCase) } |
        Stop-Process -Force -ErrorAction SilentlyContinue
    Start-Sleep -Seconds 2
    $BuiltDir = Join-Path $ProjectDir "dist\ILIAS Sync"
    $Backup = Join-Path $InstalledDir "_internal.previous"
    if (Test-Path $Backup) { Remove-Item -Recurse -Force $Backup }
    $InstalledInternal = Join-Path $InstalledDir "_internal"
    $InstalledExe = Join-Path $InstalledDir "ILIAS Sync.exe"
    if (Test-Path $InstalledInternal) { Rename-Item $InstalledInternal "_internal.previous" }
    Copy-Item $InstalledExe (Join-Path $InstalledDir "ILIAS Sync.exe.previous") -Force
    try {
        Copy-Item (Join-Path $BuiltDir "*") $InstalledDir -Recurse -Force -ErrorAction Stop
        Remove-Item -Recurse -Force $Backup -ErrorAction SilentlyContinue
        Remove-Item -Force (Join-Path $InstalledDir "ILIAS Sync.exe.previous") -ErrorAction SilentlyContinue
    } catch {
        Write-Warning "Kopieren fehlgeschlagen ($_); stelle vorherige Version wieder her."
        if (Test-Path $InstalledInternal) { Remove-Item -Recurse -Force $InstalledInternal }
        if (Test-Path $Backup) { Rename-Item $Backup "_internal" }
        Copy-Item (Join-Path $InstalledDir "ILIAS Sync.exe.previous") $InstalledExe -Force
        throw
    }
    $ConfigPath = Join-Path $env:LOCALAPPDATA "ILIAS Sync\config.yaml"
    Start-Process $InstalledExe -ArgumentList "--config", "`"$ConfigPath`"", "windows-ui", "--background"
    $Stamp = (Get-Item $InstalledExe).LastWriteTime
    Write-Host "Installierte App aktualisiert und neu gestartet (Stand: $Stamp)."
}
