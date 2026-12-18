# Smemo Aufnahme - startet bei Bedarf das Backend und nimmt sofort auf.
#
#   .\scripts\record.cmd             Doppelklick: Mikro + System getrennt aufnehmen
#   .\scripts\record.ps1 -Source mic nur Mikrofon
#   .\scripts\record.ps1 -Source system  nur Systemaudio
#   .\scripts\record.ps1 -Devices    verfügbare Geräte anzeigen und beenden
#   .\scripts\record.ps1 -Duration 600   nach 10 Minuten automatisch stoppen
#   .\scripts\record.ps1 -Speakers 3 erwartete Sprecherzahl (hilft der Sprechertrennung)
#
# Mit Fenster (Start/Pause/Stopp, Pegel, Geräteauswahl): .\scripts\gui.cmd bzw. .\scripts\gui.ps1
#
# Beenden der Aufnahme: Strg+C (Chunks werden hochgeladen, Verarbeitung startet).
param(
    [ValidateSet("mic", "system", "split", "mixed")]
    [string]$Source = "split",
    [string]$Title = "",
    [double]$Duration = 0,
    [int]$Speakers = 0,
    [switch]$NoLive,
    [switch]$Devices,
    [string]$Api = ""
)

$ErrorActionPreference = "Stop"
# Skripte liegen in scripts/ - gearbeitet wird im Projektordner.
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Root

function Say($text) { Write-Host "   $text" }
function Head($text) { Write-Host ""; Write-Host "== $text" -ForegroundColor Cyan }
function Fail($text) { Write-Host ""; Write-Host "FEHLER: $text" -ForegroundColor Red; exit 1 }

# --- Konfiguration lesen ------------------------------------------------------
$envPath = Join-Path $Root ".env"
$settings = @{}
if (Test-Path -LiteralPath $envPath) {
    foreach ($line in (Get-Content -LiteralPath $envPath)) {
        if ($line -match "^\s*([A-Za-z_]+)=(.*)$") { $settings[$matches[1]] = $matches[2].Trim() }
    }
}
$port = "8080"
if ($settings["SMEMO_PORT"]) { $port = $settings["SMEMO_PORT"] }
if (-not $Api) { $Api = "http://127.0.0.1:" + $port }
$Api = $Api.TrimEnd("/")

# --- 1) Backend bereit? -------------------------------------------------------
Head "Backend pruefen"
$healthy = $false
for ($i = 0; $i -lt 3; $i++) {
    try {
        $health = Invoke-RestMethod -Uri ($Api + "/api/health") -TimeoutSec 3
        if ($health.status -eq "ok") { $healthy = $true; break }
    } catch {
        Start-Sleep -Seconds 1
    }
}
if (-not $healthy) {
    Say "Backend antwortet nicht - starte es jetzt (kann beim ersten Mal dauern) ..."
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "start.ps1") -NoBrowser
    if ($LASTEXITCODE -ne 0) { Fail "Backend konnte nicht gestartet werden." }
}
Say "Backend bereit: $Api"

# --- 2) Aufnahme-Client -------------------------------------------------------
Head "Aufnahme-Client pruefen"
$clientPython = Join-Path $Root ".venv-client\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $clientPython)) {
    $python = Get-Command python -ErrorAction SilentlyContinue
    if ($null -eq $python) { Fail "Python nicht gefunden - bitte Python 3.10+ installieren." }
    Say "Lege .venv-client an und installiere den Client (einmalig) ..."
    & python -m venv (Join-Path $Root ".venv-client")
    & $clientPython -m pip install --disable-pip-version-check --quiet --upgrade pip
    $ClientSource = if ($env:SMEMO_CLIENT_SOURCE) { $env:SMEMO_CLIENT_SOURCE } elseif (Test-Path (Join-Path $Root "client\pyproject.toml")) { Join-Path $Root "client" } elseif (Test-Path (Join-Path (Split-Path -Parent $Root) "smemo-client\client\pyproject.toml")) { Join-Path (Split-Path -Parent $Root) "smemo-client\client" } else { Join-Path $Root "client" }
    & $clientPython -m pip install --disable-pip-version-check --quiet -e $ClientSource
    if ($LASTEXITCODE -ne 0) { Fail "Client-Installation fehlgeschlagen." }
}
Say "Client bereit"

if ($Devices) {
    & $clientPython -m smemo_client devices
    exit $LASTEXITCODE
}

# --- 3) Aufnehmen -------------------------------------------------------------
if (-not $Title) {
    $Title = "Aufnahme " + (Get-Date -Format "yyyy-MM-dd HH:mm")
}

Head "Aufnahme startet ($Source)"
Say "Titel: $Title"
if ($Speakers -gt 0) {
    Say "Sprecher-Vorgabe: $Speakers (inkl. dir)"
} else {
    Say "Sprecher-Vorgabe: automatisch"
}
Say "Beenden mit Strg+C - danach startet die Verarbeitung automatisch."

$clientArgs = @("-m", "smemo_client", "record", "--source", $Source, "--title", $Title, "--api", $Api)
if (-not $NoLive) { $clientArgs += "--live" }
if ($Duration -gt 0) { $clientArgs += @("--duration", "$Duration") }
if ($Speakers -gt 0) { $clientArgs += @("--speakers", "$Speakers") }

& $clientPython @clientArgs
$exitCode = $LASTEXITCODE

if ($exitCode -eq 0) {
    Write-Host ""
    Write-Host "   Aufnahme beendet. Ergebnisse: $Api" -ForegroundColor Green
    Write-Host "   (Session-Seite zeigt Transkript, Sprecher und Auswertung.)"
}
exit $exitCode
