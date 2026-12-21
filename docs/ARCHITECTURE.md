# Architektur

## 1. Überblick

```
┌───────────────────────────── Host (Windows/macOS/Linux) ─────────────────────────────┐
│                                                                                      │
│  Browser  ─────────┐                                                                 │
│                    ├─ HTTP 127.0.0.1:8080 ──►  smemo-api (Docker, FastAPI)           │
│  smemo-client ─────┘                              │            │                      │
│  (nativ, Python)                                  │            └─ HTTP ──► smemo-ollama│
│   Mikrofon/WASAPI-Loopback                        │                        (Docker)   │
│                                                   ▼                                  │
│                                        data/  (Bind-Mount)                           │
│                                        ├─ smemo.sqlite3                              │
│                                        ├─ raw/<session>/*.pcm, upload.<ext>          │
│                                        ├─ work/<session>/*.wav (16 kHz mono)         │
│                                        ├─ exports/, profiles/*.npy, tmp/             │
│                                        └─ …                                          │
│                                        models/ (Volume): whisper/, sherpa/            │
└──────────────────────────────────────────────────────────────────────────────────────┘
```

**Warum diese Aufteilung?**

* Docker gibt reproduzierbare Abhängigkeiten (ffmpeg, Python, ONNX-Runtimes) und
  isoliert das Backend (non-root, read-only FS, `no-new-privileges`).
* **Systemaudio** ist aus Containern nicht erreichbar (Docker Desktop läuft in WSL2
  ohne Audio-Geräte). Also übernimmt ein **nativer Client** Aufnahme und Chunk-Upload.
* Ollama als eigener Container (offizielles Image) auf `127.0.0.1:11434`; das Backend
  spricht intern `http://ollama:11434` (Compose-Netz), nach außen ist nur localhost offen.

Das eigenständige Server-Paket liegt vollständig in `backend/` mit eigenem
Dockerfile, Konfiguration und Modell-Setup-Werkzeugen.

**Compose-Dateien (eine Basis, ein Override):**

| Datei | Zweck |
|---|---|
| `docker-compose.yml` | **Kanonisch** (Launcher + lokale Installation): Bind-Mounts `./data`, `./models`, API nur auf `127.0.0.1:8080`, TLS-Proxy `caddy` auf `127.0.0.1:8443` (LAN über `SMEMO_LAN_BIND=0.0.0.0`) |
| `docker-compose.server.yml` | **Override** für die Appliance-Variante: Named Volumes, Modell-Setup-Job (`--profile setup`), Ollama ohne Host-Port |

```bash
# lokal / Launcher
docker compose up -d --build
# Server-/Appliance-Variante
docker compose -f docker-compose.yml -f docker-compose.server.yml up -d --wait
```

Die frühere zweite Datei `backend/compose.yaml` ist entfallen – ihre Härtung
(`cap_drop: [ALL]`, `init`, `tmpfs`-Limit, `models:ro`, `HF_HUB_*`) ist in die
Basisdatei übernommen, die Appliance-Besonderheiten in den Override.

## 2. Komponenten

| Komponente | Ort | Verantwortung |
|---|---|---|
| API/UI | `backend/app` | REST-API, Server-gerenderte Seiten, Orchestrierung, Storage, Exporte |
| Auth | `backend/app/auth.py` | Benutzerkonten, Argon2id-Hashes, Anmelde-Sitzungen (Cookies/Bearer), CSRF, Rollen |
| Krypto | `backend/app/crypto` | Master-Key, HKDF-KEK, DEK je Benutzer (AES-256-GCM), Feld-Sealing |
| Benutzer-API | `backend/app/api/routes_users.py` | Admin-Verwaltung (anlegen, Rolle, Passwort-Reset, löschen) |
| Pipeline | `backend/app/pipeline` | STT → Diarization → Speaker-Mapping → LLM-Auswertung |
| Engines | `backend/app/engines` | `STTEngine`, `DiarizationEngine`, `SpeakerEmbeddingEngine` + Registry |
| LLM | `backend/app/llm` | `LLMClient`-Protokoll, Ollama + OpenAI-kompatibler Client, Provider-Router, Modell-Katalog, Local-Only-Guard |
| Exporte | `backend/app/exporters` | Markdown/TXT/JSON/SRT, Registry-basiert |
| Prompts | `backend/app/prompts/*.md` | Datei-basierte Templates + DB-Custom-Prompts |
| Client | `client/smemo_client` | Aufnahme-Backends (`soundcard`, `sounddevice`, `file`), Chunk-Upload, CLI |
| Client-Zugang | `client/smemo_client/settings.py`, `onboarding.py` | `recorder.json` im Benutzerprofil (Adresse, Anmelde-Sitzung), Erst-Einrichtung, `Authorization: Bearer` für Benutzerkonten |
| Installer | `installer/` | eigenständige Installation im Benutzerprofil (`install.ps1`, `install.sh`) + Startmenü-Eintrag |
| Daten | `data/` | SQLite + Dateien (klare Trennung Roh/Verarbeitet/Export/Profile) |

