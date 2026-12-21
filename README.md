# Smemo – lokale Meeting-Notizen (Architektur, Setup, Betrieb)

Smemo ist eine **vollständig lokal laufende** Anwendung für Audioaufnahme, Upload,
Transkription, Sprechererkennung und KI-Auswertung über ein lokales Ollama-Modell.
Es gibt keine Cloud-Calls, keine Telemetrie und keine externen APIs zur Laufzeit.

Die lokale semantische Suche für den Chat ist unter [RAG über Transkripte](docs/RAG.md)
beschrieben, einschließlich Docker-Konfiguration und automatischer Indexierung.

```
Browser/Client ──HTTP(localhost)──> smemo-api (FastAPI, Docker) ──HTTP──> smemo-ollama (Docker)
                                        │
                                        ├── faster-whisper  (STT)
                                        ├── sherpa-onnx     (Diarization + Speaker-Embeddings)
                                        └── data/  (SQLite, Roh-Audio, WAV 16k, Exporte, Profile)
```

## 0. Repository-Aufteilung (4 Repos)

Smemo ist in vier eigenständige Repositories aufgeteilt, die im selben
Elternordner nebeneinander liegen:

| Repo | Inhalt | Rolle |
| --- | --- | --- |
| **`smemo-server`** (dieses Repo) | Backend, Web-UI/Frontend, Ollama-Compose, Launcher, Start-/Admin-Skripte | Server + lokale Steuerung |
| **`smemo-client`** | Aufnahme-Client (Python, Windows/Linux) + Installer | PC-Client (`smemo-recorder`) |
| **`smemo-mobile`** | iOS-/Android-App (React Native, Expo) | Mobile-App |
| **`smemo-docker`** | Headless-Container-Betrieb (api-Image, Compose, Installer) | Server im Container |

Der Launcher (`smemo.pyw`) bleibt in **diesem** Repo und steuert das lokale
Backend (Docker) samt Web-Frontend. Den Aufnahme-Client installierst du separat
aus `smemo-client` (`installer/install.ps1` bzw. `installer/install.sh`); der
Launcher startet ihn über `.venv-client` oder das installierte Programm
`smemo-recorder` (Pfad über `SMEMO_CLIENT_SOURCE` überschreibbar).

```text
smemo-app/
├── smemo-server/   ← dieses Repo (Server, Ollama, Web-Frontend, Launcher)
├── smemo-client/   ← Aufnahme-Client + Installer (Windows/Linux)
├── smemo-mobile/   ← Expo-App (iOS/Android)
└── smemo-docker/   ← Container-Betrieb (headless)
```

## 1. Warum ein nativer Python-Client für Systemaudio?

Systemaudio (Meeting-Ton aus Browser/Teams/Zoom) lässt sich auf Windows nur über
**WASAPI-Loopback** abgreifen. Docker Desktop läuft in einer WSL2-VM **ohne Audio-Geräte** –
ein Container kann Mikrofon oder Systemaudio grundsätzlich nicht sauber aufnehmen.
Deshalb:

* **Backend + Ollama** laufen in Docker (reproduzierbar, isoliert, persistente Volumes).
* **Aufnahme-Client** läuft nativ auf dem Host (`client/`), nimmt Mikro + Loopback auf und
  streamt PCM-Chunks an die lokale API.

Client in **Python** (statt .NET), weil: gleiche Sprache wie Backend (gemeinsames
Audio-/PCM-Handling), `soundcard` liefert WASAPI-Loopback inkl. Geräte-Enumeration
plattformübergreifend (unter Linux: PulseAudio-Monitorquellen), und es ist ohne
zweite Toolchain installierbar (`pip install -e client` im Repo `smemo-client`). Eine .NET/NAudio-Variante wäre
gleichwertig möglich – die Schnittstelle ist nur `POST /api/capture/sessions/{id}/chunks`.

## 2. Projektstruktur

Im Hauptordner liegt nur der Launcher plus Konfiguration (`docker-compose.yml`,
`.env`, `config.json`, `README.md`, `pytest.ini`). **Doppelklick-Datei ist
`smemo.pyw`** – eine Datei für Windows, Linux und macOS (unter Windows ohne
Konsolenfenster). `smemo.cmd`/`smemo.sh` bleiben als Fallback, wenn Python nicht
mit `.pyw` verknüpft ist. Alle Start-/Aufnahmeskripte liegen sortiert in `scripts/`.

```
smemo.pyw             Launcher-Fenster – eine Datei, Doppelklick (Win/Linux/macOS)
smemo.cmd / smemo.sh  Fallback-Wrapper (Python nicht gefunden / Terminal)
scripts/start.cmd|ps1 Ein-Klick-Start (Docker, .env, Modelle, Browser, -Record/-Gui)
scripts/pre-install.sh|ps1 Vorinstallation: Docker/Tkinter/ffmpeg + .env, Client, Modelle
scripts/docker-access.sh  Docker-Zugriff: check | prefix | run | fix (Gruppe ohne Re-Login)
scripts/record.cmd|ps1 Aufnahme mit einem Klick (startet Backend + Client selbst)
scripts/gui.cmd|ps1   Aufnahme-Fenster: Quellen wählen, Pegel, Start/Pause/Stopp
scripts/              weitere Helfer (fetch_models.py, smoke_test.py …)
config.json           Einstellungen (Modelle, Sprecher, LLM, Limits) – kein Secret
launcher/             Launcher-Logik (Pfade, .env, Befehle, Aktionen, UI, Theme)
launcher.log          Protokoll der letzten Starts (lokal, wird nicht versioniert)
backend/app/          FastAPI-App (API, UI, Pipeline, Engines, Exporte)
backend/tests/        pytest-Suite mit Mock-Engines (ohne Modelle lauffähig)
backend/Dockerfile    isoliertes Server-Image; Build-Context nur backend/
docker-compose.server.yml  Override: Named Volumes, Modell-Setup-Job (Appliance)
# Aufnahme-Client → eigenes Repo smemo-client (client/ + installer/)
scripts/              Modell-Download, lokaler Start, Verifikation
docs/                 ARCHITECTURE.md, SECURITY.md
data/                 Laufzeitdaten (nicht im Git): raw/, work/, exports/, smemo.sqlite3
models/               lokale Modelle (sherpa-onnx, whisper, HF-Cache) – nicht im Git
# Mobile-App → eigenes Repo smemo-mobile (Expo/React Native, TypeScript)
docker-compose.yml    api + ollama + caddy (TLS); kanonische Compose-Datei
```

## 3. Schnellstart

### Docker & Docker Compose installieren (Linux)

Smemo braucht **Docker Engine** mit dem **Compose-Plugin** (`docker compose`).
Die Vorinstallationsskripte (`scripts/pre-install.*`) erledigen das automatisch;
manuell je nach Distribution:

**Debian / Ubuntu**
```bash
sudo apt-get update
sudo apt-get install -y docker.io docker-compose-v2
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"     # danach neu anmelden (oder: newgrp docker)
```

**Fedora / RHEL**
```bash
sudo dnf install -y docker docker-compose-plugin
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"
```

**Arch Linux**
```bash
sudo pacman -S --needed docker docker-compose
sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"
```

Fehlt `docker-compose-v2` / `docker-compose-plugin`: offizielles Docker-Repository
einrichten – <https://docs.docker.com/engine/install/> (bringt `docker compose` mit).
Prüfen: `docker --version` und `docker compose version`.

**Windows / macOS:** Docker Desktop – <https://docs.docker.com/desktop/>
(unter Windows „Linux-Container“). Unter Windows ist kein `usermod`/`sg` nötig.

**`.env`:** Optional lässt sich das Startpasswort des `admin`-Kontos vorgeben:
`SMEMO_ADMIN_INITIAL_PASSWORD`. Ohne Vorgabe wird ein
**zufälliges** Passwort erzeugt und in `<data>/initial-admin-password.txt` (0600)
abgelegt (der Pfad steht im Startlog); nur mit `SMEMO_ALLOW_DEFAULT_ADMIN=true`
gilt bewusst `admin`/`admin`. Eine Anmeldung ist nur mit Benutzerkonto möglich –
einen gemeinsamen Zugangs-/API-Token gibt es nicht mehr.

### Einrichtung per Setup-Assistent (CLI)

Der geführte Assistent erledigt Admin-Passwort, Betriebsart (lokal / LAN),
TLS **oder** zusätzlich HTTP und erzeugt das Zertifikat (lokale CA) bzw. eine
Let's-Encrypt-`Caddyfile` – inklusive Anleitung, welche CA auf Windows/Linux/
macOS/Android/iOS installiert werden muss:

```bash
python setup.py
# danach starten:
docker compose up -d --build        # bzw. ./smemo.sh
```

### Erstinstallation – in dieser Reihenfolge

| Schritt | Windows (PowerShell/CMD) | Linux / macOS (Terminal) |
|---|---|---|
| **1. Installieren** (einmalig) | `powershell -ExecutionPolicy Bypass -File scripts\pre-install.ps1` | `./scripts/pre-install.sh` |
| **2. Docker-Zugriff** (nur wenn nötig) | Launcher-Button **„Docker-Zugriff einrichten“** (Docker Desktop muss laufen) | `./scripts/docker-access.sh check`, bei Exitcode 1: `sudo ./scripts/docker-access.sh fix` |
| **3. Starten** | `smemo.cmd` (oder Doppelklick auf `smemo.pyw`) | `./smemo.sh` |
| **Diagnose in der Konsole** | `python smemo.pyw --check`<br>`python smemo.pyw --start-backend` | `./smemo.sh --check`<br>`./smemo.sh --start-backend` |

**Linux / macOS**

```bash
# 1) Einmalig: Systempakete (Docker, Tkinter, ffmpeg), .env + Token, Container-
#    Benutzer (SMEMO_RUN_UID/GID), Client, Modelle – startet am Ende das Backend.
./scripts/pre-install.sh

# 2) Nur wenn der Socket-Zugriff fehlt („permission denied“):
./scripts/docker-access.sh check      # Exitcode 0 = alles nutzbar
sudo ./scripts/docker-access.sh fix   # Gruppe einrichten + sofort prüfen

# 3) Launcher starten (Backend, Frontend, Aufnahme-Fenster)
./smemo.sh
```

**Windows** (kein `bash` nötig, kein `usermod`/`sg`)

```powershell
# 1) Einmalig: winget installiert Python 3.12 (inkl. Tkinter), ffmpeg, Docker Desktop
powershell -ExecutionPolicy Bypass -File scripts\pre-install.ps1

# 2) Docker-Desktop starten und im Launcher „Docker-Zugriff einrichten“ wählen
#    (nur nötig, wenn „Docker nicht bereit“ steht – dieselbe Logik wie oben)

# 3) Launcher starten
.\smemo.cmd        # alternativ: Doppelklick auf smemo.pyw
```

Nur den Projekt-Teil wiederholen (ohne Systempakete):
`./scripts/pre-install.sh --skip-system` bzw.
`powershell -ExecutionPolicy Bypass -File scripts\pre-install.ps1 -SkipSystem`.

Wenn `./scripts/docker-access.sh check` weiterhin mit Exitcode 1 endet, nennt die
Ausgabe die Ursache (Socket-Pfad und -Rechte, Gruppe des Sockets, `DOCKER_HOST`)
sowie den passenden nächsten Befehl.

**Wenn „Backend starten“ im Fenster nichts bewirkt:** dasselbe in der Konsole
starten – dort ist jede Zeile sichtbar, bei einem Fehlschlag inklusive
Container-Status und der letzten API-Protokollzeilen:

| Plattform | Befehl |
|---|---|
| Linux / macOS | `./smemo.sh --start-backend` |
| Windows | `python smemo.pyw --start-backend` |

Alle Ausgaben landen zusätzlich mit Zeitstempel in `launcher.log` im Projektordner
(bei Bedarf direkt dort nachsehen).

Diagnose ohne Änderungen: `./scripts/pre-install.sh --check` bzw.
`… -File scripts\pre-install.ps1 -CheckOnly`.

Die native iOS-/Android-App liegt im eigenen Repo **`smemo-mobile`**.
Unter Fedora/Linux ist auch eine Installation ohne Docker möglich:
[`docs/LINUX.md`](docs/LINUX.md) beschreibt den Betrieb mit rootless Podman.

**Server separat betreiben:** [`backend/README.md`](backend/README.md) beschreibt
das eigenständige Docker-Compose-Paket. Nur den Ordner `backend/` auf den Server
kopieren, Zugangsdaten in `.env` setzen und Modelle sowie Container dort starten.
App, Aufnahme-Client und Launcher müssen dafür nicht mitinstalliert werden.

### Launcher-Fenster (alles per Klick)

```text
smemo.pyw              # Doppelklick: Windows, Linux, macOS (eine Datei)
.\smemo.cmd            # Windows-Fallback, wenn .pyw nicht verknüpft ist
./smemo.sh             # Linux/macOS-Fallback (Terminal)
```

Doppelklick je Plattform:

| Plattform | Vorgehen |
|---|---|
| Windows | `smemo.pyw` doppelklicken (python.org-Installer verknüpft `.pyw` mit `pythonw.exe` → kein Konsolenfenster). |
| Linux | einmalig `chmod +x smemo.pyw`, danach im Dateimanager doppelklicken. |
| macOS | einmalig `chmod +x smemo.pyw`; Doppelklick startet über den »Python Launcher«, sonst `open smemo.pyw`. |

> Warum nicht **eine** Endung für alles? Doppelklick wird vom Betriebssystem über
> die Endung entschieden (Windows `.pyw`/`.cmd`, macOS `.command`, Linux
> „ausführbar + Shebang“). `smemo.pyw` ist der gemeinsame Nenner; die beiden
> Wrapper bleiben deshalb als Fallback.

Der Launcher erkennt die Plattform und bündelt alle Startwege in einem Fenster:

* **Backend starten / stoppen**, **Frontend öffnen** (Web-UI im Browser)
* **Aufnahme-Fenster öffnen** (Mikrofon, Ausgänge, Programme + Pegel)
* **Voraussetzungen prüfen** und **Fehlendes installieren**: `.env` + Token,
  Docker/Compose, Container (optional neu bauen), Sprecher-Modelle, LLM-Modell und
  die Client-Umgebung (`.venv-client`, inkl. `proc-tap` auf Windows)
