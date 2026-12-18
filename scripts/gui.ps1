# Smemo Aufnahme-GUI - startet bei Bedarf das Backend und oeffnet das Fenster.
#
#   .\scripts\gui.cmd             Doppelklick: Backend (falls noetig) + Aufnahme-Fenster
#   .\scripts\gui.ps1             dito aus PowerShell
#   .\scripts\gui.ps1 -NoBackend  Fenster ohne vorherigen Backend-Check oeffnen
#
# Im Fenster: Quellen hinzufuegen (Mikrofon, Ausgang, Programm), Pegel pruefen,
# Aufnahme starten, pausieren und stoppen.
param(
    [switch]$NoBackend,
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
if (-not $NoBackend) {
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
}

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

# --- 2b) Optionale Erweiterungen ---------------------------------------------
& $clientPython -c "import sv_ttk" 2>$null
if ($LASTEXITCODE -ne 0) {
    Say "Installiere modernes Fenster-Design (sv-ttk, einmalig, klein) ..."
    & $clientPython -m pip install --disable-pip-version-check --quiet sv-ttk
    if ($LASTEXITCODE -ne 0) { Say "Hinweis: sv-ttk fehlt - es wird das Fallback-Design genutzt." }
}

if ([Environment]::OSVersion.Version.Build -ge 19041) {
    & $clientPython -c "import proctap" 2>$null
    if ($LASTEXITCODE -ne 0) {
        Say "Installiere Programm-Audio (proc-tap, einmalig, inkl. scipy ~40 MB) ..."
        & $clientPython -m pip install --disable-pip-version-check --quiet proc-tap
        if ($LASTEXITCODE -ne 0) { Say "Hinweis: proc-tap fehlt - Programm-Audio bleibt deaktiviert." }
    }
    Say "Programm-Audio bereit"
} else {
    Say "Windows zu alt fuer Programm-Audio (benoetigt Windows 10 2004+)"
}

# --- 3) Fenster starten -------------------------------------------------------
$env:SMEMO_ROOT = $Root
$env:SMEMO_API = $Api
Head "Aufnahme-Fenster oeffnen"
Say "Das Fenster bietet Start, Pause, Stopp und Pegel. Schliessen beendet die App."
& $clientPython -m smemo_client gui
exit $LASTEXITCODE
