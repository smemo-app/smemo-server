# Smemo Startskript - startet alles ohne Rueckfragen.
#   .\scripts\start.cmd            Doppelklick (Windows)
#   .\scripts\start.ps1            baut (cached) + startet + oeffnet Browser
#   .\scripts\start.ps1 -NoBuild   ohne Neubau starten
#   .\scripts\start.ps1 -SkipModelPull  Ollama-Modell nicht automatisch laden
#   .\scripts\start.ps1 -NoBrowser Browser nicht oeffnen
#   .\scripts\start.ps1 -Gui       nach dem Start das Aufnahme-Fenster oeffnen
#   .\scripts\start.ps1 -Record    nach dem Start direkt aufnehmen (Konsole)
param(
    [switch]$NoBuild,
    [switch]$SkipModelPull,
    [switch]$SkipModelDownload,
    [switch]$NoBrowser,
    [switch]$Record,
    [switch]$Gui,
    [ValidateSet("mic", "system", "split", "mixed")]
    [string]$Source = "split"
)

$ErrorActionPreference = "Stop"
# Skripte liegen in scripts/ - gearbeitet wird im Projektordner.
$Root = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $Root

function Say($text) { Write-Host "   $text" }
function Head($text) { Write-Host ""; Write-Host "== $text" -ForegroundColor Cyan }
function Fail($text) { Write-Host ""; Write-Host "FEHLER: $text" -ForegroundColor Red; exit 1 }

function Test-Docker {
    docker info > $null 2>&1
    if ($LASTEXITCODE -eq 0) { return $true }
    return $false
}

# --- 1) Docker ---------------------------------------------------------------
Head "Docker pruefen"
$dockerCmd = Get-Command docker -ErrorAction SilentlyContinue
if ($null -eq $dockerCmd) { Fail "Docker CLI nicht gefunden - bitte Docker Desktop installieren." }

if (-not (Test-Docker)) {
    $desktop = "C:\Program Files\Docker\Docker\Docker Desktop.exe"
    if (Test-Path -LiteralPath $desktop) {
        Say "Docker laeuft nicht - starte Docker Desktop ..."
        Start-Process -FilePath $desktop
        for ($i = 0; $i -lt 60; $i++) {
            Start-Sleep -Seconds 4
            if (Test-Docker) { break }
        }
    }
    if (-not (Test-Docker)) { Fail "Docker ist nicht bereit (Docker Desktop starten)." }
}
Say "Docker bereit"

# --- 2) Konfiguration --------------------------------------------------------
Head "Konfiguration pruefen"
$envPath = Join-Path $Root ".env"
$examplePath = Join-Path $Root ".env.example"

if (-not (Test-Path -LiteralPath $envPath)) {
    if (-not (Test-Path -LiteralPath $examplePath)) { Fail ".env.example fehlt." }
    Copy-Item -LiteralPath $examplePath -Destination $envPath
    Say ".env aus .env.example erstellt"
}

$settings = @{}
foreach ($line in (Get-Content -LiteralPath $envPath)) {
    if ($line -match "^\s*([A-Za-z_]+)=(.*)$") {
        $settings[$matches[1]] = $matches[2].Trim()
    }
}
$port = "8080"
if ($settings.ContainsKey("SMEMO_PORT") -and $settings["SMEMO_PORT"].Length -gt 0) { $port = $settings["SMEMO_PORT"] }

# Einstellungen stehen in config.json (Launcher -> Einstellungen)
$config = $null
$configPath = Join-Path $Root "config.json"
if (Test-Path -LiteralPath $configPath) {
    try { $config = Get-Content -LiteralPath $configPath -Raw -Encoding UTF8 | ConvertFrom-Json } catch { $config = $null }
}
$model = "llama3.1:8b"
if ($null -ne $config -and $config.ollama_model) { $model = [string]$config.ollama_model }
$baseUrl = "http://127.0.0.1:" + $port

# --- 3) Container ------------------------------------------------------------
Head "Container starten"
if ($NoBuild) {
    docker compose up -d
} else {
    docker compose up -d --build
}
if ($LASTEXITCODE -ne 0) { Fail "docker compose up fehlgeschlagen (docker compose logs)." }
Say "Container gestartet"

# --- 4) Health ---------------------------------------------------------------
Head "Auf Bereitschaft warten"
$ready = $false
for ($i = 0; $i -lt 90; $i++) {
    try {
        $health = Invoke-RestMethod -Uri ($baseUrl + "/api/health") -TimeoutSec 3
        if ($health.status -eq "ok") { $ready = $true; break }
    } catch {
        Start-Sleep -Seconds 2
    }
}
if (-not $ready) { Fail "API antwortet nicht unter $baseUrl (docker compose logs api)." }
Say "API antwortet"

# --- 5) Modelle --------------------------------------------------------------
Head "Sprecher-Modelle pruefen"
$segmentation = Join-Path $Root "models\sherpa\segmentation\*.onnx"
$embedding = Join-Path $Root "models\sherpa\embedding\*.onnx"
$hasModels = (Test-Path -Path $segmentation) -and (Test-Path -Path $embedding)

if ($hasModels) {
    Say "vorhanden"
} elseif ($SkipModelDownload) {
    Say "uebersprungen - Sprechertrennung bleibt inaktiv"
} elseif ($null -eq (Get-Command python -ErrorAction SilentlyContinue)) {
    Say "Python nicht gefunden - bitte scripts\fetch_models.py manuell ausfuehren"
} else {
    Say "lade Modelle (einmalig, ca. 35 MB) ..."
    python (Join-Path $Root "scripts\fetch_models.py")
}

Head ("LLM-Modell pruefen (" + $model + ")")
$ollamaReady = $false
$modelList = ""
for ($i = 0; $i -lt 30; $i++) {
    $modelList = docker compose exec -T ollama ollama list 2>$null
    if ($LASTEXITCODE -eq 0) { $ollamaReady = $true; break }
    Start-Sleep -Seconds 3
}

if (-not $ollamaReady) {
    Say "Ollama antwortet nicht - KI-Auswertung bleibt vorerst deaktiviert"
} else {
    $modelPresent = $false
    foreach ($row in $modelList) {
        if ($row -like ($model + "*")) { $modelPresent = $true }
        if ($row -like ("*" + $model + "*")) { $modelPresent = $true }
    }
    if ($modelPresent) {
        Say "vorhanden"
    } elseif ($SkipModelPull) {
        Say "fehlt - Download uebersprungen"
    } else {
        Say ("fehlt - lade " + $model + " (einmalig, mehrere GB) ...")
        docker compose exec -T ollama ollama pull $model
    }
}

# --- 6) Abschluss ------------------------------------------------------------
Head "Fertig"
Write-Host ""
Write-Host ("   Smemo laeuft: " + $baseUrl) -ForegroundColor Green
Write-Host ("   Login: " + $baseUrl + "/login") -ForegroundColor DarkGray
Write-Host "   Logs:   docker compose logs -f api" -ForegroundColor DarkGray
Write-Host "   Stoppen: docker compose down" -ForegroundColor DarkGray
if (-not $NoBrowser) { Start-Process $baseUrl }

if ($Gui) {
    Write-Host ""
    Write-Host "== Aufnahme-Fenster starten ==" -ForegroundColor Cyan
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "gui.ps1") -NoBackend
    exit $LASTEXITCODE
}

if ($Record) {
    Write-Host ""
    Write-Host "== Aufnahme starten ==" -ForegroundColor Cyan
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $PSScriptRoot "record.ps1") -Source $Source
    exit $LASTEXITCODE
}
exit 0