* **Docker-Check beim Start**: Läuft Docker nicht, zeigt der Launcher rot
  „Backend kann nicht gestartet werden, weil Docker nicht gestartet werden kann“
  (inkl. Grund: nicht installiert, Dienst aus, Compose fehlt, **kein Zugriff auf
  den Socket**) und deaktiviert „Backend starten“, bis Docker bereit ist.
  Fehlt nur der Socket-Zugriff, ist der Button **„Docker-Zugriff einrichten“**
  aktiv – er richtet die Gruppe ein und prüft sie sofort (kein Ab-/Anmelden).
* **Dunkelgraues Design** ist Standard; hell mit `SMEMO_GUI_THEME=light`
  (`$env:SMEMO_GUI_THEME="light"` vor dem Start setzen).

Das Protokoll im Fenster zeigt jeden Befehl mit Ausgabe. Für Skripte/Diagnose ohne
GUI: `python smemo.pyw --check` (oder `python smemo.py --check` – gleicher Code).

### Konfiguration: `.env` (Umgebung/Secrets) und `config.json` (Einstellungen)

* **`.env`** enthält nur Umgebung und Secrets: `SMEMO_PORT`,
  `SMEMO_ENABLE_DOCS`, `SMEMO_LOG_LEVEL`, `SMEMO_LOG_FILE` (Logdatei für die
  Admin-Seite `/logs`; leer = `<data>/logs/smemo.log`, `off` = nur stdout),
  `SMEMO_REMOTE_LLM_API_KEY` sowie
  `SMEMO_RUN_UID`/`SMEMO_RUN_GID` (Benutzer, als der der `api`-Container läuft –
  siehe „Dateirechte: Container läuft als du“).
* **`config.json`** enthält alle Einstellungen: Whisper-Modell/Gerät/Sprache,
  Sprecher-Schwellen, LLM-Modell/Temperatur, Limits, Demo-Modus.
  Bequem editierbar im Launcher über **Einstellungen** (Registerkarten
  „Modelle“, „Sprecher“, „KI-Auswertung“, „Limits“); nach dem Speichern bietet
  der Launcher „Backend jetzt neu starten“ an.
* **Präzedenz:** Umgebungsvariablen (und `.env`) schlagen `config.json` – praktisch
  für einmalige Tests, z. B. `$env:SMEMO_WHISPER_MODEL="medium"`.
* Im Container wird `config.json` read-only nach `/app/config.json` gemountet
  (`SMEMO_CONFIG_FILE`). Ohne Datei gelten die Defaults.

### Ein Klick / ohne Eingaben

**Windows** – `scripts\start.cmd`/`start.ps1` (Doppelklick im Explorer funktioniert
ebenfalls):

```powershell
.\scripts\start.cmd     # oder:
.\scripts\start.ps1     # ohne Browser: .\scripts\start.ps1 -NoBrowser
```

**Linux / macOS** – dieselbe Aufgabe übernimmt `pre-install.sh` (Installation +
Backend-Start), starten danach mit dem Launcher; ohne Docker:
`./scripts/podman.sh start`:

```bash
./scripts/pre-install.sh    # installiert und startet das Backend
./smemo.sh                  # Launcher-Fenster
```

Das Skript erledigt alles selbst:

1. prüft Docker (startet bei Bedarf Docker Desktop und wartet)
2. legt `.env` an (Startpasswort des Admin-Kontos optional in `.env`)
3. baut das Image (cached) und startet `api` + `ollama`
4. wartet auf `/api/health`
5. lädt fehlende Modelle (sherpa-Sprechermodelle, Ollama-LLM)
6. öffnet `http://127.0.0.1:8080`

Optionen: `-NoBuild`, `-SkipModelPull`, `-SkipModelDownload`, `-NoBrowser`,
`-Record` (startet direkt eine Aufnahme), `-Gui` (öffnet das Aufnahme-Fenster),
`-Source mic|system|split|mixed`.

### Setup-Assistent (Einrichtung in sechs Schritten)

`smemo.pyw` → **„Setup-Assistent“** (oder `smemo.cmd` → Knopf oben rechts):

1. **Voraussetzungen** – Docker/Compose, Client-Umgebung, Modelle prüfen/installieren.
   Die Prüfung läuft direkt im Dialog und zeigt jede Zeile mit ✓/✗ und Hinweis;
   die Installation läuft im Hauptfenster (Protokoll dort), danach wird erneut geprüft.
2. **Zugang** – das **Startpasswort des Admin-Kontos** setzen
   (`SMEMO_ADMIN_INITIAL_PASSWORD`; leer = zufälliges Passwort in
   `<data>/initial-admin-password.txt`, gilt nur bei neuer, leerer Datenbank).
   `SMEMO_ALLOW_DEFAULT_ADMIN=true` erlaubt bewusst `admin`/`admin` (nur Entwicklung).
   Einen gemeinsamen Zugangs-/API-Token gibt es nicht mehr.
3. **Netzwerk & TLS** – nur lokal oder LAN mit TLS; erzeugt lokale CA +
   Server-Zertifikat inkl. Export/Anleitung (`certs/INSTALL.txt`).
4. **Modelle (Hardware)** – liest CPU-Kerne, RAM und Grafikkarte und **empfiehlt ein
   Whisper-Modell**: schwache Hardware → `tiny`/`base`, mittlere → `small`, viel
   RAM/GPU → `medium`/`large-v3` (mit `cuda`/`float16`, wenn eine NVIDIA-GPU mit
   genug VRAM gefunden wird). Alternativen (schneller/genauer) sind wählbar; das
   passende Ollama-LLM wird mitgesetzt. „Modell übernehmen“ schreibt
   `whisper_model`, `whisper_device`, `whisper_compute_type`, `ollama_model`
   in `config.json`.
5. **Datenbank** – SQLite (Standard, aktiv) oder PostgreSQL / MariaDB / SQL Server.
   **„Verbindung testen“** prüft die Angaben; **„Treiber installieren“** holt einen
   fehlenden Python-Treiber per `pip` (Ziel wählbar: dieses Python zum Testen/Anlegen
   oder die Backend-Umgebung `.venv`); **„Datenbank anlegen“** führt ein geprüftes
   `CREATE DATABASE` aus (SQLite legt die Datei an). Die Werte landen als
   `SMEMO_DB_*` in der `.env`. Server-Datenbanken sind **vorbereitet** –
   das Backend nutzt weiterhin SQLite, Details in [`docs/DATABASE.md`](docs/DATABASE.md).
6. **Übersicht** – Zusammenfassung aus `.env`, `config.json` und den Eingaben
   (Adresse, Admin-Passwort, Modell, Datenbank, Zertifikat) plus
   nächste Schritte. **„Alles speichern“** übernimmt Zugang, Netzwerk, Zertifikate
   und Datenbank in einem Schritt; das Häkchen **„Backend danach neu starten“**
   (Standard) startet das Backend direkt neu. Ungespeicherte Eingaben werden beim
   Schließen gemeldet. Die `.env` wird dabei nur an den geänderten Schlüsseln
   aktualisiert (Kommentare bleiben); vorher entsteht `.env.bak`.
   **„Als setup.json speichern“** schreibt die Werte im Format des Headless-Setups
   (`smemo-docker/smemo_setup`), **„setup.json laden“** übernimmt sie wieder
   (bei fehlender `.env` automatisch beim Öffnen). Achtung: `setup.json` enthält
   Zugangsdaten und ist deshalb gitignored.

Alle schreibenden Schritte laufen **im Hintergrund** (Zertifikate, Hardware,
Datenbanktest, Speichern): das Fenster bleibt bedienbar, die Buttons sind
gesperrt und der Status zeigt den laufenden Schritt.

**Was der Assistent wo ablegt**

| Aktion | Datei | Inhalt |
|---|---|---|
| „Zugang speichern“ / „Alles speichern“ | `.env` (+ `.env.bak`) | `SMEMO_ADMIN_INITIAL_PASSWORD` |
| „Netzwerk speichern“ (Tab 3) | `.env` | `SMEMO_LAN_BIND`, `SMEMO_TLS_PORT`, `SMEMO_PUBLIC_HOST/-ORIGIN`, `SMEMO_ALLOWED_HOSTS`, `SMEMO_COOKIE_SECURE`, `SMEMO_HSTS_SECONDS` |
| „Zertifikat erzeugen“ | `certs/` | lokale CA, `server.crt`/`server.key` (Caddy), PFX/DER-Exporte, `INSTALL.txt` |
| „Modell übernehmen“ | `config.json` | `whisper_model`, `whisper_device`, `whisper_compute_type`, `ollama_model` |
| „Speichern“ (Datenbank) | `.env` | `SMEMO_DB_ENGINE`, `SMEMO_DB_HOST/PORT/NAME/USER/PASSWORD` |
| „Als setup.json speichern“ | `setup.json` (gitignored) | Port, Modelle, `database`, `lan`, `admin_password` (Headless-Format) |

Alle Schlüssel stehen zentral in `launcher/env_schema.py`; Tests prüfen, dass
`.env.example`, der GUI-Assistent, `setup.py` und das Headless-Setup dieselbe
Liste verwenden (`launcher/tests/test_env_schema.py`).

### Modelle & Hardware (RAM/VRAM)

Die Modellwahl steuert `config.json` (`whisper_model`, `ollama_model`, …) bzw.
`SMEMO_WHISPER_MODEL` / `SMEMO_OLLAMA_MODEL`. Der Assistent schlägt automatisch
vor; hier die Übersicht zum Selbst-Entscheiden (Richtwerte, Whisper `int8`/CPU
bzw. `float16`/GPU):

| Whisper-Modell | Download | RAM (CPU) | VRAM (GPU) | Tempo / Genauigkeit |
|---|---|---|---|---|
| `tiny` | ~0,1 GB | ~1 GB | ~1 GB | sehr schnell, ungenau |
| `base` | ~0,2 GB | ~1 GB | ~1 GB | schnell |
| `small` | ~0,5 GB | ~2 GB | ~2 GB | Kompromiss (**Standard**) |
| `medium` | ~1,5 GB | ~4–5 GB | ~4–5 GB | genauer, langsamer |
| `large-v3` | ~3 GB | ~8–10 GB | ~6–10 GB | beste Genauigkeit |

Empfehlung des Assistenten: GPU ≥10 GB VRAM → `large-v3`, ≥6 GB → `medium`, sonst
`small`; ohne GPU nach RAM: ≥32 GB → `medium`, ≥16 GB → `small`, ≥8 GB → `base`,
sonst `tiny`.

| Ollama-LLM | RAM/VRAM (Q4) | Einsatz |
|---|---|---|
| `llama3.2:1b` | ~2 GB | < 8 GB RAM |
| `llama3.2:3b` | ~4 GB | ~8 GB RAM |
| `llama3.1:8b` | ~6–8 GB | ≥ 16 GB RAM (**Standard**) |
| größere Modelle (z. B. 70B) | ≥ 40 GB | starke GPU / Server |

Für GPU-Beschleunigung muss Docker die NVIDIA-GPU sehen (NVIDIA Container
Toolkit); ohne GPU läuft alles auf der CPU (langsamer, aber voll funktionsfähig).

#### Hardware-Stufen und empfohlene Modelle (low / medium / high)

Smemo nutzt pro Aufgabe ein eigenes Modell (Router, Tagging, Übersetzen,
Protokoll, REG, Chat). Die **Einstellungen** erkennen die Hardware automatisch,
zeigen die passende Stufe und die empfohlenen Modelle und können sie mit einem
Klick übernehmen (`POST /api/llm/tasks/apply-recommendation`). Die Stufe ergibt
sich aus VRAM bzw. RAM:

| Stufe | RAM | VRAM (GPU) | CPU | Typische Hardware |
|---|---|---|---|---|
| **low** | 4–8 GB | – (CPU) | 2–4 Kerne | Laptop, Mini-PC, VM |
| **medium** | 16–32 GB | 6–10 GB | 4–8 Kerne | Arbeitsplatz-PC mit Mittelklasse-GPU |
| **high** | ≥ 32 GB | ≥ 10 GB | ≥ 8 Kerne | Workstation / Server mit starker GPU |

Empfohlene Modelle je Stufe (Ollama-Tags; ein Modell kann mehrere Aufgaben
übernehmen):

| Aufgabe | low | medium | high |
|---|---|---|---|
| **Router / Entscheider** (`router_eval`) | `qwen2.5:1.5b` | `llama3.2:3b` | `llama3.2:3b` |
| **Sprecher / wer sagt was** (`tagging`) | `llama3.2:3b` | `llama3.1:8b` | `qwen2.5:14b` |
| **Übersetzen** (`translate`) | `qwen2.5:3b` | `qwen2.5:7b` | `qwen2.5:14b` |
| **Protokoll & Zusammenfassung** (`protocol`) | `llama3.2:3b` | `llama3.1:8b` | `qwen2.5:14b` |
| **Fragen über Text / REG** (`reg`) | `llama3.2:3b` | `llama3.1:8b` | `qwen2.5:14b` |
| **Normaler Chat** (`chat`) | `llama3.2:3b` | `llama3.1:8b` | `qwen2.5:14b` |
| **Embeddings (RAG)** | `nomic-embed-text` | `mxbai-embed-large` | `bge-m3` |

Grobe Speicherrichtwerte (Q4-Quantisierung, Modell + Kontext):

| Modell | RAM/VRAM | Einsatz |
|---|---|---|
| `qwen2.5:1.5b` | ~2 GB | Router auf schwacher Hardware |
| `llama3.2:3b` | ~4 GB | low-Stufe, alle Aufgaben |
| `qwen2.5:3b` | ~4 GB | Übersetzen auf low |
| `llama3.1:8b` | ~6–8 GB | medium-Stufe (**Standard**) |
| `qwen2.5:7b` | ~6–8 GB | Übersetzen auf medium |
| `qwen2.5:14b` | ~10–12 GB | high-Stufe |
| `nomic-embed-text` | < 1 GB | Embeddings (RAG), low |
| `mxbai-embed-large` | ~1 GB | Embeddings (RAG), medium |
| `bge-m3` | ~2 GB | Embeddings (RAG), high |

> **Hinweis:** Für den Betrieb mit mehreren Modellen gleichzeitig (z. B. Router
> und Spezialmodell) sollte ausreichend RAM/VRAM vorhanden sein. Ollama lädt
> Modelle bei Bedarf nach; mit `OLLAMA_MAX_LOADED_MODELS=1` bleibt der Speicher
> knapp. Die Empfehlungen sind Richtwerte – kleinere Modelle laufen immer,
> größere nur mit genug Speicher.