## 3. Datenfluss

### A) Datei-Upload

1. `POST /api/sessions` (multipart) → Endungs-Allowlist **und** Magic-Byte-Sniffing,
   Größenlimit, Ablage unter generiertem Namen (`raw/<id>/upload.<ext>`).
2. Dekodierung nach `work/<id>/<track>.wav` (16 kHz mono) mit ffmpeg, Fallback
   `soundfile`/`wave` (Testbetrieb ohne ffmpeg).
3. Session-Status `queued` → Pipeline-Task startet.

### B) Live-Aufnahme (Client)

1. Client: `POST /api/capture/sessions` mit `source=mic|system|mixed|split`.
   Backend legt Session (`status=capturing`) und eine Spur je Quelle an.
2. Client streamt PCM: `POST /api/capture/sessions/{id}/chunks?track=&seq=`
   (int16 LE, mono, 16 kHz, 5-s-Chunks). Das Backend hängt an `raw/<id>/<track>.pcm` an,
   prüft die Sequenznummer (409 bei Lücke/Duplikat) und berechnet die Dauer.
3. Optional `live=true`: jeder Chunk wird zusätzlich als Vorschau transkribiert
   (`segments.is_partial=1`), damit die UI mitschreibt.
4. `POST .../finish` → Status `queued`, Pipeline baut aus den PCM-Dateien WAVs und startet
   die vollständige Verarbeitung (Vorschau-Segmente werden ersetzt).

### C) Pipeline (pro Session)

```
preparing (3 %) → transcribing (8–68 %) → Sprache (69 %) → diarizing (…) → speichern (92 %) → completed (100 %)
                │              │
                │              ├── Sprechertrennung startet PARALLEL zur STT (eigener Prozess),
                │              │   Ergebnisse werden vor dem Mapping eingesammelt
                │              ├── Cluster-Gruppierung + Glättung, Profil-Abgleich
                │              └── Segmente mit Sprecher-Label speichern
                └── STT je Spur (Mikrofon-Spur = „Ich“); Fortschritt aus Whisper-Zeitstempeln
```

Optimierungen (Phase „lokal schlank“):

* **Sprechertrennung ∥ Transkription:** `diarize_async` (nicht-blockierendes Future)
  startet die Diarization schon während der STT; getrennte Spuren laufen im
  `ProcessPoolExecutor` (2 Worker) parallel.
* **Kein Audio-Doppel-Dekodieren:** 16-kHz-Samples werden je Lauf einmal geladen und
  für Diarization, Abschnitts-Spracherkennung und Embeddings wiederverwendet.
* **Sprache:** Ist die Sprache fest gesetzt, entfällt jede Audio-Erkennung. Im
  automatischen Einsprach-Modus liefert Whisper die Sprache ohnehin (`info.language`);
  im mehrsprachigen Modus wird je Abschnitt erkannt (siehe Abschnitt 5).
* **Fortschritt:** `diarizing` hat keine echte Prozentzahl und nutzt daher den
  animierten (indeterminate) Balken.

Fehler werden als `status=failed` + `error` + Event gespeichert (kein stiller Abbruch).
Beim Start markiert das Backend unterbrochene Jobs als `failed` (keine Zombie-Sessions).

