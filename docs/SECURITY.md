# Security & Datenschutz

Smemo ist als **Local-First**-Anwendung gebaut: Es gibt keinen Cloud-Zwang, keine
Telemetrie und keine externen API-Aufrufe zur Laufzeit.

## 1. Netzwerk

| Aspekt | Umsetzung |
|---|---|
| Standard-Bindung | `SMEMO_HOST=127.0.0.1`, Compose mappt `127.0.0.1:8080:8080` und `127.0.0.1:11434:11434` |
| Container-intern | `0.0.0.0` **nur** innerhalb des Compose-Netzes; nach außen begrenzt das Port-Mapping auf Loopback |
| CORS | nicht aktiviert (keine `Access-Control-Allow-*`-Header) – Browser-Zugriff nur same-origin |
| API-Docs | standardmäßig aus (`SMEMO_ENABLE_DOCS=false`) |
| Remote-Zugriff | nur über den **TLS-Proxy** (`caddy`, `SMEMO_LAN_BIND=0.0.0.0` + Zertifikat). Die API selbst bleibt auf Loopback gebunden. |
| Host-Prüfung | `TrustedHostMiddleware` erlaubt nur Loopback und `SMEMO_PUBLIC_ORIGIN`/`SMEMO_ALLOWED_HOSTS` |
| Cross-Origin | schreibende Requests mit fremdem `Origin` werden mit `403` abgelehnt (CORS bleibt aus) |

### 1a. LAN-Betrieb mit TLS

1. Launcher → **Setup-Assistent** → „LAN mit TLS“ wählen, Hostname (z. B. `smemo.lan`),
   optional IP-Adressen, Port (Standard `8443`).