In der Web-UI unter **Einstellungen** lässt sich die Zuordnung direkt pflegen:

- **Aufgaben-Zuordnung (Aufgabe → Modell):** pro Aufgabe (Router, Sprecher,
  Übersetzen, Protokoll, REG, Chat) ein Dropdown – genau ein Modell pro Aufgabe.
  „Standard" nutzt das Fallback-Modell (`ollama_model`).
- **Ollama-Modellliste → Spalte „Im Chat":** pro Modell eine Checkbox. Alle so
  aktivierten Modelle stehen im Chat zur Auswahl (mehrere möglich). Ist keines
  aktiviert, wird das für die Aufgabe „Chat" gewählte Modell angeboten.
- **RAG / Embedding-Modell:** Dropdown für das Ollama-Embedding-Modell des
  Retrievals (z. B. `nomic-embed-text`). Wirkt sofort.
- **Transkription (Modell/Gerät) → Modell:** Dropdown für das Whisper-/SST-Modell
  (`tiny` … `large-v3`). Wirkt beim nächsten Transkript.

Änderungen werden sofort wirksam (kein Neustart nötig).

### Aufnahme-Fenster (GUI)

Das Aufnahme-Fenster gibt es in **zwei Varianten** – derselbe Code, unterschiedlich
gestartet:

| Variante | Start | Zugang |
|---|---|---|
| **Eigenständiges Programm** (für Anwender) | Startmenü „Smemo Aufnahme“ (`smemo-recorder`) | beim ersten Start eintragen: Server-Adresse, Benutzername/Passwort |
| **Im Projekt** (Entwicklung/Debug) | `scripts\gui.cmd`, Launcher → „Aufnahme-Fenster“ | `.env` bzw. `SMEMO_API` + Benutzerkonto |

```powershell
# Installer liegt im Repo smemo-client (Geschwisterordner)
powershell -ExecutionPolicy Bypass -File ..\smemo-client\installer\install.ps1   # Windows
../smemo-client/installer/install.sh                                             # Linux/macOS
smemo-recorder --settings                                                        # Einrichtung ändern
```

Die Einrichtung liegt danach in `%APPDATA%\Smemo\recorder.json` (Linux/macOS:
`~/.config/smemo` bzw. `~/Library/Application Support/Smemo`), Aufnahmen unter
`recordings` daneben. Vom Launcher gesetzte Umgebungswerte haben Vorrang – so
bleibt der Debug-Weg mit der `.env` unverändert. Details: `installer/README.md`
im Repo **`smemo-client`**.

Jeder Start wird in `%APPDATA%\Smemo\client.log` protokolliert (nötig, weil das
Programm ohne Konsole läuft); die Startmenü-Verknüpfung **„Smemo Aufnahme
(Diagnose)"** startet es mit Konsole. Das Fenster-Symbol stammt aus
`client/smemo_client/assets/logo.png` (im Repo `smemo-client`), erzeugt aus
`logo/entwurf1.jpg` mit `smemo-client/scripts/make_icons.ps1`.

```powershell
.\scripts\gui.cmd            # Doppelklick: verbindet sich (startet Backend bei Bedarf)
.\scripts\gui.ps1            # dasselbe aus PowerShell
.\scripts\start.ps1 -Gui     # Backend starten und direkt das Fenster öffnen
```

Das Fenster verbindet sich sofort mit dem Backend (startet es bei Bedarf selbst) und
zeigt dann:

**Einfach-Modus (Standard, für Einsteiger):** keine Geräteauswahl – zwei Zeilen,
automatisch belegt:

* **Mikrofon** – Standard-Mikrofon des Systems
* **Systemton** – Standard-Ausgabegerät (Loopback)

Jede Zeile hat nur ein Häkchen **„nicht aufnehmen“** („stumm“), alles andere
passiert automatisch: Pegelvorschau, Start, Pause, Stopp. Beide Geräte werden als
**Systemvorgabe** aufgenommen und vor jedem Start sowie über **„Geräte prüfen“**
neu ausgelesen – wechselst du in Windows die Standardausgabe (z. B. Headset
anstecken), gilt sofort das neue Gerät, ohne Neustart.
Der Schalter **„Einfacher Modus“** oben in den Aufnahme-Quellen schaltet auf die
ausführliche Ansicht um (Geräte/Programme frei wählen). Die Wahl wird in
`gui-preferences.json` gemerkt; `SMEMO_GUI_EASY=0` erzwingt die ausführliche
Ansicht.

* **Quellen hinzufügen** (ausführliche Ansicht): Mikrofone, **Ausgänge** (Loopback
  eines Ausgabegeräts) und **Programme** (nur der Ton einer Anwendung, z. B. Teams).
  Mikrofon und System/Programm bleiben getrennte Spuren, mehrere Einträge einer
  Gruppe werden gemischt.
* **Pegel je Quelle**: runde Pegelbalken mit Spitzenhalter und dB-Wert – schon vor dem
  Start sichtbar („Pegel-Vorschau“), während der Aufnahme live.
* **Start / Pause / Stopp**: Pause verwirft das Gehörte (kein Audio, keine
  Zeitgutschrift), Stopp lädt die Chunks hoch und startet die Verarbeitung.
* Titel, Sprache, erwartete Sprecherzahl und Live-Vorschau wie in `scripts\record.ps1`.
  Sprache: **automatisch erkennen**, Deutsch, **Schweizerdeutsch (Mundart)**, Englisch, …
* Modernes Fenster-Design (Sun Valley); dunkel mit `SMEMO_GUI_THEME=dark`
  (`$env:SMEMO_GUI_THEME="dark"` vor dem Start setzen).

**Programm-Audio** nutzt WASAPI-Process-Loopback (Windows 10 2004+) über das Paket
`proc-tap`. `scripts\gui.ps1` installiert es beim ersten Start automatisch (einmalig, inkl.
`scipy`). Ist es nicht vorhanden oder zu alt, bleibt nur die Programm-Auswahl
deaktiviert – Mikrofon und Ausgänge funktionieren unverändert.

### Sprachen & Schweizerdeutsch

Die Sprachauswahl hat drei Möglichkeiten:

* **Feste Sprache** (z. B. Deutsch, Englisch, Französisch …): Die Sprache wird
  gesetzt und es läuft **keine** Erkennung – das ist der schnellste Weg.
* **Automatisch erkennen – einsprachig**: Die Sprache wird aus den ersten Sätzen
  bestimmt (Whisper liefert sie beim Transkribieren ohnehin) und wie eine manuelle
  Auswahl gesetzt. Für einsprachige Aufnahmen die richtige Wahl.
* **Automatisch erkennen – mehrsprachig**: Die Sprache wird **je Abschnitt** erkannt
  und im Transkript neben jeder Zeile angezeigt – für Gespräche, in denen die Sprache
  wechselt. Das dauert deutlich länger; nach 3 Stunden
  (`SMEMO_LANGUAGE_MULTILINGUAL_MAX_MINUTES`, Default 180) wird abgebrochen und die
  restlichen Abschnitte fallen auf die dominante Sprache zurück.

Wird eine Auto-Variante gewählt, weist Smemo darauf hin, dass eine feste Sprache
schneller ist, und bietet die direkte Sprachwahl an.

* **Sprachbericht**: Jede Aufnahme bekommt einen Bericht, z. B.
  „Sprache: Englisch – Englisch 93 %, Deutsch 4 %“. Bei fester Sprache entfällt die
  Audio-Erkennung; der Bericht zeigt dann die gewählte Sprache.
* **Schweizerdeutsch**: Whisper kennt keinen eigenen Code dafür. Smemo nutzt `de` +
  Mundart-Prompt für die Transkription und erkennt den Dialekt an typischen
  Wortmarkern (`nöd`, `isch`, `gsi`, `öppis`, `chunnt`, `hüt`, …). Anzeige dann:
  „Schweizerdeutsch (Mundart erkannt)“, inklusive der erkannten Sprachanteile.
* **Manuell wählbar** in GUI/Upload: `de`, `gsw` (auch `de-CH` bzw.
  „Schweizerdeutsch“), `en`, `fr`, … Nachträglich über **Neu verarbeiten**
  (`{"language": "gsw"}`) änderbar.
* **Standard**: `SMEMO_WHISPER_LANGUAGE` leer = automatische Erkennung
  (`.env`/`docker-compose.yml` sind so voreingestellt).

Hinweis: Die Erkennung ist eine Wahrscheinlichkeit, keine Garantie. Für ein
verlässliches „Schweizerdeutsch“-Ergebnis hilft es, die Sprache im Aufnahme-Fenster
direkt auf **Schweizerdeutsch (Mundart)** zu stellen.

### Aufnahme mit einem Klick

```powershell
.\scripts\record.cmd                  # Doppelklick: nimmt Mikro + Systemaudio auf
.\scripts\record.ps1 -Source mic      # nur Mikrofon
.\scripts\record.ps1 -Source system   # nur Systemaudio
.\scripts\record.ps1 -Title "Weekly Sync" -Duration 1800
.\scripts\record.ps1 -Speakers 3      # erwartete Sprecherzahl (inkl. dir) vorgeben
.\scripts\record.ps1 -Devices         # Geräte anzeigen und beenden
```

`scripts\record.ps1` startet **bei Bedarf selbst** das Backend (`scripts\start.ps1`), legt beim ersten
Mal automatisch `.venv-client` an, installiert den Client und beginnt sofort mit der
Aufnahme. Strg+C beendet und startet die Verarbeitung. Alternativ alles in einem
Schritt: `.\scripts\start.ps1 -Record -Source split`.

Mit `-Speakers N` sagst du vorab, wie viele Personen sprechen (dich eingerechnet) –
die Sprechertrennung wird dadurch deutlich stabiler. Ohne Angabe erkennt Smemo die
Zahl automatisch.

Automatisch beim Anmelden starten (optional, bewusst nicht voreingestellt):
Verknüpfung von `scripts\record.cmd` in `shell:startup` legen – Smemo nimmt dann nach jedem
Login auf, bis du das Fenster schließt.

### Frische Installation (ein Skript)

**Reihenfolge:** `pre-install.sh` → `docker-access.sh fix` → `smemo.sh`.
Der zweite Schritt ist nur nötig, wenn der Socket-Zugriff fehlt (Meldung
„permission denied“) – er ist idempotent und lässt sich jederzeit wiederholen.
`pre-install.sh` setzt außerdem `SMEMO_RUN_UID`/`SMEMO_RUN_GID` in die `.env` und
übernimmt `data/`/`models/` auf deinen Benutzer (Details: „Dateirechte: Container
läuft als du“).

**Linux/macOS** – `pre-install.sh` installiert Docker, Tkinter, ffmpeg, richtet
alles ein **und startet das Backend**:

```bash
./scripts/pre-install.sh              # 1) Systempakete + Projekt (.env, Client, Modelle) + Start
./scripts/docker-access.sh check      # 2) Zugriff prüfen (Exitcode 0 = nutzbar)
./scripts/docker-access.sh fix        #    Zugriff einrichten (nur wenn check != 0)
./smemo.sh                            # 3) Launcher starten

./scripts/pre-install.sh --check      # nur prüfen (ändert nichts)
./scripts/pre-install.sh --dry-run    # zeigen, was passieren würde
./scripts/pre-install.sh --runtime podman
./scripts/pre-install.sh --skip start --skip whisper
./scripts/pre-install.sh --fix-access  # nur Schritt 2 (Docker-Zugriff einrichten)
```

**Windows** – dasselbe über winget (Python 3.12 inkl. Tkinter, ffmpeg, Docker Desktop):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\pre-install.ps1
powershell -ExecutionPolicy Bypass -File scripts\pre-install.ps1 -CheckOnly
powershell -ExecutionPolicy Bypass -File scripts\pre-install.ps1 -SkipSystem -Skip "whisper"
```

Schritt 2 (Docker-Zugriff) entfällt unter Windows – dort gibt es kein `sg`/`usermod`;
Docker Desktop muss laufen, der Launcher prüft den Zugriff selbst und bietet bei
Bedarf **„Docker-Zugriff einrichten“** an.

Beide rufen denselben Kern auf (`scripts/preinstall.py`, läuft überall mit Python 3.10+):

| Schritt | Ergebnis |
|---|---|
| `env` | `.env` aus `.env.example`; fehlt `SMEMO_RUN_UID`/`SMEMO_RUN_GID` in einer vorhandenen `.env`, werden sie ergänzt |
| `dirs` | `data/`, `models/sherpa`, `models/whisper`, `models/hf` |
| `client` | `.venv-client` + Aufnahme-Client (`pip install -e ../smemo-client/client[mic,apps]`) |
| `models` | **Sprecher-Modelle** über `scripts/fetch_models.py` (~35 MB) |
| `whisper` | Whisper-Modell über `scripts/fetch_whisper.py` (~500 MB, geprüft) |
| `backend` | `.venv` + `backend/requirements.txt` – nur mit `--with-backend` |
| `docker` | Image bauen (`docker compose build api`) – nur mit `--with-docker` |
| `llm` | `llama3.1:8b` nach Ollama – nur mit `--with-llm` (mehrere GB) |
| `start` | **Backend starten** (`docker compose up -d`, erster Lauf mit `--build`) und auf `/api/health` warten |

Einzeln wiederholbar: `python3 scripts/preinstall.py --skip models` usw.

#### Docker-Zugriff: eine Stelle für alles

`usermod -aG docker $USER` wird von der Vorinstallation automatisch ausgeführt –
die Gruppe gilt aber erst in der **nächsten** Sitzung, bis dahin scheitern
`docker`-Befehle mit „permission denied“. Deshalb gibt es genau **ein** Skript,
das über den Zugriff entscheidet: `scripts/docker-access.sh`.

Ist der Zugriff nicht nutzbar, hilft ein Befehl (fragt einmal nach dem Passwort):

```bash
sudo ./scripts/docker-access.sh fix
./scripts/docker-access.sh check     # Exitcode 0 = bereit
```

> **Nur Linux/macOS.** Unter Windows gibt es weder `usermod` noch `sg` – dort ist
> Docker Desktop zuständig, und im Launcher erledigt der Button
> **„Docker-Zugriff einrichten“** dasselbe.

| Aufruf | Wirkung |
|---|---|
| `./scripts/docker-access.sh check` | Diagnose: Socket-Rechte, Gruppen, `DOCKER_HOST`, `sg`/`sudo`; Exitcode 0 = nutzbar |
| `./scripts/docker-access.sh prefix` | wie Docker läuft: `direct`, `sg:<gruppe>`, `sudo`, `denied`, `stopped`, `none` |
| `./scripts/docker-access.sh run …` | `docker …` mit dem Zugriff, der funktioniert |
| `./scripts/docker-access.sh fix` | richtet die Gruppe des **richtigen** Benutzers ein (`SUDO_USER` statt `root`), verifiziert sofort und legt notfalls `/etc/sudoers.d/smemo-docker` an |

Launcher (`launcher/docker_access.py`) und `scripts/preinstall.py` nutzen
dasselbe Skript – deshalb gibt es keine widersprüchlichen Meldungen mehr:

* **Gruppe eingetragen, Sitzung alt** → Aufruf über `sg <gruppe> -c "…"`,
  ohne Passwort und ohne Abmelden.
* **Benutzer nicht eingetragen** → `./scripts/docker-access.sh fix`
  (bzw. `./scripts/pre-install.sh --fix-access`); der Launcher bietet dafür den
  Button **„Docker-Zugriff einrichten“**.
* **Socket gehört z. B. `root:root`** (Snap, Devcontainer, WSL-Integration) →
  `fix` erkennt das und nutzt die sudo-Regel als Rückfallebene.

Nach dem Lauf ist das Backend bereits gestartet (Ausgabe
`Backend erreichbar: http://127.0.0.1:8080`); der Launcher findet es sofort.