**Admin-Warteschlange:** Das Betriebs-Dashboard (`/dashboard`, nur Admins) zeigt unter
`GET /api/system/queue` alle serverweit laufenden/wartenden Aufträge mit Status,
Typ, Priorität, Position, Fortschritt, Besitzer und Laufzeit – **Transkriptionen
und KI-Auswertungen** (inkl. Chat) gemeinsam. Ab Verarbeitungsstart
(`sessions.started_at` bzw. `analyses.started_at`) zählt die **Laufzeit** live
mit; wartende Aufträge zeigen die Wartezeit ab dem Einreihen. Ohne Fortschritt
über `QUEUE_STUCK_SECONDS` (15 min) gilt ein Auftrag als „hängt möglicherweise“.

Die Reihenfolge steuert ein zentraler Scheduler (`pipeline/scheduler.py`) mit
zwei Spuren: `cpu` (Transkription) und `llm` (Auswertung, Chat). Priorität 1
(hoch) … 3 (niedrig, Standard 2); interaktive Aufträge starten mit 1 und
überholen wartende Transkriptionen. **Aging** hebt wartende Aufträge nach
`queue_aging_seconds` automatisch eine Stufe (gegen Starvation). Läuft eine
LLM-Aufgabe, wird die parallel laufende CPU-Aufgabe **gedrosselt** statt
abgebrochen (`PipelineWorker.set_throttled`). Admins können die Warteschlange
per `POST /api/system/queue/pause|resume` anhalten, die Priorität
(`POST /api/system/queue/{kind}/{id}/priority`, 1–3) und die Position innerhalb
der Stufe (`.../move`) ändern. `POST /api/system/queue/{id}/cancel` bricht eine
Aufnahme ab (`status=failed`, Grund „Vom Administrator abgebrochen.“),
`DELETE /api/system/queue/{id}` bricht ab und löscht die Aufnahme; für
Auswertungen analog `.../queue/analysis/{id}/cancel` bzw. `DELETE`. Die Liste
zeigt bewusst nur Metadaten – fremde Titel/Inhalte werden nicht entschlüsselt.

### D) LLM-Auswertung

`POST /api/sessions/{id}/analyses {template_key, provider?, model?}` → Provider/Modell
werden aufgelöst (explizite Auswahl > Template-Vorgabe > Standard-Provider), der Prompt
aus dem Template gebaut (`{{transcript}}`, `{{title}}`, `{{date}}`, `{{duration}}`,
`{{participants}}`, `{{language}}`, `{{categories}}`) und über den **LLM-Router** an
Ollama (`/api/chat`) oder einen OpenAI-kompatiblen Endpunkt (`/chat/completions`,
z. B. OpenRouter) geschickt. Ergebnis + Provider + Modell landen in `analyses`.

Jede Auswertung lässt sich als **PDF**, **DOCX** (OOXML, Word-kompatibel) sowie
Markdown/Klartext herunterladen:
`GET /api/sessions/{id}/analyses/{analysis_id}/export?format=pdf|docx|markdown|text`.
Die komplette Aufnahme (Kopf + Transkript + Auswertungen) gibt es zusätzlich als PDF,
Markdown, TXT, JSON und SRT:
`GET /api/sessions/{id}/export?format=pdf|markdown|text|json|srt`.
Erzeugt wird das in `exporters/documents.py` (PDF) bzw. `exporters/formats.py` ohne
Zusatzbibliotheken (PDF mit Helvetica/WinAnsi, DOCX als ZIP mit OOXML-Teilen).

Der Router (`llm/router.py`) kennt Provider-Typen (`ollama`, `openai`, `mock`), liefert
je Provider eine Modellliste mit Stärke-Einordnung (`llm/catalog.py`) und erzwingt den
Local-Only-Guard: Remote-URLs nur mit `SMEMO_ALLOW_REMOTE_LLM=true`.

Zusätzlich lässt sich beim Upload **je Aufnahme** eine **Auswertungs-Vorlage**
(`sessions.analyze_template`, leer = keine) wählen; ist sie gesetzt, läuft die
Auswertung nach der Verarbeitung automatisch (`runner._run`). Eine globale
Auto-Vorlage (`auto_analyze_template`) gibt es nicht mehr.