2. Der Assistent schreibt `SMEMO_LAN_BIND=0.0.0.0`, `SMEMO_PUBLIC_ORIGIN`,
   `SMEMO_ALLOWED_HOSTS`, `SMEMO_COOKIE_SECURE=always` und `SMEMO_HSTS_SECONDS` in
   die `.env` und erzeugt **lokale CA + Server-Zertifikat** (`certs/`):
   `smemo-ca.crt` (PEM), `smemo-ca.cer` (DER), `server.crt`/`server.key` (für Caddy),
   `smemo-server.pfx` (PKCS#12) sowie `certs/INSTALL.txt` mit Anleitung für
   Windows, Linux, macOS, Android und iOS.
3. Backend neu starten. Caddy terminiert TLS (`./certs` read-only eingebunden) und
   reicht `X-Forwarded-Proto: https` weiter; uvicorn läuft mit `--proxy-headers`,
   damit `Secure`-Cookies und HSTS korrekt greifen.
4. **Die CA muss auf den Geräten installiert werden** – sonst zeigt der Browser eine
   Zertifikatswarnung. Ohne TLS niemals `SMEMO_LAN_BIND=0.0.0.0` setzen.

## 2. Authentifizierung

Es gibt **keinen gemeinsamen Zugangs-/API-Token** mehr – Zugriff gibt es
ausschließlich über ein Benutzerkonto (Benutzername + Passwort, optional 2FA).
Seiten leiten ohne gültige Sitzung auf `/login?next=…` um (Mehrbenutzer-Betrieb),
API-Routen antworten mit `401`. Ohne Benutzerkonten (`SMEMO_MULTI_USER=false`,
nur lokale Entwicklung/Tests) ist der Zugang offen.

**Betriebsart** (`SMEMO_MULTI_USER`, Standard `true`):

* **Benutzerkonten:** Anmeldung mit Benutzername + Passwort.
  * Passwörter als **Argon2id**-Hash (`m=64 MiB, t=3, p=2`, PHC-String) – nie
    verschlüsselt, nie im Klartext, nie im Log.
  * Anmelde-Sitzung = zufälliges Token; in der DB liegt nur sein **SHA-256-Hash**
    (`auth_sessions`). Transport als **HttpOnly-Cookie** (Browser, `SameSite=Strict`)
    oder `Authorization: Bearer` (App/CLI).
  * **CSRF**: Für Cookie-Anmeldungen verlangen schreibende Anfragen zusätzlich den
    Header `X-CSRF-Token` (Double-Submit, Wert im lesbaren `smemo_csrf`-Cookie).
  * **Kontosperre** nach `SMEMO_LOGIN_MAX_FAILED_ATTEMPTS` Fehlversuchen (Standard 5)
    für `SMEMO_LOGIN_LOCK_MINUTES` Minuten (Standard 10); konstante Antwortzeit bei
    unbekanntem Benutzernamen, Audit-/Login-Zeitstempel in der DB.
  * **Rollen**: `admin` (verwaltet Benutzer: anlegen, Passwort/2FA zurücksetzen,
    deaktivieren, löschen) und `user`. **Beide sehen ausschließlich eigene
    Sessions/Chats/Profile/Dateien**, serverseitig erzwungen – Admins haben
    **keinen** Zugriff auf fremde Inhalte.
  * Beim ersten Start wird `admin` angelegt. Das Startpasswort kommt aus
    `SMEMO_ADMIN_INITIAL_PASSWORD`; ist nichts gesetzt, wird ein **zufälliges**
    Passwort erzeugt und in `<data>/initial-admin-password.txt` (0600) abgelegt
    (der Pfad, nie das Passwort, steht im Log; die Datei verschwindet beim ersten
    Passwortwechsel). Nur mit `SMEMO_ALLOW_DEFAULT_ADMIN=true` gilt bewusst der
    Standard-Login **`admin` / `admin`** (lokale Entwicklung).
* **Ohne Benutzerkonten (`SMEMO_MULTI_USER=false`):** offener Zugang – nur für
  lokale Entwicklung/Tests gedacht, nie im LAN/Produktivbetrieb.
* **Rate-Limits (Brute-Force-/DDoS-Schutz):**
  * `POST /api/auth/login` zählt Fehlversuche je Client-IP
    (`SMEMO_AUTH_RATE_LIMIT_ATTEMPTS`, Standard 10 pro
    `SMEMO_AUTH_RATE_LIMIT_WINDOW_SECONDS`, Standard 300 s) und antwortet danach
    mit `429` + `Retry-After`.
  * Zusätzlich begrenzt ein **globales** Limit alle Anfragen je Client-IP
    (`SMEMO_REQUEST_RATE_LIMIT_ATTEMPTS`, Standard 300 pro
    `SMEMO_REQUEST_RATE_LIMIT_WINDOW_SECONDS`, Standard 60 s); `/static/*` und
    `/api/health` sind ausgenommen. Danach `429` + `Retry-After`.
  * Gesperrte/deaktivierte Konten melden bewusst dieselbe Fehlermeldung wie
    falsche Zugangsdaten (keine Enumeration).
* **2FA (TOTP, optional):** Jeder Benutzer kann unter **Konto → Sicherheit** ein
  TOTP-Secret erzeugen (QR-Code + Text) und nach einem gültigen Code aktivieren
  (`POST /api/auth/totp/setup|enable`). Das Secret wird **versiegelt** in
  `users.totp_secret` gespeichert (Feld-Envelope mit dem User-KEK); gespeichert
  werden nur Secret, Status und Bestätigungszeitpunkt – **keine** Codes.
  Ab Aktivierung verlangt `POST /api/auth/login` zusätzlich `totp`; ein falscher
  oder fehlender Code zählt als Fehlversuch (Kontosperre/Rate-Limit greifen).
  Verifikation: RFC 6238, 6 Stellen/30 s/SHA-1, ±1 Fenster Toleranz.
  Deaktivieren verlangt Passwort **und** aktuellen Code; Admins können 2FA ohne
  Code zurücksetzen (`DELETE /api/users/{id}/totp`) und dabei das Passwort neu
  setzen (`PATCH /api/users/{id}`). Beides landet im Anmeldeverlauf des Kontos.
* **Anmeldeverlauf:** `login_events` protokolliert **jeden** Anmeldeversuch
  (Erfolg/Fehler, Zeit, Methode, Username, Client/User-Agent, IP, grobe
  Netzwerk-Einordnung, optionale `X-Request-ID`). Benutzer sehen ihre eigenen
  Einträge unter **Konto → Sicherheit** (`GET /api/auth/logins`); Admin-Aktionen
  am Konto (`admin-password-reset`, `admin-totp-reset`) erscheinen dort ebenfalls.
  Es werden keine Passwörter oder 2FA-Codes gespeichert; die Anzeige ist auf die
  letzten 25 (max. 100) Einträge begrenzt.
* **Keine Selbst-Registrierung:** Konten legt ausschließlich ein Administrator unter
  **Benutzerverwaltung** (`/users`, `POST /api/users`) an. Die frühere
  Registrierung (`/register`, `POST /api/auth/register`) wurde entfernt.

**Login-Fehler.** `POST /api/auth/login` meldet Fehlschläge einheitlich
(„Benutzername/Passwort oder 2FA-Code falsch“) – ohne Konto-Existenz, Sperrstatus
oder 2FA-Konfiguration zu verraten. Der konkrete Grund steht nur im
Anmeldeverlauf/Log. Ausnahme ist der Hinweis „2FA-Code erforderlich.“, damit die
UI das Code-Feld einblendet. Unerwartete Serverfehler liefern ebenfalls eine
generische Meldung (Details nur im Server-Log).

Details: `backend/app/auth.py`, `backend/app/api/routes_users.py`, `security.py`.

## 2b. Verschlüsselung (Stand: Stufe 2)

Implementiert (`backend/app/crypto/`, `backend/app/vault.py`):

* **Master-Key** (32 Byte) außerhalb der DB: `<data>/keys/master.key` (0600) oder
  Docker-Secret über `SMEMO_MASTER_KEY_FILE`. Er wird beim ersten Start erzeugt
  und **einmalig als Warnung geloggt** – ohne ihn sind verschlüsselte Dateien verloren.
* **Envelope-Hierarchie:** `Master-Key (versioniert) → KEK_vN → User-KEK → DEK je
  Objekt`. Jede Datei und jeder versiegelte Textwert hat einen **eigenen**
  zufälligen DEK (AES-256-GCM). Der DEK wird mit dem User-KEK des Besitzers
  verpackt und im Datei-Header bzw. Feld-Envelope gespeichert
  (`crypto/envelope.py`); das Klartext-Passwort ist daran **nicht** beteiligt.
* **User-KEKs** (`crypto/owners.py`, Tabellen `keyrings`/`keyring_versions`):
  zufällig je Owner (Benutzer, Session-/Profil-Besitzer, `system`) und zweifach
  verpackt – mit dem Master-Key (Normalbetrieb) **und** mit einem separaten
  **Admin-KEK** (`<data>/keys/admin-kek.key`, `SMEMO_ADMIN_KEY_FILE`).
* **Rotation/Versionierung:** Master-Datei kann mehrere Versionen halten
  (`v1`, `v2`, …). Ein Master-Wechsel verpackt **nur** die KEK-Verpackungen neu
  (`scripts/rotate_keys.py --rotate-master`); Nutzdaten und DEKs bleiben
  unverändert. Ein User-KEK-Wechsel (`--rotate-owner <id>`) tauscht nur die
  DEK-Verpackungen (Header/Envelope), nicht den Ciphertext.
* **Kein Admin-Zugriff auf fremde Konten:** Die API gibt jedem Konto – auch Admins –
  ausschließlich eigene Inhalte heraus. Der frühere Notzugang
  (`POST /api/users/{id}/key-access`, Header `X-Smemo-Reason`) ist entfernt. Der
  **Admin-KEK** bleibt als getrennt aufbewahrter Krypto-Wrapper bestehen (u. a.
  Altbestand ohne Konto), öffnet aber **keinen** Zugriff über die App.
* **Audit:** Zugriffe über den Krypto-Pfad schreiben Einträge in `key_access_log`
  – **HMAC-SHA256-verkettet** (Wer, Wann, Owner, Objekt, Grund, Request-ID).
  `GET /api/system/audit` (Admin) listet, `GET /api/system/audit/verify` prüft die
  Kette; Manipulationen/Löschungen fallen auf. Der Audit-Schlüssel kommt aus der
  Master-Version des Eintrags.
* **Feld-/Datei-Formate:** v2 trägt den DEK im Envelope/Header; Altbestand
  (v1, globale Schlüssel `file_key`/`db_key`) wird weiter gelesen. Migration:
  `python scripts/seal_db.py --upgrade-legacy` bzw.
  `python scripts/encrypt_files.py --upgrade-legacy` (Dienst vorher stoppen).
* **Abschaltbar** über `encrypt_files`/`encrypt_fields` (config.json bzw.
  `SMEMO_ENCRYPT_FILES`/`SMEMO_ENCRYPT_FIELDS`); bestehende Klartextdaten
  bleiben lesbar.
* Passwort-Reset verändert nur den Passwort-Hash – der User-KEK bleibt nutzbar
  (bewusste „Escrow“-Variante über Master-/Admin-Versiegelung).

**DB-Felder (Stufe 3, umgesetzt):** Transkripte, Analysen, Titel, Sprecher-Labels,
Profilnamen, Prompt-Texte und Ereignis-Meldungen liegen als **Envelope** in SQLite
(`backend/app/db_crypto.py`, AES-256-GCM, AAD `db:<tabelle>:<spalte>`, Schlüssel
`Master-Key → HKDF(info="smemo/db/v1")`). Technische Spalten (IDs, Status,
Zeitstempel, Pfade) bleiben Klartext, sonst wären Queries und Diagnose unmöglich.
Abschaltbar über `encrypt_fields=false` (config.json/`SMEMO_ENCRYPT_FIELDS`);
Klartext-Altbestand bleibt lesbar. Bestand migrieren:
`python scripts/seal_db.py --data-dir data` (idempotent, Dienst vorher stoppen).

Bewusste Grenze: die AAD bindet an Tabelle und Spalte, **nicht** an die Zeile –
wer die SQLite-Datei schreiben darf, hat ohnehin Vollzugriff. Suche/Sortierung
nach Titel läuft entschlüsselt im Speicher (keine Klartext-Indizes); die
Mandantentrennung bleibt davon unberührt.

**Wenn der Master-Key fehlt/verloren geht**

* Ein neuer Key wird beim Start automatisch erzeugt (`Keyring.created=True`),
  Smemo läuft weiter. Das Startlog enthält eine `ERROR`-Zeile mit Beispielpfad,
  sobald versiegelte Dateien gefunden werden.
* **Dateien** (Audio, Embeddings, Profile) sind ohne den alten Key verloren –
  Wiedergabe liefert `409`, die Pipeline setzt betroffene Sessions auf `failed`
  mit Hinweis auf `data/keys/master.key`.
* **DB-Felder** (Titel, Transkripte, Analysen, Labels) sind ohne den alten
  Master-Key ebenfalls nicht mehr lesbar (Feld-Sealing, Stufe 3); reiner
  Klartext-Altbestand aus der Zeit vor Stufe 3 bleibt lesbar.
* **Logins** bleiben gültig (Argon2, unabhängig vom Master-Key). Die verpackten
  Benutzer-DEKs sind nicht mehr entpackbar und werden per
  `python scripts/repair_keys.py` neu ausgestellt (bisher ungenutzt → kein
  Datenverlust). Das Script berichtet außerdem, wie viele Dateien noch lesbar
  sind (`--no-file-check` überspringt die Leseprobe).

## 2c. Benutzer & Datenisolation

* `sessions.user_id` und `voice_profiles.user_id` ordnen Daten einem Konto zu.
* Jeder session-/chatbezogene Endpunkt prüft den Besitz serverseitig
  (`deps.can_access_session`/`can_access_chat`); fremde Objekte liefern `404`
  (keine Existenz-Leaks).
* `GET /api/sessions` und `GET /api/chats` filtern **immer** nach `user_id` –
  auch Admins sehen ausschließlich eigene Daten.
* Voice-Profile werden dem Besitzer zugeordnet und beim Profilabgleich der
  Pipeline nur für dessen Sessions verwendet.
* Benutzerverwaltung nur für Admins (`/api/users`); der letzte Admin kann weder
  degradiert noch gelöscht werden. Admins verwalten Konten, haben aber keinen
  Zugriff auf fremde Inhalte.


* **Upload-Validierung**: Endungs-Allowlist (`SMEMO_ALLOWED_AUDIO_EXTENSIONS`) **und**
  Magic-Byte-Sniffing (RIFF/WAVE, fLaC, OggS, ftyp, ID3, MPEG-Frame-Sync, EBML, ASF, AIFF).
  Endung und Inhalt müssen zusammenpassen, sonst `400`.
* **Größenlimits**: `SMEMO_MAX_UPLOAD_MB` (Uploads) und `SMEMO_MAX_CHUNK_MB` (Live-Chunks).
* **Keine Nutzernamen als Pfad**: Dateien werden unter UUID-Namen gespeichert
  (`raw/<session>/upload.<ext>`, `raw/<session>/<track>.pcm`); der Originalname ist nur
  bereinigtes Metadatum (Verzeichnisse/Steuerzeichen entfernt, 160 Zeichen).
* **Path Traversal**: `Storage.resolve()` löst jeden DB-Pfad gegen `data/` auf und wirft,
  wenn das Ergebnis außerhalb liegt. Session-IDs werden per Regex validiert
  (`^[a-zA-Z0-9_-]{8,64}$`), bevor sie in Pfade fließen.
* **Atomare Uploads**: Schreiben in `*.part`, danach `replace()` – halbe Uploads
  hinterlassen keine gültig wirkenden Dateien.
* **Aufräumen**: Uploads/Decodes im Fehlerfall werden gelöscht; Capture-Sessions mit
  `SMEMO_CAPTURE_SESSION_TTL_MINUTES` automatisch beendet; `data/tmp` wird per TTL geleert;
  `DELETE /api/sessions/{id}` entfernt DB-Zeile + `raw/`, `work/`, `exports/`.
* **Kein Shell-Aufruf mit Nutzdaten**: ffmpeg wird mit fester Argumentliste und
  `-nostdin` gestartet (kein `shell=True`).

## 2d. Aktivitätsprotokoll & Kontowiederherstellung durch Admin

**Kein Selbst-Notfallzugang:** Die früheren Wiederherstellungscodes sind entfernt –
bei passwortlosen Konten wäre ein gedruckter Code die schwächste Stelle. Das UI
warnt beim Aktivieren von „passwortlos“ ausdrücklich, dass danach kein Passwort-
Login mehr möglich ist.

* **Aktivitätsprotokoll (`user_activity`):** Nachvollziehbarer Verlauf je Konto –
  Uploads, Umbenennungen, Verschiebungen, Tags, Ordner, Passwort-/2FA-/Schlüssel-
  Änderungen sowie (Admin-)Resets. Die **Details (JSON) sind versiegelt** (Feld-
  Envelope mit dem User-KEK); die Metadaten (Art, Client, IP, Zeit) bleiben klar.
  Gelesen wird über `GET /api/users/{id}/activity`, das `user_activity` mit
  `login_events` zusammenführt (chronologisch, letzte **90 Tage**, Limit ≤ 100).
* **Nur mit Begründung:** Der Activity-Endpunkt ist **Admin-Pflicht** und verlangt
  eine Begründung (`X-Smemo-Reason`, ≥ 3 Zeichen), sonst `400`. Der Zugriff selbst
  wird als `activity.read` im Audit-Log festgehalten.
* **Verwaltung der Einträge:** Weder Aktivitäts- noch Audit-Einträge lassen sich
  über die API löschen (nur lesen/verifizieren). Aktivitäten werden nach **180
  Tagen** automatisch aufgeräumt, das **Audit-Log nie**.
* **Kontoreset (`POST /api/users/{id}/reset`):** Der einzige Wiederherstellungsweg.
  Body `{new_password, reason, answers:[{id,question,answer}]}`. Der Server
  entfernt **alle** Passkeys und 2FA, setzt ein neues Startpasswort (Wechsel-
  pflicht) und **widerruft alle Sitzungen** des Kontos.
* **Manipulationssicheres Audit:** Der Reset wird als `account.full_reset` im
  bestehenden Audit-Log (HMAC-Hash-Kette, `key_access_log`) protokolliert – inkl.
  der abgeglichenen Fragen/Antworten und der Begründung. Anzeige über
  `GET /api/system/audit`, Prüfung über `/api/system/audit/verify`.

## 4. LLM / Datenabfluss

* Der Ollama-Client prüft die URL gegen eine Allowlist: Loopback, private IP-Bereiche,
  interne Container-Hostnamen (`ollama`), `host.docker.internal`.
* Öffentliche Hosts werden blockiert, solange `SMEMO_ALLOW_REMOTE_LLM=false` ist.
  Das ist das zentrale Sicherheitsnetz gegen versehentlichen Datenabfluss.
* **Zweiter Provider (OpenAI-kompatibel, z. B. OpenRouter):** gleiche Prüfung. Ein
  Remote-Endpunkt ist ausschließlich mit `SMEMO_ALLOW_REMOTE_LLM=true` nutzbar – dann
  verlassen Transkripte bewusst den Rechner (im UI/README dokumentiert). Der API-Key
  existiert nur als `SMEMO_REMOTE_LLM_API_KEY` in `.env`/Umgebung, wird nie geloggt und
  nur als `Authorization: Bearer`-Header gesendet. Default-Provider bleibt `local`.
* Transkripte werden vor dem LLM-Aufruf auf `SMEMO_TRANSCRIPT_MAX_CHARS` gekürzt
  (Standard 60.000 Zeichen), damit der Kontext nicht unbemerkt explodiert.

## 5. Container-Härtung

* Backend läuft als **non-root** (UID/GID 10001).
* `read_only: true` für das Container-Filesystem, Schreibzugriff nur auf
  `/data` (Bind-Mount), `/models` (Volume) und `/tmp` (tmpfs).
* `security_opt: no-new-privileges:true` für API und Ollama.
* Healthchecks für beide Dienste, `restart: unless-stopped`.
* Keine Ports außer den beiden Loopback-Mappings.

## 6. Web-UI

* Strikte CSP: `default-src 'self'; script-src 'self'; style-src 'self'; …`,
  `frame-ancestors 'none'` (kein Clickjacking), `base-uri 'none'`, `form-action 'self'`.
* Zusätzliche Header: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`,
  `Referrer-Policy: no-referrer`, `Cross-Origin-Opener-Policy: same-origin`,
  `Permissions-Policy` (Kamera/Geolokation aus; Mikrofon nur für die eigene Seite,
  damit die Browser-Aufnahme funktioniert: `camera=(), microphone=(self), geolocation=()`).
* Kein Inline-JavaScript, kein `eval`; LLM-Ausgaben werden clientseitig escaped und
  über einen restriktiven Markdown-Renderer dargestellt (kein rohes HTML aus Modellen).
* `innerHTML` wird nur für bereits escapte, eng begrenzte Markdown-Auszeichnung genutzt.

## 7. Datenhaltung

* Trennung: `data/raw` (Roh-Audio/PCM), `data/work` (16 kHz WAV), `data/exports`,
  `data/profiles` (nur `.npy`-Embeddings, keine Audios), `data/smemo.sqlite3`.
* Schlüssel: `data/keys/master.key` (oder Docker-Secret) – **getrennt** von `data/`
  sichern, sonst sind verschlüsselte Daten später nicht mehr lesbar.
* Keine Audio- oder Transkriptdaten verlassen den Rechner.
* Löschen einer Session entfernt Audio, Transkript, Cluster und Analysen.
* Modelle liegen in `models/` (Bind-Mount, auf dem Host sichtbar): `sherpa/` für
  Diarization/Embeddings, `whisper/` für den faster-whisper-Cache.

## 8. Bewusste Grenzen (Prototyp)

* **Verschlüsselung:** Envelope (DEK je Objekt, User-KEK, Master-/Admin-KEK) und
  Rotation sind umgesetzt. Offen: zeilenweise AAD-Bindung in der DB
  (aktuell Tabelle+Spalte), automatisches Krypto-Shredding beim Löschen eines
  Kontos (User-KEK wird noch nicht gelöscht), externe KMS/HSM-Anbindung und
  automatisches Entfernen alter Master-Versionen. Ohne Master-/Admin-KEK sind
  die jeweiligen Daten verloren – Schlüssel getrennt sichern.
  Ergänzend bleibt Festplattenverschlüsselung (BitLocker/FileVault/LUKS) sinnvoll.
* **Lokale CA:** Das Setup erzeugt eine eigene CA; sie muss auf jedem Gerät
  installiert werden (Anleitung in `certs/INSTALL.txt`). Android/iOS vertrauen
  Nutzer-CAs nur mit passender Netzwerk-Konfiguration.
* Ein Benutzer pro Konto; Rollen `admin`/`user`. Feingranulare Rechte (z. B.
  Freigaben zwischen Benutzern, TOTP/WebAuthn) folgen.
* SQLite ohne Mehrbenutzer-Transaktionen; ein Worker-Prozess. Weitere DBs
  (PostgreSQL/MariaDB/MSSQL) sind vorbereitet, aber noch nicht verdrahtet.
* Live-Vorschau-Segmente sind ungenauer als die finale Transkription.