#### Dateirechte: Container läuft als du

> **Nur Linux/macOS.** Unter Windows bildet Docker Desktop die Dateirechte ab –
> dort ist nichts einzustellen (`SMEMO_RUN_UID`/`SMEMO_RUN_GID` bleiben leer).

`./data` und `./models` sind **Bind-Mounts von deinem Rechner**. Das Image bringt
den Benutzer `10001` mit – gehören die Ordner dir (`1000`), darf der Container sie
nicht beschreiben und stirbt beim Start mit:

```
RuntimeError: Smemo kann die Datenordner nicht anlegen – das Backend startet deshalb nicht.
Ordner:  /data/raw
Fehler:  Permission denied (errno 13)
Prozess: UID 10001, GID 10001
```

Deshalb läuft der `api`-Container mit **deiner** UID/GID:

* `docker-compose.yml`: `user: "${SMEMO_RUN_UID:-10001}:${SMEMO_RUN_GID:-10001}"`
* `./scripts/pre-install.sh` trägt deine IDs in die `.env` ein und übernimmt
  Dateien aus älteren Läufen (`sudo chown -R $(id -u):$(id -g) data models`,
  bei `sudo ./pre-install.sh` korrekt über `SUDO_USER`).
* Die **Appliance-Variante** (`docker-compose.server.yml`, benannte Volumes) bleibt
  bewusst bei `10001:10001`, damit die Volumes dem Image-Benutzer gehören.

Manuell (ohne Vorinstallation):

```bash
printf 'SMEMO_RUN_UID=%s\nSMEMO_RUN_GID=%s\n' "$(id -u)" "$(id -g)" >> .env
sudo chown -R "$(id -u):$(id -g)" data models
docker compose up -d --force-recreate
```

#### Was die Vorinstallation anfasst (Sicherheit)

* **Nur generierte Ordner**: `.venv-client` / `.venv`. Eine kaputte Umgebung wird
  **umbenannt** (`.venv-client.broken-<Zeitstempel>`), nicht gelöscht.
* **Nie gelöscht**: `.env`, `data/`, `models/`, `config.json`, Aufnahmen.
* **`.env`**: wird nicht überschrieben; ergänzt werden nur leere/fehlende Werte
  – `SMEMO_RUN_UID`, `SMEMO_RUN_GID` (Rechte 0600).
* **`data/` und `models/`**: bleiben erhalten. Gehören einzelne Dateien noch dem
  alten Container-Benutzer (`10001`), werden sie per `chown -R` auf dich
  übernommen (nur Linux, nur mit `sudo`/als root möglich).
* **Kein `sudo`**, kein `apt`, kein `pip install --user` aus dem Python-Teil; nur
  `pre-install.sh`/`pre-install.ps1` installieren Systempakete (mit sudo/winget).
* **Start als root wird abgelehnt** (sonst gehören die Dateien root) – Ausnahme
  `--allow-root`.
* **get-pip.py**: ausschließlich HTTPS (auch nach Weiterleitungen), 60 s Timeout,
  max. 8 MB, Inhaltsprüfung, Installation nur in die Ziel-Umgebung. Abschaltbar:
  `--no-get-pip` (offline).
* **`--dry-run`** zeigt nur, was passieren würde (kein Download, keine Änderung).

#### Wenn die Vorinstallation scheitert

Meldungen enthalten die **Originalausgabe** des Systems und einen passenden Hinweis:

| Meldung | Ursache / Lösung |
|---|---|
| `… konnte nicht angelegt werden – … ensurepip is not available` | venv-Paket fehlt. Das Skript legt die Umgebung dann **ohne** pip an und zieht pip per `get-pip.py` nach; die alte Umgebung wird als `.venv-client.broken-*` **gesichert** (nicht gelöscht) |
| `Aufnahme-Client konnte nicht installiert werden – … Failed building wheel` | Compiler/Header fehlen: `sudo apt install build-essential python3-dev` |
| `… ensurepip is not available` / „Failing command" | venv-Paket fehlt: `sudo apt install python3-venv python3.12-venv` (bzw. `python3.14-venv` für Python 3.14). **Das Skript versucht es inzwischen selbst**: Umgebung ohne pip anlegen und pip über `get-pip.py` nachziehen (braucht Internet) |
| `… No module named pip` | Umgebung ohne `pip` (Debian ohne `python3-venv`): `sudo apt install python3-venv python3.12-venv`, dann `rm -rf .venv-client`; das Skript zieht `pip` sonst selbst per `ensurepip` nach |
| `… No matching distribution found` | Paket existiert nicht für diese Python-Version → Python 3.12 verwenden |
| `… Connection refused` / `name resolution` / `Read timed out` | Internet/Proxy: `HTTPS_PROXY` setzen oder `--pip-index https://…/simple`; das Skript wiederholt Netzwerkfehler selbst (3×, pip-Cache hilft) |
| etwas anderes | vollständiges pip-Protokoll liegt als `pip-client.log` im Projektordner |

Nur den Projekt-Teil wiederholen: `./scripts/pre-install.sh --skip-system`
(bzw. `python3 scripts/preinstall.py --skip models,whisper`).

Welche Fassung des Skripts läuft? `python3 scripts/preinstall.py --version`
(zeigt Version, Pfad und Python). Das Skript versucht bei der Client-Installation
automatisch zuerst `-e` (editierbar) und danach eine normale Installation; fehlt
`pip` in der Umgebung, wird es über `ensurepip` nachgezogen. Fehlt `ensurepip` ganz
(Debian ohne `python3-venv`, z. B. bei Python 3.14), legt das Skript die Umgebung
ohne pip an und installiert pip über das offizielle `get-pip.py`. Für die Umgebungen
wählt es **automatisch den besten Python** (3.10–3.13); ist nur ein neueres Python
vorhanden (z. B. 3.14), warnt es und nutzt es als Notlösung – oder man gibt einen
Interpreter fest vor: `--python /usr/bin/python3.12`.

### Manuell (Schritt für Schritt)

**Windows (PowerShell)**

```powershell
# 0) Konfiguration
Copy-Item .env.example .env        # optional SMEMO_ADMIN_INITIAL_PASSWORD setzen

# 1) Backend + Ollama starten (beide nur auf 127.0.0.1 gebunden)
docker compose up -d --build

# 2) LLM-Modell lokal ziehen (einmalig, benötigt Internet)
docker compose exec ollama ollama pull llama3.1:8b

# 3) Sprecher-Modelle lokal ziehen (einmalig, ~35 MB, kein Hugging-Face-Login nötig)
python scripts\fetch_models.py

# 4) UI öffnen:  http://127.0.0.1:8080
```

**Linux / macOS (bash)** – Schritt 0b ist dort **Pflicht** (Bind-Mount-Rechte,
sonst stirbt der Container mit `Permission denied` auf `/data`):

```bash
# 0) Konfiguration
cp .env.example .env                        # optional SMEMO_ADMIN_INITIAL_PASSWORD setzen

# 0b) Container läuft als du: UID/GID in .env + alte Dateien übernehmen
printf 'SMEMO_RUN_UID=%s\nSMEMO_RUN_GID=%s\n' "$(id -u)" "$(id -g)" >> .env
sudo chown -R "$(id -u):$(id -g)" data models

# 1) Backend + Ollama starten
docker compose up -d --build

# 2) LLM-Modell lokal ziehen (einmalig, benötigt Internet)
docker compose exec ollama ollama pull llama3.1:8b

# 3) Sprecher-Modelle lokal ziehen (einmalig, ~35 MB)
python3 scripts/fetch_models.py

# 4) UI öffnen:  http://127.0.0.1:8080
```

**Docker ohne Socket-Zugriff (nur Linux/macOS):**
`sudo ./scripts/docker-access.sh fix` – unter Windows entfällt das (Docker Desktop,
Button „Docker-Zugriff einrichten“).

**Fail-closed:** Eine Anmeldung ist nur mit Benutzerkonto möglich (Benutzername +
Passwort, optional 2FA) – einen gemeinsamen Zugangs-/API-Token gibt es nicht mehr.
Jede `/api/*`-Route verlangt eine gültige Sitzung. Brute-Force-Versuche werden per
Kontosperre (`SMEMO_LOGIN_MAX_FAILED_ATTEMPTS`) und Rate-Limit begrenzt.

**Hardware-Token & Passkeys:** Im Konto (`/users` → **Hardware-Schlüssel**) lassen
sich FIDO2/WebAuthn-Schlüssel (YubiKey, Windows Hello, Touch ID …) registrieren –
entweder als **zweiter Faktor** nach dem Passwort oder als **Passkey für die
passwortlose Anmeldung**. Beim Registrieren wird vorab das Passwort (bzw. der
2FA-Code) verlangt. Ein passwortloses Konto meldet sich danach **nur** noch per
Passkey an (Benutzername Pflicht; die Passwort-Eingabe ist gesperrt). Das UI
**warnt beim Aktivieren von „passwortlos“ ausdrücklich**, dass es danach keinen
Selbst-Notfallzugang mehr gibt: Bewusst **keine** Wiederherstellungscodes – im
Notfall hilft ausschließlich der **Admin-Kontoreset** (siehe
„Kontowiederherstellung durch Admin“). „Passwortlos“ lässt sich durch Nutzer oder
Admin wieder deaktivieren – dabei wird ein neues Passwort gesetzt und gefragt, ob
die Passkeys als 2FA-Schlüssel bleiben. TOTP bleibt als Alternative für Clients
ohne WebAuthn (PC/Mobile). Details, Voraussetzungen (HTTPS) und Phasen:
[`docs/HARDWARE-TOKEN.md`](docs/HARDWARE-TOKEN.md).

**Kontowiederherstellung durch Admin:** Wenn jemand den Zugang zu einem Konto
verliert (Passkey/2FA/Gerät weg), gibt es keinen Selbst-Notfallzugang über
Wiederherstellungscodes. Stattdessen setzt ein Admin das Konto auf der
Benutzer-Seite (`/users` → **Konto zurücksetzen …**) zurück. Vorher zeigt das
Formular die letzten Aktivitäten des Kontos (Aktivitätsprotokoll, letzte 90 Tage)
und stellt daraus 2–3 Prüf-Fragen (z. B. zur zuletzt umbenannten Aufnahme). Der
Admin bestätigt die Identität, gibt eine Begründung an und setzt ein neues
Startpasswort. Der Reset entfernt alle Passkeys und 2FA und widerruft alle
Sitzungen; das neue Passwort muss beim nächsten Login geändert werden. Die
Fragen/Antworten und die Begründung landen zusammen mit dem Reset im
**manipulationssicheren Audit-Log** (`GET /api/system/audit`,
`/api/system/audit/verify`). Weder Aktivitäts- noch Audit-Einträge lassen sich
über die API löschen.

### Aufnahme-Client (Mikrofon + Systemaudio)

**Windows (PowerShell)**

```powershell
python -m venv .venv-client
.\.venv-client\Scripts\python.exe -m pip install -e ..\smemo-client\client

# Anmelden (Sitzung wird im Benutzerprofil gespeichert)
.\.venv-client\Scripts\python.exe -m smemo_client login --username <name>

# Geräte auflisten (inkl. Loopback)
.\.venv-client\Scripts\python.exe -m smemo_client devices

# Meeting aufnehmen: Mikro + Systemaudio getrennt (empfohlen für Sprecherzuordnung)
.\.venv-client\Scripts\python.exe -m smemo_client record --source split --title "Weekly" --live --speakers 3

# Alternative: nur Systemaudio, nur Mikro, oder beides gemischt
.\.venv-client\Scripts\python.exe -m smemo_client record --source system
.\.venv-client\Scripts\python.exe -m smemo_client record --source mixed

# Datei-Upload per CLI (zusätzlich zum Drag & Drop in der UI)
.\.venv-client\Scripts\python.exe -m smemo_client upload C:\pfad\meeting.m4a --title "Kunde XY"
```

`Ctrl+C` beendet die Aufnahme, lädt den Rest hoch und startet die Pipeline.

**Linux / macOS (bash)** – gleiche Befehle, anderer Pfad im venv:

```bash
python3 -m venv .venv-client
.venv-client/bin/python -m pip install -e ../smemo-client/client

# Anmelden (Sitzung wird im Benutzerprofil gespeichert)
.venv-client/bin/python -m smemo_client login --username <name>

# Geräte auflisten (Mikrofon; Monitor-/Loopback-Quellen je nach Soundserver)
.venv-client/bin/python -m smemo_client devices

# Meeting aufnehmen: Mikro + Systemaudio getrennt
.venv-client/bin/python -m smemo_client record --source split --title "Weekly" --live --speakers 3

# Datei-Upload per CLI
.venv-client/bin/python -m smemo_client upload ~/Downloads/meeting.m4a --title "Kunde XY"
```

> **Systemaudio:** unter Windows läuft es über WASAPI-Loopback (immer verfügbar).
> Unter Linux/macOS hängt es vom Soundserver ab – im Aufnahme-Fenster werden nur
> die Quellen angeboten, die das System tatsächlich liefert (PipeWire/PulseAudio-
> Monitor bzw. macOS-Bildschirmton). Für ein reines Mikrofon-Interview genügt
> `--source mic`.