Die KI schlägt ausserdem aus dem Inhalt einen **Titel** vor
(`sessions.suggested_title`, im Web unter dem Titel mit „Übernehmen/Ablehnen“,
`POST /api/sessions/{id}/title-suggestion/accept|reject`). Der Vorschlag setzt
nichts automatisch; ein manuelles Umbenennen verwirft ihn.

### E) Chat (Web)

Freie Unterhaltungen (`/chat`) laufen über `POST /api/chats/{id}/messages/stream`
(Server-Sent-Events). Die Antwort wird als **Hintergrund-Auftrag** erzeugt
(`pipeline/chat_jobs.py`) und ist damit vom HTTP-Request entkoppelt: Ein
Seitenwechsel des Browsers bricht die Antwort **nicht** mehr ab – der LLM-Aufruf
läuft in der zentralen Warteschlange (Spur `llm`, Priorität 1) weiter. Der
Streaming-Endpunkt *abonniert* den Auftrag nur noch (Nachspielen + live).

Während der Auftrag läuft, liefert `GET /api/chats/{id}` eine noch nicht
gespeicherte Assistenten-Nachricht (`status=streaming`); der Client zeigt „denkt
nach …“ bzw. den Teiltext. `GET /api/chats/{id}/messages/stream` verbindet sich
neu (zuerst ein `snapshot`, danach die neuen Deltas bis `done`/`error`). So sieht
man beim Zurückkommen den laufenden Stand oder das fertige Ergebnis. Hängende
`streaming`-Nachrichten ohne Auftrag (z. B. nach Serverneustart) werden als
`failed` markiert.

## 4. Sprechererkennung (Diarization + Mapping)

1. **Segmentierung** mit `pyannote-segmentation-3.0` (sherpa-onnx, ONNX, öffentlich).
2. **Clustering** über `3dspeaker`-ERes2Net-Embeddings (`FastClusteringConfig`).
   Die erwartete Sprecherzahl kommt aus der Session (`sessions.speaker_count`,
   0 = automatisch). Ist sie gesetzt, wird `num_clusters` fest vorgegeben; bei
   getrennten Spuren (Mikrofon + System) zählt die Mikrofon-Spur als „Ich“ und wird
   abgezogen. Pro Clusterzahl wird eine Pipeline-Instanz gecacht.
3. **Gruppierung** (`pipeline/speaker_groups.py`): Cluster mit Cosine-Ähnlichkeit
   ≥ `speaker_merge_threshold` (config.json) werden zu **einer Person** zusammengeführt –
   auch über Spuren hinweg (z. B. gleiche Stimme in mehreren Abschnitten).
   Die Mikrofon-Spur wird nie mit Remote-Spuren verschmolzen.
4. **Glättung**: Cluster unter `SMEMO_MIN_SPEAKER_SEGMENT_MS` (Räuspern, einzelnes Wort)
   werden dem zeitlich nächsten Sprecher derselben Spur zugeordnet. Gibt es in der
   Spur keinen Vergleichssprecher, bleibt alles unverändert (kein Audio geht verloren).
5. **Mapping auf Transkript**: Segment ↔ Turn mit maximaler zeitlicher Überlappung
   (`pipeline/speakers.py`). Optional **wort-genau**: Mit
   `speaker_word_alignment` (`auto` | `always` | `never`, Default `auto`) liefert
   die Transkription Wort-Zeitstempel; `assign_segments_by_words` ordnet dann jedes
   Wort dem Turn mit dem größten Overlap zu und zerlegt ein Segment an
   Sprecherwechseln. `auto` nutzt das nur bis
   `speaker_word_alignment_max_minutes` (Default 30) – Wort-Zeitstempel kosten
   ~15–30 % STT-Zeit und greifen nur bei diarisierten Spuren mit verfügbarem Modell.
6. **Voice-Profile**: Das gemittelte Gruppen-Embedding wird gegen gespeicherte Profile
   geprüft (Cosine, `SMEMO_SPEAKER_MATCH_THRESHOLD`); Treffer → Name statt „Sprecher N“.
