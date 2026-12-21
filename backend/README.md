# Smemo-Server mit Docker Compose

Dieser Ordner ist ein eigenständiges Server-Paket. Du kannst **nur `backend/`**
auf einen anderen Rechner kopieren und dort bauen und starten. Benötigt werden
Docker Engine bzw. Docker Desktop und Docker Compose; Python, Node, Expo und der
Aufnahme-Client werden auf dem Server-Host nicht benötigt.

## Erster Start

```sh
cd backend
cp .env.example .env
```

In `.env` das Startpasswort für das Admin-Konto setzen
(`SMEMO_ADMIN_INITIAL_PASSWORD`); ein geeigneter Zufallswert kommt z. B. aus
`openssl rand -hex 32`. Die Datei nicht versionieren. Ist kein Startpasswort
gesetzt, erzeugt der Server beim ersten Start ein zufälliges und legt es in
`data/initial-admin-password.txt` (0600) ab.

Modelle einmalig einrichten und anschließend den Server starten:

```sh
docker compose --profile setup run --rm --build models
docker compose up -d --build --wait
```

Der erste Befehl lädt Whisper small mit Integritätsprüfung, die Sprecher-Modelle
und das in `config.json` gewählte Ollama-Modell (standardmäßig `llama3.1:8b`).
Der erste Download benötigt Internet und mehrere GB Speicher. Vorhandene Modelle
werden wiederverwendet. Normale Starts laden keine Modelle aus dem Internet;
Whisper arbeitet mit dem lokalen Modellpfad und `HF_HUB_OFFLINE=1`.

**Hardware-Empfehlungen (RAM / VRAM / CPU):** Welche Modelle für welche Hardware
(low / medium / high) empfohlen sind, steht im Haupt-README unter
„Hardware-Stufen und empfohlene Modelle“. Die Web-Einstellungen erkennen die
Hardware automatisch, zeigen die passende Stufe und können die empfohlenen
Aufgaben-Modelle mit einem Klick übernehmen.

Die Weboberfläche und API liegen auf **http://127.0.0.1:8080**. In der
Weboberfläche mit Benutzer `admin` und dem in `.env` gesetzten Startpasswort
anmelden. Das Startpasswort gilt nur für eine neue, leere Datenbank.
Es wird nicht in Container-Logs ausgegeben.

## Aufteilung und Isolation

| Bestandteil | Inhalt |
| --- | --- |
| `Dockerfile` | Nur FastAPI-Server, Weboberfläche, ffmpeg und Python-Abhängigkeiten |
| `compose.yaml` | API-Container, interner Ollama-Dienst und optionaler Modell-Setup-Job |
| `config.json` | Modell-, Sprach-, Sprecher-, KI- und Limit-Einstellungen |
| `.env` | Port, Bind-Adresse, Betriebsflags und Zugangsdaten |
| Volume `data` | SQLite, Aufnahmen, Exporte, Profile und Verschlüsselungsschlüssel |
| Volume `models` | Whisper und Sprecher-Modelle; im API-Container nur lesbar |
| Volume `ollama-models` | Lokaler Ollama-Modellcache |

Die API läuft als Benutzer **10001:10001**, mit schreibgeschütztem Root-Dateisystem,
temporärem `/tmp`, ohne zusätzliche Linux-Capabilities und mit
`no-new-privileges`. Das Build-Context enthält ausschließlich Server-Dateien.
App, Client, Tests, Secrets und Laufzeitdaten gelangen nicht ins Image.

Ollama hat keinen veröffentlichten Host-Port. Die API spricht im privaten
Compose-Netz über `http://ollama:11434` mit ihm. Es gibt keine fest vergebenen
Container-Namen; ein anderer Compose-Projektname und Port ermöglichen parallele
Installationen.

Bei parallelem Betrieb mit der bestehenden Installation einen anderen
`SMEMO_PORT` wählen, zum Beispiel `8082`.

## Betrieb

```sh
docker compose ps
docker compose logs --tail 100 api
docker compose restart api
docker compose up -d --build --wait   # Code aktualisieren und neu bauen
docker compose down                 # Container stoppen; Volumes bleiben erhalten
```

Änderungen an `config.json` werden nach einem API-Neustart wirksam. Der enthaltene
Setup-Job installiert Whisper small nach `/models/whisper/small`. Für andere
Whisper-Modelle den gewünschten lokalen Modellordner ins `models`-Volume legen
und `whisper_model` in `config.json` entsprechend ändern.

Bei einem Umzug oder Backup das komplette `data`-Volume einschließlich
`keys/master.key` sichern. Das Lösen der Container mit `down` behält die Daten;
`down -v` löscht die Volumes ausdrücklich.

Für Zugriff von einem anderen Rechner `SMEMO_BIND_ADDRESS` und `SMEMO_PORT` in
`.env` setzen. Für eine dauerhafte Bereitstellung einen HTTPS-Reverse-Proxy vor
die API schalten. `127.0.0.1` auf einem Smartphone bezeichnet das Smartphone;
die App benötigt die erreichbare Adresse des Server-Rechners.

## Bestehende Projekt-Installation

Das `docker-compose.yml` im Projektstamm bleibt der Einstieg für Launcher und
bestehende Bind-Mount-Installationen mit `data/`, `models/` und `config.json` im
Hauptordner. Es baut dasselbe Server-Dockerfile mit `backend/` als Build-Context.
Auch `scripts/podman.sh` nutzt dieses Dockerfile. Bestehende Daten werden durch
das neue, eigenständige Compose-Paket nicht automatisch in dessen neue Volumes
verschoben.