## 4. Audioquellen im Detail

| Quelle | Weg | Sprecherlogik |
|---|---|---|
| Datei-Upload (WAV/MP3/M4A/FLAC/OGG/WebM) | UI oder CLI | Diarization auf der ganzen Datei |
| Mikrofon | Client `--source mic` | eine Spur → „Ich“ |
| Systemaudio | Client `--source system` | Loopback-Spur → Diarization |
| Beides getrennt (`split`, Standard) | Client, 2 Spuren | Mikro = „Ich“, System = Diarization |
| Beides gemischt (`mixed`) | Client, 1 Spur | Diarization auf dem Mix |

Getrennte Spuren sind qualitativ besser: Der lokale Sprecher ist eindeutig, das LLM
bekommt saubere Turns. `mix` ist der bequeme Fallback.

## 4b. Sprecher im UI prüfen und korrigieren

Auf der Session-Seite gibt es pro Abschnitt:

* **▶ abspielen** – spielt genau diesen Abschnitt (Start bis Ende) und markiert die
  Zeile; ein zweiter Klick auf **■** hält sofort an
* **Sprecher-Auswahl** – ordnet den Abschnitt einer anderen Person zu, falls die
  Erkennung daneben lag (wird sofort in der DB gespeichert)
* **Sprecher-Panel** – Namen vergeben und bei Bedarf mit Zustimmung der Person
  **„Stimme merken“** aktivieren. Eine einzelne Korrektur gilt nur für das Gespräch.
* **Zusammenführen** – zwei fälschlich getrennte Sprecher zu einer Person machen
  (Segmente werden umgehängt, Embeddings gemittelt)

Damit die Erkennung möglichst oft von allein passt, werden Cluster mit ähnlicher
Stimme automatisch zusammengeführt (`SMEMO_SPEAKER_MERGE_THRESHOLD`, Default 0.72)
und sehr kurze Cluster dem zeitlich nächsten Sprecher zugeschlagen
(`SMEMO_MIN_SPEAKER_SEGMENT_MS`, Default 800 ms). Die Mikrofon-Spur wird dabei nie
mit Remote-Spuren verschmolzen.

Für den Abgleich nutzt Smemo pro Stimme und Spur bis zu 18 Sekunden ohne
gleichzeitig sprechende Personen. Die automatische Benennung erfordert mindestens
1,5 Sekunden verwertbare Sprache, die eingestellte Mindestähnlichkeit und
mindestens 0,06 Vorsprung vor dem nächsten Profil. Bei knappem Abstand oder
kürzeren Proben kannst du den Vorschlag prüfen. Bei Gleichstand bleibt die
Stimme unbenannt. Mehrere ausdrücklich unter demselben Namen gespeicherte
Proben fließen nach Dauer gewichtet in das Profil des jeweiligen Kontos ein.
Die neuen Regeln gelten bei der nächsten Verarbeitung einer Aufnahme.

Neben dem Player sitzt die **Spur-Auswahl**: „Alle Spuren (Mix)“ spielt Mikrofon und
Systemaudio zusammen ab (Standard bei getrennten Aufnahmen), alternativ hörst du nur
eine Spur. Klickst du bei einer Spur auf ▶, wechselt der Player automatisch auf die
Spur, aus der der Abschnitt stammt – so hörst du immer die Stimme, die dort
tatsächlich gesprochen hat.

## 4c. Sprecherzahl: automatisch oder vorgeben

Standardmäßig schätzt Smemo die Anzahl der Sprecher selbst (Clustering über
Stimm-Embeddings). Wenn du die Zahl kennst, gib sie an – das ist der stärkste Hebel
für eine saubere Zuordnung:

| Zeitpunkt | Weg |
|---|---|
| beim Aufnehmen | `.\scripts\record.ps1 -Speakers 3` bzw. `--speakers 3` im Client |
| beim Upload | Feld **Sprecher (optional)** im Upload-Formular |
| in der App | im Entwurf vor dem Hochladen **Anzahl der Stimmen** auswählen |
| nachträglich | Zahl auf der Session-Seite eintragen → **Neu verarbeiten** |

`0`/leer heißt automatisch. Bei getrennten Spuren (`split`) zählt die Mikrofon-Spur
als „Ich“: aus `3` werden für die System-Spur 2 erwartete Stimmen.

### Wie du die Sprechererkennung zusätzlich verbesserst

1. **Getrennt aufnehmen** (`--source split`): „Ich“ ist eindeutig, nur die
   System-Spur wird diarisiert.
2. **Zahl vorgeben** (siehe oben) – verhindert, dass eine Stimme in zwei Sprecher
   zerfällt oder zwei Stimmen verschmelzen.
3. **„Stimme merken“** im Sprecher-Panel aktivieren. Der Mindestwert für die
   Kosinusähnlichkeit liegt bei 0,62 (`SMEMO_SPEAKER_MATCH_THRESHOLD`).
4. **Zusammenführen**, wenn dieselbe Person zweimal auftaucht.
5. **Abschnitte korrigieren** über die Sprecher-Auswahl je Zeile.
6. **Schwellen justieren** bei kleinteiligen Ergebnissen:
   `diarization_threshold` (Default 0.5) und `speaker_merge_threshold`
   (Default 0.72) in `config.json` (oder Launcher → Einstellungen).

## 4d. Fortschritt während der Verarbeitung

Die Session-Seite zeigt einen **Fortschrittsbalken mit Prozentwert und Schritt-Kette**
(„Audio vorbereiten → Transkribieren → Sprecher erkennen → KI-Auswertung → Fertig“).
Der Transkriptions-Fortschritt ist **echt**: er kommt aus den Whisper-Zeitstempeln
(`Segment-Ende / Audiolänge`), nicht aus einer Schätzung. Während der Live-Aufnahme
läuft der Balken unbestimmt („Aufnahme läuft …“), bei der LLM-Auswertung ebenfalls.
In der Übersichtsliste gibt es zusätzlich einen Mini-Balken je Aufnahme.

## 4e. Transkript & Auswertung im UI

* **Suche**: Das Feld über dem Transkript filtert nach Text und Sprecher, Treffer
  werden markiert und gezählt („x von y Abschnitten“).
* **Ein-/Ausklappen**: Das Transkript lässt sich über „Einklappen“/„Ausklappen“
  ausblenden. Der Zustand bleibt beim automatischen Aktualisieren (Polling) und –
  pro Aufnahme – auch nach einem Neuladen der Seite erhalten. Auf-/Zu-Zustände
  (Transkript, Abschnitte, Ordnerbaum) liegen im Cookie `smemo_collapse`, das
  Theme im Cookie `smemo_theme` – siehe **Darstellung** unten.
* **Abschnitt anhören**: Der ▶-Knopf je Zeile springt auf die **Spur des Abschnitts**
  (bei getrennten Aufnahmen) und stoppt am Segmentende. Der Player lädt die Spur
  explizit (`preload="none"` + `load()`), damit der Sprung nicht stumm bleibt.
* **Transkript exportieren**: Die Export-Leiste über dem Transkript bietet
  **PDF**, Markdown, TXT, JSON und SRT (`GET /api/sessions/{id}/export?format=…`).
  Direkt am Transkript gibt es zusätzlich „Transkript als PDF“. Das PDF enthält
  Kopf (Titel, Datum, Dauer, Teilnehmende), das komplette Transkript und die
  Auswertungen – erzeugt ohne Zusatzbibliotheken (`exporters/documents.py`).
* **Auswertung exportieren**: In jeder fertigen KI-Auswertung gibt es „Kopieren“
  (Zwischenablage), „PDF“ und „Word“ (DOCX, offenes OOXML-Format – Word/LibreOffice
  lesen es direkt). Beides entsteht im Backend **ohne Zusatzbibliotheken**
  (`backend/app/exporters/documents.py`), der Dateiname enthält Aufnahme + Auswertung.
* Endpunkt: `GET /api/sessions/{id}/analyses/{analysis_id}/export?format=pdf|docx|markdown|text`
* **Auswertung beim Upload wählen**: Im Upload-Formular gibt es eine Combobox mit
  den Auswertungs-Vorlagen. Ist eine gewählt, läuft diese Auswertung nach der
  Verarbeitung automatisch. „Keine Auswertung“ (Standard) startet nichts; eine
  globale Auto-Vorlage gibt es nicht mehr.
* **KI-Titelvorschlag**: Aus dem Inhalt schlägt die KI unter dem Titel einen
  neuen Titel vor („Übernehmen“/„Ablehnen“). Der Vorschlag erscheint nur, solange
  er nicht übernommen/abgelehnt wurde; das Setzen des Titels macht der Nutzer.
* **KI-Nachbearbeitung**: Ein Häkchen steuert Text-Korrektur **und**
  Sprecher-Nachbearbeitung (Namen/Rollen/Zuordnung) gemeinsam (Standard an).

**Darstellung & Sprache:** In der Kopfzeile liegt neben der Sprachauswahl der
Umschalter **Darstellung** (🌗 System / ☀️ Hell / 🌙 Dunkel). Standard ist
**System** und folgt der Betriebssystem-Einstellung (`prefers-color-scheme`);
die Wahl wird als Cookie `smemo_theme` gespeichert und serverseitig schon beim
Rendern angewandt (kein Aufblitzen). Auf-/Zu-Zustände von Abschnitten, Ordnerbaum
und Transkript liegen im Cookie `smemo_collapse` (ebenfalls dauerhaft pro Browser).

> **Frontend-Änderungen sichtbar machen:** Templates und `/static` liegen im
> Docker-Image. Nach einem Update daher `docker compose up -d --build api`
> (Launcher: „Fehlendes installieren“ mit „Image neu bauen“). Die Assets tragen
> ein Versions-Token (`?v=…`), damit der Browser nicht die alte JS-/CSS-Datei
> aus dem Cache nimmt.

## 4f. Aufnahmen filtern, sortieren und Benutzer-Zuordnung

Über der Aufnahmen-Tabelle gibt es eine Filterleiste (`/`, nur per API/JS geladen):

* **Titel-Suche** (`q`): Volltext (Teilsuche, Groß-/Kleinschreibung egal) im Titel.
* **Von / Bis** (`created_from`, `created_to`): Datumsbereich (YYYY-MM-DD, inklusive).
* **Sortierung** (`sort` + `direction`): `created_at`, `title`, `duration`,
  `status` – auf- oder absteigend. „Zurücksetzen“ leert alle Filter.
* Jede Aufnahme ist genau einem Konto zugeordnet. **Jeder sieht ausschließlich
  eigene Aufnahmen – auch Admins** (serverseitig erzwungen); eine Besitzer-Spalte
  und ein Besitzer-Filter gibt es daher nicht mehr.
* API: `GET /api/sessions?q=…&created_from=…&created_to=…&sort=…&direction=…`
  – Sortier-/Datumsangaben werden serverseitig validiert (Whitelist, kein SQL-Injection-Risiko).

### Ordner & Dateiverwaltung

Aufnahmen lassen sich in **Ordner** (auch verschachtelt) einsortieren – Ordner sind
reine Metadaten, die Audiodateien bleiben im Storage. Die Übersicht zeigt **Ordner
und Aufnahmen in einem gemeinsamen Baum** (Ordner auf-/zuklappen, Aufnahmen direkt
darin sichtbar und auswählbar):

* **Ordner erstellen** (optional in einem bestehenden Ordner = verschachtelt),
  **umbenennen**, **löschen** (Unterordner und Aufnahmen wandern in den Elternordner).
* **Auswählen**: Häkchen je Aufnahme oder je Ordner (inkl. Unterordner, mit
  Teilauswahl-Zustand); die Mehrfachaktionen (Neu verarbeiten, Auswerten, Export,
  Löschen, Verschieben) wirken auf die Auswahl. **„Alle auswählen“** markiert alle
  aktuell gefilterten Aufnahmen; der ZIP-Export umfasst alle ausgewählten
  (bis 1000) und **spiegelt die Ordnerstruktur** im Archiv (z. B.
  `Projekte/2026/Besprechung/transcript.md`).
* **Dateien umbenennen**: Titel einer Aufnahme im Baum ändern (PATCH).
* **Verschieben** per Mehrfachauswahl („Verschieben nach …“) **oder per Drag & Drop**
  einer Aufnahme (bzw. der Auswahl) auf einen Ordner oder auf „Ohne Ordner“.
* **Filter**: Suche/Datum/Tag/Favorit/Sortierung filtern die Aufnahmen; bei aktiver
  Suche klappt der Baum automatisch auf. Serverseitig: `GET /api/sessions?folder=<id>`
  (ein Ordner), `folder=root` (ohne Ordner), ohne `folder` (alle).
* API: `GET/POST /api/folders`, `PATCH/DELETE /api/folders/{id}`,
  `POST /api/sessions/move` (`{ids:[…], folder_id}`). Ordner und Aufnahmen sind pro
  Konto getrennt; Zyklen (Ordner in eigenen Unterordner) werden abgelehnt.
* **Aufräumen beim Löschen**: Beim Löschen einer Aufnahme werden auch ihre
  Ereignisse/Analysen/Tags mitgelöscht. Vorher blieben versiegelte Ereignis-Zeilen
  als Waisen zurück, an denen die Entschlüsselung im Dashboard scheiterte (500).

### Personen (Admin)

`/people` verwaltet **globale Sprecher-Identitäten** über alle Aufnahmen hinweg
(Admin-verwaltet, für Nutzer nicht sichtbar, ohne Audio/Embeddings – nur Name und
Statistik):

* Sprecher einer Aufnahme („Cluster“) lassen sich einer globalen Person zuordnen;
  so erkennt man dieselbe Person über mehrere Aufnahmen wieder.
* **Zusammenführen** mehrerer Einträge, wenn es dieselbe Person war (Aliasse), sowie
  **umbenennen** und **löschen**.
* Statistik je Person: Anzahl Aufnahmen und gesamte Sprechzeit
  (`person_stats`).

### Browser-Aufnahme (Systemsound)