7. **Manuelle Korrektur** (persistiert):
   * `PATCH /api/sessions/{id}/speakers/{cluster_id}` → Name vergeben, optional
     `remember=true` (legt/aktualisiert ein Stimmprofil an)
   * `PATCH /api/sessions/{id}/segments/{segment_id}` → einzelnen Abschnitt einer
     anderen Person zuordnen
   * `POST /api/sessions/{id}/speakers/merge` → zwei Sprecher zu einer Person machen
8. **KI-Sprecher-Nachbearbeitung** (`stt_postprocess_speakers`, Standard **an**, pro
   Aufnahme abwählbar; eigener Durchlauf nach
   der Sprecher-Erkennung): ein LLM (`stt_postprocess_model`/`-provider`, leer =
   Standard) liest das nummerierte, gelabelte Transkript und liefert JSON mit Namen,
   Rollen, zusammengehörigen Stimmen und offensichtlich falsch zugeordneten
   Abschnitten (`reassign`). Vorschläge ab `stt_postprocess_min_confidence` (Prozent)
   werden automatisch übernommen (`update_cluster` / `merge_clusters` /
   `update_segment_speaker`), unsichere als Vorschlag gespeichert
   (`speaker_clusters.suggested_label`/`suggested_role`, `speaker_merge_suggestions`,
   `segment_speaker_suggestions`) und im Web angezeigt. Die Text-Korrektur
   (`stt_postprocess`) bleibt ein separater Durchlauf davor.

### Varianten (schnell vs. wort-genau)

Segmente tragen eine `variant` (`fast` | `word`); die Session merkt sich in
`sessions.active_variant`, welche angezeigt wird. So bleibt ein älteres Ergebnis
erhalten und ist ohne Neurechnung umschaltbar (`PATCH /api/sessions/{id}` mit
`active_variant`).

* `POST /api/sessions/{id}/reprocess` – voller Lauf **inkl. STT**. Ist nur die
  Sprecherzahl geändert (Sprache gleich), wird das Transkript wiederverwendet und
  STT übersprungen.
* `POST /api/sessions/{id}/rediarize` – Sprecher **ohne STT** neu berechnen
  (gespeichertes Transkript wird wiederverwendet). `word_alignment=true` erzwingt
  einmalig die wort-genaue Variante (mit Wort-Zeitstempeln) und behält die alte.

Für die Knopf-Logik speichert die Session die zuletzt verarbeiteten Einstellungen
(`processed_language`, `processed_language_mode`, `processed_speaker_count`).

### Sprach-Auswahl (fest / automatisch einsprachig / automatisch mehrsprachig)

Die Sprachauswahl hat drei Gruppen:

1. **Feste Sprache** (alle Codes aus `languages.LANGUAGE_LABELS`) → `sessions.language`
   wird gesetzt; es läuft **keine** Audio-Erkennung.
2. **Automatisch erkennen – einsprachig** (`language=""`, `language_mode='single'`):
   Whisper erkennt die Sprache beim Transkribieren ohnehin und meldet sie über
   `transcribe(..., on_language=...)` (`info.language`). Die erkannte Sprache wird
   gesetzt – als hätte der Nutzer sie gewählt. Fehlt der Rückruf, dient
   `detect_languages` als Fallback.
3. **Automatisch erkennen – mehrsprachig** (`language=""`, `language_mode='multi'`):
   Für **jeden Abschnitt** wird die Sprache erkannt (`detect_language` auf dem
   Audioausschnitt) und in `segments.language` gespeichert; die UI zeigt sie je Zeile.
   Das ist deutlich langsamer und wird nach `language_multilingual_max_minutes`
   (Default **180** = 3 h) abgebrochen; restliche Abschnitte fallen auf die dominante
   Sprache zurück (Event mit Hinweis).

In Web und Mobile weist beim Wählen einer Auto-Variante ein Dialog darauf hin, dass
eine feste Sprache schneller ist, und bietet die direkte Sprachwahl an.

`POST /api/sessions` und `POST /api/uploads` nehmen dafür `language` **und**
`language_mode` entgegen; `POST /api/sessions/{id}/reprocess` akzeptiert zusätzlich
`language_mode` (Wechsel des Modus löst einen vollen Lauf aus).

