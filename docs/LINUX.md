# Linux / Fedora mit rootless Podman

Dieser Weg ergänzt das vorhandene Docker-Setup. Er verwendet das vorhandene
Server-Dockerfile unter `backend/`, isolierte Container und die Benutzerrechte des angemeldeten Linux-Nutzers.
Der vorhandene Python-Tk-Launcher erwartet Docker. Verwende für dieses Setup die
folgenden Skripte oder die installierten Smemo-Menüeinträge.

## Start und Bedienung

```bash
./scripts/podman.sh open      # Backend/LLM starten und Browser öffnen
./scripts/record-linux.sh     # Backend starten und natives Aufnahmefenster öffnen
./scripts/podman.sh status
./scripts/podman.sh stop
./scripts/podman.sh restart
./scripts/podman.sh logs
../smemo-mobile/scripts/android-emulator.sh # Android-Emulator und installierte App starten
```

Die Weboberfläche liegt auf http://127.0.0.1:8080. Die Anmeldung erfolgt
ausschließlich mit einem Benutzerkonto (Benutzername und Passwort, optional
Zwei-Faktor-Authentifizierung); die Benutzerverwaltung ist in der Projekt-README
beschrieben. Die Datei `.env` wird beim ersten Start angelegt und hat Dateirechte
0600. Die mobile App und der Aufnahme-Client melden sich ebenfalls mit einem
Benutzerkonto an – einen gemeinsamen API-Token gibt es nicht mehr.
Es wurde kein automatischer Start beim Anmelden eingerichtet.

## Einrichtung auf einem weiteren Linux-Rechner

Voraussetzungen: Podman, Python 3.10+, Tkinter/PulseAudio bzw. PipeWire für die
native Aufnahme; Node.js und npm für die mobile App-Entwicklung. Auf Fedora sind
die Systempakete typischerweise `podman python3 python3-tkinter nodejs npm`.
ffmpeg ist im Backend-Container enthalten.

```bash
./scripts/podman.sh build
./scripts/podman.sh start
./scripts/podman.sh models
python3 -m venv .venv-client
.venv-client/bin/python -m pip install -e '../smemo-client/client[mic]'
# Mobile-App liegt im Repo smemo-mobile:
( cd ../smemo-mobile && npm ci )
```

Download benötigt Internet und mehrere GB Speicher. Whisper wird unter
`models/whisper/small` abgelegt; das Download-Skript prüft den SHA256-Wert der
Modellgewichte. Die Laufzeit setzt `HF_HUB_OFFLINE=1` und nutzt den lokalen Pfad.
Die CPU-Verarbeitung und Ollama sind auf jeweils acht CPU-Kerne begrenzt.
Das Standardmodell für die KI-Auswertung bleibt `llama3.1:8b`.

## Android-Emulator auf diesem Rechner

Die Android-Werkzeuge liegen unter `~/Android/Sdk`, das dafür verwendete JDK 21
unter `~/Android/jdk-21`. Das virtuelle Gerät heisst `small_phone`, verwendet
Android 16.1 (API 36.1, x86_64) und läuft mit KVM, vier CPU-Kernen und 2 GB RAM.
Es benötigt keinen angemeldeten Google-Account.

Für diesen Fedora-Rechner verwendet der Startweg den Software-Renderer `swangle`
mit ausgeschaltetem Vulkan sowie `setarch x86_64 -R` für den Emulatorprozess.
Systemweite Speicherschutz-Einstellungen werden dabei nicht verändert.
Die zuvor getesteten Grafikmodi `host` und `swiftshader` sind hier abgestürzt.
Der Audioeingang ist über PulseAudio/PipeWire (`-audio pa -allow-host-audio`) und
`avd hostmicon` aktiviert; die Kameras bleiben ausgeschaltet. Das Gerät `medium_phone` bleibt
als weitere, unbenutzte AVD-Konfiguration erhalten.

Native Builds nutzen `scripts/android-build.gradle`, um die parallelen C++-
Compiler zu begrenzen. So belegt ein erster Build nicht alle verfügbaren Kerne.