Die Aufnahme im Browser (`/`) kann Mikrofon und – wo der Browser es erlaubt –
**Systemsound** aufnehmen. Systemsound liefert `getDisplayMedia` nur, wenn beim
Teilen „Audio teilen“ angehakt wird; das funktioniert zuverlässig in
**Chrome/Edge (Desktop)**, in anderen Browsern oft nicht. Voraussetzungen:
**sicherer Kontext** (HTTPS oder `localhost`) und die Freigabe
`display-capture=(self)` in der Permissions-Policy. Der Aufruf erfolgt direkt aus
der Klick-Geste (vor der Mikrofon-Abfrage), damit die Geste nicht verbraucht wird.
Für verlässliche System-Tonspuren empfiehlt sich der native Client (`smemo-client`).

### Tags & Chat-Kontext

* **Tags** haben keine Farbe mehr (neutrale Chips). In der Aufnahme-Ansicht schlägt
  die Eingabe nur die **eigenen** Tags des Kontos vor (`GET /api/tags`).
* **Chat-Kontext wählen** (`/chat` → „Kontext wählen“) zeigt oben die **letzten N**
  Aufnahmen (Standard 5, pro Benutzer einstellbar über
  `PATCH /api/auth/preferences` `{context_latest_limit}`) und darunter den
  **Ordnerbaum** mit Auswahlkästchen.
* **Chat-Skills**: Zusätzliche Anweisungen für das Modell. Verwaltet werden sie im
  Chat über den Knopf **⚙️ Skills** unten in der Chat-Seitenleiste (anlegen,
  **bearbeiten**, löschen; Admins zusätzlich global). Builtin-Skills liegen als
  `.md` in `backend/app/chat_skills/`, eigene in der DB. Im Chat angehakte Skills
  gelten nur für den aktuellen Chat. API: `GET/POST /api/chat/skills`,
  `PATCH/DELETE /api/chat/skills/{key}`; ein Skill kann andere einbinden
  (`{{skill:key}}`).

## 4g. Zugriff von außen (LAN/Internet) & TLS-Zertifikate

**Standardmäßig kein Außenzugriff.** API (8080) und Ollama (11434) sind nur an
`127.0.0.1` gebunden (Compose mappt auf Loopback). Andere Geräte erreichen den
Server also nicht – nur der Rechner selbst.

**LAN-Zugriff läuft ausschließlich über TLS (Caddy).** In der `.env` setzen:

* `SMEMO_LAN_BIND=0.0.0.0`
* `SMEMO_PUBLIC_HOST=smemo.lan` (der Name, unter dem Smemo erreichbar ist)
* `SMEMO_PUBLIC_ORIGIN=https://smemo.lan:8443`
* `SMEMO_ALLOWED_HOSTS=smemo.lan,192.168.1.20` (Name + IPs, unter denen zugegriffen wird)
* `SMEMO_COOKIE_SECURE=always`, `SMEMO_HSTS_SECONDS=31536000`

Caddy veröffentlicht dann `https://<host>:8443` nach außen und leitet an die – intern
weiterhin nur auf Loopback laufende – API weiter. TLS-Proxy starten:
`docker compose --profile lan up -d --wait`.