Alle Änderungen liegen in SQLite (Cluster-Zeilen je Spur, Segmente, Profile) und sind
beim erneuten Öffnen der Session unverändert vorhanden.

Wiedergabe: `GET /api/sessions/{id}/audio` liefert ohne `track` einen **Mixdown**
aller Spuren (`work/<id>/mix.wav`, bei Bedarf neu gebaut), mit `track=mix` dasselbe
und mit `track=<track_id>` eine einzelne Spur. Aufgenommene Spuren starten
gleichzeitig, daher ist die Addition sampleweise zulässig; bei Übersteuerung wird auf
99 % Pegel skaliert.

Ohne Modelle (`diarization_engine` = `none` in `config.json`) oder bei nicht-sprachlichem Audio
liefert die Pipeline weiterhin ein Transkript mit einem Sammel-Sprecher.

## 5. Erweiterungspunkte

| Erweiterung | Vorgehen |
|---|---|
| Neue STT-Engine | `engines/stt_*.py` mit `STTEngine`-Protokoll + Alias in `engines/__init__.py` |
| Neue Diarization | `engines/diar_*.py` + Alias; Fallback `none` bleibt verfügbar |
| Neues LLM-Backend | `llm/<name>.py` mit `LLMClient` + Eintrag in `llm.LLM_ALIASES` |
| Neues Exportformat | Funktion in `exporters/formats.py` + Eintrag in `EXPORTERS`/`FORMATS` |
| Neuer Prompt | `backend/app/prompts/<name>.md` (Datei) oder UI (DB) |
| Neue Audioquelle | Client-Backend in `capture/` implementieren + `BACKENDS`-Eintrag |

## 6. Technische Entscheidungen

* **SQLite statt Server-DB**: Einzelplatz, ACID, keine Installation; WAL-Modus erlaubt
  parallele Reads während der Pipeline-Schreibvorgänge.
* **Kein Frontend-Build**: Jinja2 + Vanilla-JS; kein Node im Backend-Image nötig,
  CSP-freundlich (keine Inline-Skripte/-Styles).
* **16 kHz mono float32** als internes Format: kleinster gemeinsamer Nenner von
  faster-whisper und sherpa-onnx.
* **Ein Worker**: Pipeline läuft serialisiert (ein `asyncio.Lock`), damit CPU-Modelle
  nicht parallel um Kerne konkurrieren. Horizontale Skalierung ist bewusst nicht Teil
  des Prototyps.
* **Eigener Arbeits-Thread für die Verarbeitung** (`pipeline/worker.py`): STT,
  Diarization und Live-Vorschau laufen in genau einem langlebigen Thread statt im
  Event-Loop bzw. im Default-Pool von `asyncio.to_thread`. Dieser Thread bekommt
  `pipeline_cpu_cores_reserved` Kerne **nicht** (CPU-Affinität, respektiert Cgroups)
  und läuft mit niedriger Priorität (Windows `THREAD_PRIORITY_BELOW_NORMAL` bzw.
  `nice` unter Linux). Zusätzlich begrenzt `whisper_cpu_threads` (Default:
  automatisch) die CTranslate2-Threads. Dadurch bleibt die Web-UI auch während einer
  langen Transkription erreichbar, statt auf allen Kernen zu verhungern.
* **PCM-Chunks statt WAV-Uploads** im Live-Betrieb: kein Container-Header-Handling,
  einfache Sequenzprüfung, jederzeit lokal rekonstruierbar.
* **numpy-Array statt Dateipfad an faster-whisper**: faster-whisper dekodiert Pfade
  intern mit PyAV; PyAV ≥ 19 hat den Parameter `metadata_errors` entfernt, den
  faster-whisper 1.2.x noch übergibt (`TypeError: open() got an unexpected keyword
  argument 'metadata_errors'`). Deshalb dekodiert Smemo selbst zu 16 kHz mono und
  übergibt ein `float32`-Array – PyAV ist damit nicht im Hot-Path. Zusätzlich ist
  `av>=11,<14` gepinnt (siehe `backend/requirements.txt`).