```bash
../smemo-mobile/scripts/android-emulator.sh          # vorhandenen Debug-Build installieren/starten
../smemo-mobile/scripts/android-emulator.sh --build  # native Konfiguration/Debug-Build neu erzeugen
```

Das Startskript verbindet Port 8080 (Backend) und 8081 (Metro) per ADB mit dem
Emulator. In der mobilen App kann deshalb `http://127.0.0.1:8080` verwendet werden.
In der Verbindungsansicht meldet sich die App mit einem Benutzerkonto an; die
Anmelde-Sitzung wird in SecureStore gespeichert und ist nicht Bestandteil des APKs
oder des JavaScript-Bundles.

Die lokale Mikrofonquelle steht in der nicht versionierten `.env.android`:

```dotenv
SMEMO_EMULATOR_MIC_SOURCE=<Name aus pactl list short sources>
```

Auf diesem Rechner ist das Logitech-PRO-X-2-Headset ausgewählt. Diese Einstellung
gilt nur für den Emulator; die Standardquelle anderer Anwendungen bleibt bestehen.
Nach einer Änderung den Emulator beenden und mit dem Startskript erneut öffnen.
Die App fragt beim ersten Aufnahmestart nach der Android-Mikrofonberechtigung.

Ein vollständiger Mikrofontest wurde durchgeführt: Eine bekannte Sprachprobe wurde
über einen temporären virtuellen Mikrofoneingang in der App als 21 Sekunden lange
AAC/M4A-Datei aufgenommen, über die App hochgeladen und im Backend mit Whisper in
vier Textabschnitte transkribiert. Anschliessend wurde wieder das Headset ausgewählt
und die temporäre Audioquelle entfernt.

Für eigene Android-Befehle zuerst die Projekt-Umgebung laden:

```bash
source scripts/android-env.sh
adb devices -l
```

Emulator und Entwicklungsserver laufen als Benutzer-Dienste. Sie starten nicht
automatisch beim Anmelden. Stoppen:

```bash
systemctl --user stop smemo-android-emulator
systemctl --user stop smemo-mobile-dev
```

| Bestandteil | Ort |
| --- | --- |
| API-Container | `smemo-api`, Port 8080 nur auf Loopback |
| LLM-Container | `smemo-ollama`, Port 11434 nur auf Loopback |
| Audio, Datenbank, Exporte | `data/` im Projekt |
| Whisper und Sprecher-Modelle | `models/` im Projekt |
| Ollama-Modell | Podman-Volume `smemo-ollama-models` |
| Einstellungen | `config.json` |
| Secrets | `.env` |
| Aufnahme-Client | `.venv-client/` |

Nach Backend-Codeänderungen das Image neu bauen und den API-Container neu erzeugen.
Zuerst laufende Aufnahmen und Verarbeitungen beenden:

```bash
./scripts/podman.sh build
podman stop smemo-api
podman rm smemo-api
./scripts/podman.sh start
```

Daten und Modelle bleiben dabei bestehen. Wird der Projektordner verschoben,
muss der API-Container wegen seiner absoluten Volume-Pfade ebenfalls neu erzeugt
und der Python-Client am neuen Ort erneut installiert werden.

## Telefon im WLAN anbinden

Das Standard-Setup veröffentlicht die API ausschliesslich auf Loopback. Für ein
Android-Gerät per USB ist die Portweiterleitung in der App-Anleitung (README.md im Repo `smemo-mobile`)
der einfachste Weg.

Für Geräte im lokalen Netz kann ein Reverse Proxy die Loopback-API bereitstellen.
Beispiel mit einem bereits installierten Caddy:

```bash
caddy reverse-proxy --from http://<LAN-IP-des-Rechners>:8082 --to http://127.0.0.1:8080
```

Port 8082 muss für das vertrauenswürdige Netz erreichbar sein. In der App diese
LAN-URL eingeben und mit einem Benutzerkonto anmelden; hierfür einen
Development-/Preview-Build verwenden.
Es wurden keine Firewall-Regeln verändert und kein Netzwerkproxy eingerichtet.
Für dauerhafte Nutzung einen HTTPS-Reverse-Proxy mit einem auf dem Telefon
vertrauenswürdigen Zertifikat verwenden. Ollama selbst bleibt intern.