**Zertifikate erzeugen (lokale CA + Server-Zertifikat):** Launcher → **Setup-Assistent
→ „LAN mit TLS“**, oder im Backend-Environment
`python -m app.certificates --host smemo.lan --ip 192.168.1.20 --out certs`.
Hostname und **alle** `--ip`-Werte landen als SAN im Zertifikat (zusätzlich
`localhost`, `127.0.0.1` und `::1`, weil Caddy auch diese Adressen bedient). Ändern
sich Hostname oder IPs, wird das Zertifikat beim nächsten Lauf **automatisch neu
ausgestellt**; `--force` erzwingt eine Neuausstellung jederzeit.
Erzeugt in `certs/` (per `.gitignore` ausgeschlossen): `smemo-ca.crt` (PEM),
`smemo-ca.cer` (DER), `server.crt` + `server.key` (für Caddy), `smemo-server.pfx`
(PKCS#12, Passwort aus dem Setup) sowie `certs/INSTALL.txt`.

**CA auf den Geräten installieren** (sonst Zertifikatswarnung im Browser/App):

| System | Vorgehen |
|---|---|
| Windows | `smemo-ca.crt` doppelklicken → „Vertrauenswürdige Stammzertifizierungsstellen“, oder `certutil -addstore -f Root smemo-ca.crt` |
| Linux | `sudo cp smemo-ca.crt /usr/local/share/ca-certificates/ && sudo update-ca-certificates` (Firefox/Chromium nutzen teils eigene Speicher) |
| macOS | Schlüsselbund → „Immer vertrauen“, oder `sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain smemo-ca.crt` |
| Android | `smemo-ca.cer` als „CA-Zertifikat“ installieren (Einstellungen → Sicherheit) |
| iOS | `smemo-ca.cer` als Profil installieren → Einstellungen → Allgemein → Info → Zertifikatsvertrauen aktivieren |

Die exakten Schritte je System stehen automatisch in `certs/INSTALL.txt`
(auch ausgeben mit `python -m app.certificates --print-install-help`).

**Eigenes Zertifikat statt der lokalen CA:** passendes Zertifikat + Schlüssel (PEM,
inkl. Zwischenzertifikaten) als `certs/server.crt` und `certs/server.key` ablegen – Caddy
nutzt genau diese Dateien (`tls /certs/server.crt /certs/server.key`). Der Name muss zu
`SMEMO_PUBLIC_HOST` passen. Ein **öffentlich vertrauenswürdiges** Zertifikat
(z. B. Let's Encrypt) erspart die CA-Installation auf den Geräten, setzt aber eine
öffentliche Domain voraus (für `smemo.lan`/private IPs gibt es kein öffentliches Zertifikat).

**Zugriff aus dem Internet:** erfordert Portfreigabe/Reverse-Proxy/DynDNS – HTTPS ist
Pflicht. Sicherer als eine Portfreigabe ist ein **VPN** (z. B. WireGuard/Tailscale);
Smemo ist Local-First gebaut.

**Grafik: welche Zertifikats-Datei gehört wohin?**

```text
 certs/smemo-ca.key ──signiert──► certs/server.crt ──┐
 certs/smemo-ca.crt                certs/server.key ──┼─► Caddy (HTTPS :8443)
        │                                              └─►  tls …/server.crt …/server.key
        │  smemo-ca.crt/.cer auf JEDES Client-Gerät kopieren (trust store)
        ▼
 Clients (Browser/App) vertrauen der CA  →  keine Zertifikatswarnung
```

| Datei | Wohin? |
|---|---|
| `server.crt` + `server.key` | nur Server (Caddy, `./certs`) |
| `smemo-ca.key` | nur Server (geheim, signiert) |
| `smemo-ca.crt` / `smemo-ca.cer` | jedes Client-Gerät (installieren) |
| `smemo-server.pfx` | optional, Windows-Import |

**Konfigurationsordner (`config.json` + `.env`):** Beide dürfen in einem Unterordner
liegen. Setze `SMEMO_CONFIG_DIR` auf diesen Ordner (Umgebungsvariable bzw. im Compose
`environment:`). Die App lädt beim Start `config.json` und – falls vorhanden – die
`.env` daraus; Präzedenz: echte Umgebungsvariablen > `.env` > `config.json`. Im
Container per Volume gebunden und `SMEMO_CONFIG_DIR=/config` gesetzt → beim Neustart
(`docker compose restart api`) neu gelesen.

**Nur zum Debuggen – HTTP:** `SMEMO_BIND_ADDRESS=0.0.0.0` gibt die API unverschlüsselt
auf `:8080` frei (Standard bleibt Loopback). `SMEMO_LAN_BIND` betrifft nur Caddy
(HTTPS `:8443`). Bei HTTP zusätzlich die IP in `SMEMO_ALLOWED_HOSTS` eintragen und
`SMEMO_COOKIE_SECURE=auto` (nicht `always`) setzen – sonst `400 Invalid host header`
bzw. Login-Probleme.

## 5. Verifikation (konkrete Tests)

```powershell
# Alle Tests (Backend + Client, ohne Modelle/ffmpeg/Docker)
.\.venv\Scripts\python.exe -m pytest

# End-to-End-Smoke-Test: startet die API selbst und prüft Upload, Pipeline,
# Export, Audio-Endpunkt und das Capture-Chunk-Protokoll
.\.venv\Scripts\python.exe scripts\smoke_test.py --start-server

# Aufnahme-Test: nativer Client (simulierte Quelle) -> Backend -> Sprecher-Labels
.\.venv\Scripts\python.exe scripts\verify_client_flow.py

# Echte Engines prüfen (Whisper + sherpa-Diarization, keine Mocks):
python scripts\fetch_test_audio.py     # echte Sprachprobe (~500 kB, Public Asset)
# danach in config.json: "mock_pipeline": false und "whisper_model": "tiny"
docker compose up -d
# Datei models\testdata\speech-en.wav im UI hochladen -> Transkript + 2 Sprecher

# Alles auf einmal (Tests + Smoke + Health)
.\scripts\verify.ps1

# Lokaler Start ohne Docker (Mock-Modus)
.\scripts\run-local.ps1
```

Gegen eine laufende Instanz:

```powershell
curl http://127.0.0.1:8080/api/health
curl http://127.0.0.1:8080/api/system/info
curl -F "file=@C:\pfad\test.wav" -F "title=Upload-Test" http://127.0.0.1:8080/api/sessions
```

Erwartetes Ergebnis des Smoke-Tests (Mock-Engines):

```
[ok] Health: status=ok
[ok] Upload: session=<id>
[ok] Pipeline: 4 Segmente, 14000 ms, 2 Sprecher
[ok] Export: Markdown, ... Zeichen
[ok] Audio: ... Bytes WAV
[ok] Chunk: 128000 Bytes, 4000 ms
[ok] Capture: 1 Segmente
```

Mit echten Engines (`SMEMO_MOCK_PIPELINE=false`) dauert die Transkription je nach
Modell und CPU länger; der Smoke-Test pollt bis zu 90 s.

## 5b. Benutzer, Rollen und Schlüssel

Ab Version 0.4 gibt es **Benutzerkonten** (Standard, `SMEMO_MULTI_USER=true`):

* Beim ersten Start wird **`admin`** angelegt. Startpasswort:
  `SMEMO_ADMIN_INITIAL_PASSWORD` aus der `.env`; ohne Vorgabe erzeugt das Backend
  ein **zufälliges** Passwort und legt es in `<data>/initial-admin-password.txt`
  (0600) ab – der Pfad steht im Startlog. Nach dem ersten Login unter
  **Konto → Passwort ändern** ersetzen (die Datei verschwindet dabei).
  Nur `SMEMO_ALLOW_DEFAULT_ADMIN=true` erlaubt bewusst `admin`/`admin` (Entwicklung).
* **Administratoren** verwalten Benutzer (`/users` → „Benutzerverwaltung“):
  anlegen, Rolle wechseln, deaktivieren, **Passwort setzen**, **2FA zurücksetzen**,
  löschen. Aufnahmen, Transkripte, Chats und Dateien sehen sie jedoch **genau wie
  alle anderen ausschließlich für das eigene Konto** – es gibt **keinen**
  Admin-Zugriff auf fremde Inhalte.
* **Benutzer** sehen ausschließlich **ihre eigenen** Aufnahmen (serverseitig erzwungen).
* **Keine Selbst-Registrierung:** Konten legt ausschließlich ein Administrator in
  der **Benutzerverwaltung** (`/users` → „Benutzerverwaltung“, `POST /api/users`)
  an. Die frühere Registrierung (`/register`, `POST /api/auth/register`) wurde
  entfernt.
* Passwörter werden mit **Argon2id** gehasht; die Anmeldung läuft über ein
  HttpOnly-Session-Cookie (bzw. `Authorization: Bearer` für CLI/App) mit CSRF-Schutz.
* **Zwei-Faktor-Authentifizierung (TOTP, optional):** Unter **Konto → Sicherheit**
  kann jeder Benutzer 2FA aktivieren (QR-Code + Secret, RFC 6238: 6 Stellen,
  30 s, SHA-1). Ab dann verlangt `POST /api/auth/login` zusätzlich `totp`;
  die Web-Anmeldung blendet das Code-Feld ein. Admins können 2FA unter
  **Benutzerverwaltung → 2FA zurücksetzen** (z. B. Gerät verloren) und wie
  bisher das Passwort neu setzen – beides erscheint im Anmeldeverlauf des Kontos.
  Der Aufnahme-Client fragt den Code bei der Einrichtung ab (`2FA-Code`).
* **Anmeldeverlauf:** Erfolgreiche und fehlgeschlagene Anmeldungen werden
  protokolliert (Zeit, Ergebnis, Methode, Client/User-Agent, IP und grobe
  Netzwerk-Einordnung) und im Konto unter **Sicherheit → Anmeldeverlauf**
  angezeigt (`GET /api/auth/logins`). Die Tabelle `login_events` speichert
  keinen 2FA-Code und kein Passwort.
* **Kein gemeinsamer Token:** Es gibt keinen Zugangs-/API-Token (`SMEMO_API_TOKEN`)
  mehr – Zugriff gibt es ausschließlich über die **Benutzer-Anmeldung**. Seiten
  leiten ohne Sitzung auf `/login?next=…` um, `/api/*` antwortet mit `401`.
* **Brute-Force-/DDoS-Schutz:** Fehlversuche an `POST /api/auth/login` werden je
  Client-IP begrenzt (`SMEMO_AUTH_RATE_LIMIT_ATTEMPTS`, Standard 10 pro
  `SMEMO_AUTH_RATE_LIMIT_WINDOW_SECONDS` = 300 s) → `429` mit `Retry-After`.
  Zusätzlich sperrt das Konto nach `SMEMO_LOGIN_MAX_FAILED_ATTEMPTS` (Standard 5)
  für `SMEMO_LOGIN_LOCK_MINUTES` (Standard 10). Ein **globales** Limit
  (`SMEMO_REQUEST_RATE_LIMIT_ATTEMPTS`/`_WINDOW_SECONDS`, Standard 300/60 s)
  drosselt alle Anfragen je Client-IP (`/static/*` und `/api/health` ausgenommen).

**Schlüssel (wichtig!):** Beim ersten Start entstehen zwei Dateien:
`data/keys/master.key` (Master, versioniert) und `data/keys/admin-kek.key`
(separater Admin-KEK). Beide **getrennt von `data/` sichern** – ohne Master sind
Dateien und versiegelte DB-Felder nicht lesbar
(`SMEMO_MASTER_KEY_FILE`/`SMEMO_ADMIN_KEY_FILE` überschreiben die Pfade).

* **Envelope:** Jede Datei/jeder Textwert hat einen **eigenen DEK** (AES-256-GCM),
  verpackt mit dem User-KEK des Besitzers (`keyrings`/`keyring_versions`). Der
  User-KEK ist mit dem Master **und** dem Admin-KEK verpackt.
* **Rotation ohne Neuverschlüsselung:** `python scripts/rotate_keys.py
  --rotate-master` (nur KEK-Verpackungen) bzw. `--rotate-owner <id>` (nur
  DEK-Verpackungen; `--rewrap-objects` zieht den Bestand nach).
* **Kein Admin-Zugriff auf fremde Daten:** Die API gibt jedem Konto – auch Admins –
  ausschließlich eigene Inhalte heraus. Der frühere Admin-Notzugang
  (`X-Smemo-Reason`, `POST /api/users/{id}/key-access`) ist entfernt. Der
  **Admin-KEK** bleibt als getrennt aufbewahrter Krypto-Wrapper bestehen (u. a.
  für den Altbestand ohne Konto sowie ein mögliches Offline-Recovery-Werkzeug),
  öffnet aber **keinen** Zugriff über die laufende App.
  `GET /api/system/audit/verify` prüft weiterhin die HMAC-Kette des Zugriffs-Logs.

**Wenn der Master-Key fehlt (kein Backup):** Smemo startet mit einem neuen Key,
aber **Dateien und versiegelte DB-Texte sind verloren** (die User-KEKs sind nicht
mehr entpackbar). `python scripts/repair_keys.py` berichtet die betroffenen
Owner; `--force-renew-keks` stellt neue User-KEKs aus (nur für Neuaufbau).

**Einstellungen/Systemstatus** (`/settings`, `/api/system/info`) sind im
Mehrbenutzer-Betrieb **nur für Admins** erreichbar (normale Benutzer bekommen
eine Weiterleitung bzw. `403`); im Token-Betrieb (`multi_user=false`) bleiben
sie wie bisher offen.

```powershell
# Passwort auf dem Host setzen/zurücksetzen (Server vorher stoppen!):
docker compose stop api
python scripts/set_password.py --user admin --password admin --allow-weak
docker compose start api
# eigenes, sicheres Passwort (Richtlinie: min. 10 Zeichen):
python scripts/set_password.py --user admin --password "MeinSicheresPasswort123"
```

> Stand: **Envelope-Verschlüsselung** ist aktiv. Jede Datei/jeder Textwert nutzt
> einen eigenen DEK; User-KEKs sind mit Master **und** Admin-KEK verpackt;
> Master- und User-KEK-Versionen sind rotierbar, ohne die Nutzdaten neu zu
> verschlüsseln (`scripts/rotate_keys.py`). Ein rollenübergreifender Admin-Zugriff
> auf fremde Inhalte ist nicht möglich; Zugriffe über den Krypto-Pfad werden in
> `key_access_log` (HMAC-Kette) protokolliert. Dateien und DB-Felder sind über
> `encrypt_files`/`encrypt_fields` abschaltbar. Altbestand (v1) bleibt
> lesbar; Migration:
> `docker compose stop api` → `python scripts/encrypt_files.py --upgrade-legacy`
> und `python scripts/seal_db.py --data-dir data --upgrade-legacy` →
> `docker compose start api`. Zusätzlich `data/` mit BitLocker/FileVault/LUKS schützen.

## 6. Sicherheit & Datenschutz

* **Anmeldung ist Pflicht:** Es gibt keinen Zugangs-/API-Token mehr – jede
  `/api/*`-Route verlangt eine gültige Benutzer-Sitzung. Brute-Force wird per
  Kontosperre (`SMEMO_LOGIN_MAX_FAILED_ATTEMPTS`) und Rate-Limit je Client-IP
  gebremst.
* **LAN nur mit TLS:** Setup-Assistent → „LAN mit TLS“ erzeugt lokale CA +
  Server-Zertifikat (`certs/`, inkl. PFX-Export und Anleitung in `certs/INSTALL.txt`)
  und schaltet Caddy als TLS-Proxy frei (`https://<host>:8443`).
* Bindings: API nur `127.0.0.1:8080` (Host-Port-Mapping); Caddy standardmäßig
  `127.0.0.1:8443` – LAN bewusst über `SMEMO_LAN_BIND=0.0.0.0`.
* Host-/Origin-Prüfung: fremde `Host`-Header → `400`, fremde `Origin` bei
  schreibenden Requests → `403`.
* Kein Secret im Code: Token/URLs/Modelle ausschließlich über `.env`/Umgebungsvariablen.
* Upload-Validierung: Endungs-Allowlist **und** Magic-Byte-Sniffing, Größenlimit,
  Dateinamen werden nie als Pfad verwendet (UUID-Dateien, Pfadauflösung gegen `data/` geprüft).
* Trennung: `data/raw` (Roh-PCM), `data/work` (WAV 16k), `data/exports`, `data/smemo.sqlite3`.
* Aufräumen: Capture-Sessions mit TTL, Chunk-/Temp-Dateien werden beim Beenden/Fehler entfernt.
* Ollama-URL wird gegen eine Localhost/Private-IP-Allowlist geprüft (`SMEMO_ALLOW_REMOTE_LLM`).
* Container: non-root, `no-new-privileges`, read-only Filesystem + tmpfs.

Details: `docs/SECURITY.md`. Architektur: `docs/ARCHITECTURE.md`.

## 7. Modell-Konfiguration

Alle Werte unten liegen in **`config.json`** (JSON-Schlüssel = Feldname, z. B.
`whisper_model`); Umgebungsvariablen überschreiben sie bei Bedarf. Bequem
einstellbar über den Launcher → **Einstellungen**.

| Zweck | Default | Schlüssel in `config.json` |
|---|---|---|
| Whisper-Modell | `small` (CPU int8) | `whisper_model`, `whisper_device`, `whisper_compute_type` |
| Diarization | `sherpa_onnx` | `diarization_engine` = `none`/`sherpa_onnx`/`mock` |
| Embedding-Modelle | `models/sherpa/{segmentation,embedding}` | `SMEMO_DIARIZATION_MODEL_DIR` (Pfad = Umgebung) |
| LLM lokal (Ollama) | `llama3.1:8b` | `ollama_model` (`SMEMO_OLLAMA_URL` = Umgebung) |
| LLM remote (optional) | – | `remote_llm_url`, `remote_llm_model` (Key: `.env`) |
| Standard-Provider | `local` | `llm_provider` |
| Sprecher-Zusammenführung | automatisch (0.72) | `speaker_merge_threshold` |
| Kurze Cluster | 800 ms | `min_speaker_segment_ms` |
| Rechenlast der Verarbeitung | 1 Kern bleibt frei, niedrige Priorität | `pipeline_cpu_cores_reserved`, `pipeline_low_priority`, `whisper_cpu_threads` |
| Qualitätsmodus STT | `auto` | `stt_quality_mode` = `auto`/`fast`/`balanced`/`accurate` |
| Kontext vorheriger Segmente | `false` | `whisper_condition_on_previous_text` |
| VAD-Feinschliff | 500 / 200 ms | `whisper_vad_min_silence_ms`, `whisper_vad_speech_pad_ms` |
| Eigener Startprompt | – | `whisper_initial_prompt` (Eigennamen/Fachbegriffe) |
| Spuren parallel | `false` | `whisper_parallel_tracks` (mehrere Kerne/GPU) |
| Live-Vorschau-Modell | Hauptmodell | `whisper_live_model` (z. B. `tiny`) |
| Zweiter Durchgang | `false` | `stt_refine`, `stt_refine_min_logprob` |
| KI-Nachbearbeitung | `true` | `stt_postprocess`, `stt_postprocess_batch_size`, `stt_postprocess_max_segments`, `stt_postprocess_prompt` |
| Sprecher-Nachbearbeitung (KI) | `true` | `stt_postprocess_speakers`, `stt_postprocess_model`, `stt_postprocess_provider`, `stt_postprocess_min_confidence`, `stt_postprocess_speaker_prompt` |

### STT je Aufnahme erzwingen (Debug/Test, nur Admins)

Standardmässig ist alles `auto`: Modell, Gerät (CPU/GPU) und Rechenart werden aus
`config.json` und der erkannten Hardware abgeleitet. Für **Debug- und Testzwecke**
lässt sich je Aufnahme erzwingen, womit gerechnet wird – im Web-UI vor dem
Verarbeiten (Upload-Formular → „Erweitert: Transkription“) und beim
**Neu verarbeiten** einer bestehenden Aufnahme. Diese erweiterten Vorgaben sind
**ausschliesslich für Administratoren** sichtbar und wirksam; normale Konten
sehen den Abschnitt nicht, und vom Server werden entsprechende Werte dort
ignoriert (immer `auto`).

* **Qualität** (`fast`/`balanced`/`accurate`) setzt Beam-Size, Kontextnutzung und
  Wort-Zeitstempel als Paket.
* **Modell** (`tiny`…`large-v3`), **Gerät** (`auto`/`cpu`/`cuda`),
  **Berechnung** (`int8`/`float16`/…), **Beam-Size**, **Wort-Zeitstempel** und
  **Spuren parallel**.

Die API `GET /api/stt/options` liefert die Auswahllisten, die erkannte Hardware
und die aktuell wirksame Vorgabe; `GET /api/system/info` zeigt zusätzlich, was
tatsächlich gelaufen ist. Die Vorgabe einer Aufnahme liegt in
`sessions.stt_options`, das zuletzt genutzte Ergebnis in
`sessions.processed_stt_options`. Beispiel:

```jsonc
// POST /api/sessions/…/reprocess  (oder als Feld beim Upload)
{ "stt": { "model": "medium", "device": "cuda", "compute_type": "float16", "beam_size": 5 } }
```

Fällt eine angeforderte GPU zur Laufzeit aus, wechselt die Engine automatisch auf
CPU/int8 – der Dienst bleibt erreichbar.

### Genauigkeit weiter erhöhen

* **Zweiter Durchgang** (`stt_refine`): Abschnitte mit niedriger Konfidenz
  (`avg_logprob < stt_refine_min_logprob`, Standard −1.0) werden mit höherem Beam
  gezielt neu transkribiert. Nur ein *besserer* Wert ersetzt den alten Text.
* **KI-Nachbearbeitung** (`stt_postprocess`): Das Transkript wird nach der
  Erkennung per LLM korrigiert (Zeichensetzung, Gross-/Kleinschreibung,
  offensichtliche Erkennungsfehler) – Inhalte werden nicht verändert. Die
  Rückzuordnung ist robust: stimmt die Zeilenzahl nicht, bleibt der Originaltext.
  Remote-LLMs nur mit `allow_remote_llm`.
* **Sprecher-Nachbearbeitung** (`stt_postprocess_speakers`): Nach der
  Sprecher-Erkennung versucht ein LLM, Namen und Rollen aus dem Gespräch
  zuzuordnen, gleiche Stimmen zusammenzuführen und offensichtlich falsch
  zugeordnete Abschnitte umzusetzen. Sichere Vorschläge (ab
  `stt_postprocess_min_confidence`, Standard 80 %) werden automatisch
  übernommen, unsichere nur angezeigt. Beide Nachbearbeitungen sind
  standardmässig **an** und benötigen ein erreichbares LLM.
* **Live-Vorschau-Modell** (`whisper_live_model`): Während der Aufnahme rechnet die
  Vorschau mit einem kleineren Modell (`tiny`/`base`) und im schnellen Modus; die
  finale Transkription nutzt weiter das volle Modell.
* **Besseres Resampling**: Mit `soxr` (in den Requirements) werden Sample-Rate-
  Wechsel artefaktärmer; ohne das Paket greift scipy bzw. lineares Resampling.

Die Schalter **Zweiter Durchgang**, **KI-Nachbearbeitung** und
**Sprecher-Nachbearbeitung** sind auch im Web-UI (Upload-Formular und
Session-Kopf) wählbar und laufen standardmässig mit (pro Aufnahme abwählbar).
`whisper_parallel_tracks` bleibt bewusst standardmässig **aus**.


Ohne Diarization-Modelle läuft alles weiter: die Pipeline fällt auf einen Sprecher
zurück (Status wird im UI angezeigt). `"mock_pipeline": true` erzeugt Demo-Ergebnisse
ohne Modelle (zum Durchklicken der UI).

## 7b. LLM-Provider, Modelle pro Schritt und eigene Kategorien

### Zwei Provider: lokal und OpenAI-kompatibel

Smemo kennt zwei Provider-Typen:

| Provider | Typ | Zweck |
|---|---|---|
| `local` | Ollama | Standard, komplett lokal (`SMEMO_OLLAMA_URL`) |
| `remote` (Name frei wählbar) | OpenAI-kompatibel | OpenRouter, LM Studio, vLLM, Ollama `/v1` … |

Der Remote-Provider wird aktiv, sobald `remote_llm_url` in `config.json` gesetzt ist.
**Sicherheit:** Da Transkripte den Rechner verlassen, ist ein Remote-Endpunkt nur mit
`"allow_remote_llm": true` erlaubt (Opt-in). Der API-Key kommt ausschließlich aus
`.env`/Umgebung (`SMEMO_REMOTE_LLM_API_KEY`).

Beispiel **OpenRouter** in `config.json`:

```json
{
  "remote_llm_name": "openrouter",
  "remote_llm_url": "https://openrouter.ai/api/v1",
  "remote_llm_model": "anthropic/claude-3.5-sonnet",
  "allow_remote_llm": true,
  "llm_provider": "openrouter"
}
```

und in `.env`:

```ini
SMEMO_REMOTE_LLM_API_KEY=sk-or-...
```

Danach Container neu starten (`.\scripts\start.ps1 -NoBuild`) – im UI erscheinen beide Provider
mit ihren Modellen.

### Modell pro Schritt (Zusammenfassung, Action Items, Protokoll …)

Die Auswahl passiert an drei Stellen, mit klarer Vorrangregel:

1. **UI (Session-Seite):** Provider + Modell direkt vor dem Auswerten wählen
   → gilt nur für diesen Lauf.
2. **Prompt-Template:** `provider`/`model` (bei eigenen Templates im UI, bei
   Builtin-Templates im Frontmatter der `.md`-Datei) → Standard für diesen Schritt.
3. **Standard-Provider** (`llm_provider` in `config.json`) mit seinem Standardmodell.

Beispiel: `backend/app/prompts/protocol.md`

```markdown
---
title: Vollständiges Protokoll
provider: openrouter
model: anthropic/claude-3.5-sonnet
categories:
  - Ausgangslage
  - Beschlossene Punkte
  - Aufgaben
---
Erzeuge ein Protokoll … {{transcript}}
```

Typischer Aufbau: Zusammenfassung mit starkem Modell, Aufgabenliste mit dem schnellen
lokalen Modell (Kosten/Qualität pro Schritt steuern).

### Modelle nach Stärke wählen

`GET /api/llm/providers` liefert je Provider die Modelle inklusive `strength`
(`sehr schnell` → `sehr stark`), einem Hinweis und `installed`: `true` = vom
Provider tatsächlich gemeldet (bei Ollama aus `/api/tags`, also installiert),
`false` = nur Vorschlag aus dem kuratierten Katalog (`backend/app/llm/catalog.py`),
weil der Provider offline ist oder keine Modelle meldet. Solche Vorschläge werden
im Dropdown als „Vorschlag (nicht installiert)“ gekennzeichnet. Unbekannte, aber
installierte Modelle sind wählbar und werden als `unbekannt` einsortiert.

| Stärke | Lokal (Beispiele) | Remote (Beispiele) |
|---|---|---|
| sehr schnell | `llama3.2:1b` | – |
| schnell | `llama3.2:3b`, `phi3` | `openai/gpt-4o-mini`, `google/gemini-flash-1.5` |
| ausgewogen | `llama3.1:8b`, `qwen2.5:7b`, `gemma2:9b` | `mistralai/mistral-small` |
| stark | `qwen2.5:14b` | `openai/gpt-4o`, `meta-llama/llama-3.1-70b-instruct` |
| sehr stark | `llama3.1:70b`, `qwen2.5:32b`, `mixtral:8x7b` | `anthropic/claude-3.5-sonnet` |

### Eigene Prompt-Templates mit eigenen Kategorien

Einstellungen → „Prompt-Templates“: Key, Titel, Prompt, **Provider/Modell** und
**Kategorien** (eine pro Zeile). Im Prompt stehen `{{transcript}}`, `{{title}}`,
`{{date}}`, `{{duration}}`, `{{participants}}`, `{{language}}` und `{{categories}}` zur
Verfügung.

* Mit `{{categories}}` setzt du die Liste selbst in den Prompt ein.
* Ohne Platzhalter hängt Smemo eine verbindliche Abschnittsliste an
  („Verwende genau diese Abschnitte …“).

Beispiel für eine eigene Zusammenfassung mit Kategorien:

```
Fasse das Gespräch auf Deutsch zusammen.
Nutze ausschließlich diese Abschnitte:
{{categories}}

Transkript:
{{transcript}}
```

Kategorien: `Kernaussagen`, `Beschlüsse`, `Risiken`, `Nächste Schritte`

### Modelle direkt im Web laden (nur Admins)

Einstellungen (Admin) → **„Ollama-Modell herunterladen“**: Modellnamen wie
`llama3.2:1b` eingeben und „Herunterladen“ – Smemo lädt es über die Ollama-API
in den lokalen Container (Fortschritt in Prozent, Abbruch/Fehler im Status).
Übersicht der Namen: <https://ollama.com/library>. Nach dem Download steht das
Modell sofort in den Modell-Listen/Auswahlfeldern bereit (Tabellenzeile
„installiert“). Die API dafür: `POST /api/llm/models/pull` und
`GET /api/llm/models/pull` (jeweils nur Admins); Downloads laufen als
Hintergrund-Job, es läuft immer nur einer gleichzeitig.

**Zeitlimit je LLM-Anfrage:** Standard **3600 s (1 Stunde)** – einstellbar in
`config.json` (`ollama_timeout_seconds`). Nach Änderung den `api`-Container neu
starten. (Als Umgebungsvariable `SMEMO_OLLAMA_TIMEOUT_SECONDS` wirkt sie nur,
wenn sie im Container gesetzt ist; der Compose-Stack reicht sie absichtlich
nicht durch, damit `config.json` maßgeblich bleibt.)

**CPU oder GPU:** Die Transkription nutzt `whisper_device` (`cpu`/`cuda`) und
`whisper_compute_type` (`int8` bzw. `float16`). Der Launcher erkennt NVIDIA-GPUs
und empfiehlt passende Werte; das Docker-Setup und `control.py` bieten die Wahl
nur an, wenn eine GPU gefunden wird (Details: smemo-docker README, „Hardware:
CPU oder GPU“). Die Web-Einstellungen zeigen das **effektiv genutzte** Gerät
(inkl. automatischem CPU-Fallback) und ob CUDA im Container verfügbar ist.

## 8. Grenzen des Prototyps

* Live-Transkription arbeitet chunkweise (5 s) und ist eine Vorschau; die finale
  Transkription läuft nach Aufnahmeende über die ganze Datei.
* Sprecherprofile nutzen Cosine-Similarity über sherpa-onnx-Embeddings; Schwellwert
  `SMEMO_SPEAKER_MATCH_THRESHOLD` muss je Mikrofon/Setup kalibriert werden.
* Mix zweier Live-Streams läuft ohne Uhrzeit-Synchronisation (Sample-Drift bei sehr
  langen Sessions möglich) – deshalb ist `split` der Default.
* Ein einzelner Prozess/Worker (SQLite + In-Process-Jobs); horizontale Skalierung ist
  bewusst nicht Teil des Prototyps.

## 9. Troubleshooting

| Symptom | Ursache / Lösung |
|---|---|
| `permission denied` auf `/var/run/docker.sock`, „Backend kann nicht gestartet werden, weil Docker nicht gestartet werden kann …“ | Der Benutzer hat keinen Socket-Zugriff (Gruppe `docker` fehlt, ist in `/etc/group`, greift aber erst nach Neuanmeldung, oder der Socket gehört `root:root` – Snap/Devcontainer/WSL). `./scripts/docker-access.sh check` zeigt die Ursache, `./scripts/docker-access.sh fix` richtet sie ein (nutzt den richtigen Benutzer, auch bei `sudo`) und verifiziert sofort. Danach `./smemo.sh`. Im Launcher: Button **„Docker-Zugriff einrichten“**. |
| „Backend starten“ scheint zu laufen, aber nichts passiert / keine Ausgabe | Der Start dauert bei den ersten Builds einige Minuten; der Launcher meldet jetzt alle 10 s einen Zwischenstand und zeigt bei einem Fehlschlag einen Dialog mit den letzten Protokollzeilen. Endgültige Klarheit gibt `./smemo.sh --start-backend` (Konsole) bzw. `launcher.log` im Projektordner. Ist der `api`-Container beendet, zeigt der Launcher automatisch `docker compose ps` und die letzten 40 Zeilen von `docker compose logs api` (typisch: falsche UID/GID in `.env`, Rechte auf `data/`, kaputtes Image). |
| Container-Log: `RuntimeError: Smemo kann die Datenordner nicht anlegen … Permission denied` (in `create_app` → `ensure_directories`) | Der Container läuft als anderer Benutzer als die Bind-Mounts `./data` / `./models`. Seit dieser Version läuft der `api`-Container mit **deiner** UID/GID: `SMEMO_RUN_UID`/`SMEMO_RUN_GID` in `.env` (setzt `./scripts/pre-install.sh` automatisch) und übernimmt alte Dateien per `chown`. Manuell: `SMEMO_RUN_UID=$(id -u)` und `SMEMO_RUN_GID=$(id -g)` in `.env` eintragen, `sudo chown -R $(id -u):$(id -g) data models`, dann `docker compose up -d --force-recreate`. |
| „Aufnahme-Fenster“ verbindet nicht / startet das Backend nicht | Das Fenster startet das lokale Backend jetzt auch unter Linux/macOS (vorher rief es immer `start.ps1`/PowerShell auf). Jede Zeile des Starts erscheint live im Protokoll, der Grund für einen Fehlschlag im roten Status oben („nicht verbunden – …“) und in `client.log` im Benutzerprofil. Häufigster Grund: kein Docker-Socket-Zugriff → `sudo ./scripts/docker-access.sh fix`. |
| `Unerwarteter Fehler: open() got an unexpected keyword argument 'metadata_errors'` beim Upload | PyAV ≥ 19 hat `metadata_errors` entfernt, faster-whisper 1.2.x übergab es beim Dekodieren von **Dateipfaden**. Ab 0.1.1 übergibt Smemo numpy-Arrays (PyAV-frei) und pinnt `av>=11,<14`. Lösung: `docker compose build api && docker compose up -d` (bzw. lokal `pip install "av>=11,<14" "faster-whisper>=1.0,<1.3"`). |
| `Spracherkennung fehlgeschlagen: …` | Modell fehlt/Download fehlgeschlagen. `models/whisper` prüfen (Bind-Mount), Internet für den ersten Download, `SMEMO_WHISPER_MODEL` kontrollieren. |
| `Ollama … nicht erreichbar` | Ollama-Container läuft nicht oder Modell fehlt: `docker compose ps`, `docker compose exec ollama ollama pull llama3.1:8b`. Status: `/api/system/info`. |
| KI-Auswertung endet nach ~5 Minuten mit „Timeout“ | Das Zeitlimit je LLM-Anfrage wurde gerissen (`ollama_timeout_seconds`, Standard **3600 s = 1 h**). Als Admin im Web unter **Logs** (Navigation) mit Filter *Stufe = WARNING* und Suche `Timeout` steht die genaue Ursache, z. B. `Ollama antwortete nicht innerhalb von 3600 s (Modell …)`. Lösung: kleineres Modell/`num_ctx`, `docker compose logs ollama` prüfen oder das Limit in `config.json` erhöhen („ollama_timeout_seconds“), danach `api`-Container neu starten. |
| `Ollama-Fehler 500: … llama-server process has terminated: signal: killed` | Das Modell wurde vom System beendet – fast immer **zu wenig RAM/VRAM** (OOM-Killer) oder ein zu großer Kontext. Prüfen: `free -h`, `docker stats`, `docker inspect --format '{{.State.OOMKilled}}' <ollama-container>`, `docker compose logs ollama`. Lösung: kleineres Modell (`SMEMO_OLLAMA_MODEL=llama3.2:3b`, ~4 GB), `ollama_num_ctx` in `config.json` z. B. auf `4096`, `OLLAMA_MAX_LOADED_MODELS=1`/`OLLAMA_NUM_PARALLEL=1` für den Ollama-Container setzen, mehr RAM/Swap oder Docker-Desktop-Speicher erhöhen. |
| Remote-Provider „offline“ / blockiert | Ein Remote-Endpunkt ist nur mit `"allow_remote_llm": true` in `config.json` erlaubt (Opt-in, Daten verlassen den Rechner). |
| `HTTP 401` beim Remote-Provider | `SMEMO_REMOTE_LLM_API_KEY` fehlt/ungültig (nur in `.env`). |
| Modell im Dropdown nicht sichtbar | Provider meldet seine Modelle über `/models`; sonst greift der Vorschlags-Katalog. Eigenes Modell einfach ins Feld „Modell“ des Templates eintragen. |
| `Sprechertrennung inaktiv` / ein Sprecher | `scripts/fetch_models.py` noch nicht gelaufen oder `SMEMO_DIARIZATION_ENGINE=none`. Status auf der Einstellungsseite prüfen. |
| Client findet kein Loopback | `python -m smemo_client devices` – auf Windows muss ein Wiedergabegerät aktiv sein (WASAPI-Loopback); sonst `--source mic`. |
| `401 Unauthorized` trotz Anmeldung | Sitzung abgelaufen – neu anmelden (`/login`). Client/CLI zuerst `smemo_client login --username …` ausführen. Konto evtl. nach Fehlversuchen gesperrt (`SMEMO_LOGIN_LOCK_MINUTES`, Standard 10). |
| Setup-Assistent: „Zertifikat fehlgeschlagen“ | Die Erzeugung läuft im Backend-Environment (`.venv`, `cryptography`). Der Dialog zeigt die Ausgabe des Befehls; Abhilfe: `pip install cryptography` im `.venv` (bzw. `./scripts/pre-install.sh` erneut), danach „Zertifikat erzeugen“. Die `.env` ist bereits geschrieben. |
| Setup-Assistent: „Bitte warten, bis der laufende Schritt abgeschlossen ist“ | Zertifikate, Hardware-Erkennung und Datenbanktest laufen im Hintergrund; Status und gesperrte Buttons zeigen den Schritt. Die Zertifikatserzeugung kann bis ~2 Minuten dauern (`python -m app.certificates`), das Fenster bleibt bedienbar. |
| Nach „Alles speichern“ wirkt nichts | `.env`/`config.json` werden beim **Start** des Containers gelesen. Häkchen „Backend danach neu starten“ (Standard) nutzen bzw. Launcher → „Backend neu starten“, sonst `docker compose restart api`. |
| `.env` sieht „zerstört“ aus / Kommentare fehlen | Der Assistent ersetzt nur die betroffenen Schlüssel (Kommentare bleiben) und legt vorher `.env.bak` an. Wurde die Datei extern überschrieben: `cp .env.bak .env`. Fehlende Felder ergänzt `python setup.py` bzw. `.env.example`. |
| „Keine setup.json gefunden“ / Import wirkungslos | `setup.json` liegt im Projektordner und wird nur bei **fehlender** `.env` automatisch geladen – sonst bewusst über „setup.json laden“ (Tab 6). Die Datei enthält Zugangsdaten und ist gitignored. |
| CI/Server ohne Tk oder Docker | `pytest launcher/tests` braucht weder Docker noch Netzwerk; Theme-Tests werden ohne Tkinter/Display automatisch übersprungen (`pytest.importorskip`). Beide Suiten laufen in GitHub Actions (`.github/workflows/ci.yml`). |


## Lizenz

**Proprietär – alle Rechte vorbehalten.** Dieses Projekt darf ohne vorherige
schriftliche Zustimmung des Rechteinhabers weder genutzt noch kopiert,
verändert, verbreitet oder weitergegeben werden. Einzelheiten:
[`LICENSE`](LICENSE).

Anfragen für eine Nutzung oder Lizenzierung richten Sie an den Repository-Eigentümer.

Der Rechteinhaber behält sich vor, **künftige Versionen** unter einer freien
Lizenz (z. B. Apache License 2.0) zu veröffentlichen. Für die vorliegende
Version gilt ausschließlich die proprietäre Lizenz.

