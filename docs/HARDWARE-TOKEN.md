# Hardware-Token zum Anmelden – Machbarkeit & Umsetzung

**Status:** Variante **A (WebAuthn/FIDO2)** ist umgesetzt – als **zweiter Faktor**
und als **passwortlose Anmeldung (Passkeys)**. Neu hinzugekommen (Umsetzung):

* Beim Registrieren wird der **Verwendungszweck** gewählt: **zweiter Faktor**
  (nach dem Passwort, nicht-discoverable) oder **passwortlos** (Passkey,
  discoverable).
* **Passwortlos = Kontomodus:** Das Konto meldet sich dann **nur** noch per
  Passkey an; die Anmeldung mit Benutzername + Passwort ist gesperrt (das
  Passwort wird entwertet). Beim Aktivieren **warnt** das UI, dass es danach
  keinen Selbst-Notfallzugang mehr gibt.
* **Kein Selbst-Notfallzugang:** Bewusst **keine Wiederherstellungscodes**. Im
  Notfall (Passkey/Gerät verloren) hilft ausschließlich der **Admin-Kontoreset**
  (siehe Abschnitt „Kontowiederherstellung durch Admin“).
* **Passkey-Anmeldung mit Benutzername:** Der Benutzername ist Pflicht und grenzt
  die Auswahl auf das eigene Konto ein (mehrere Personen am selben Gerät).
* **Deaktivieren:** Nutzer oder Admin können „passwortlos“ beenden; dabei wird ein
  neues Passwort gesetzt und gefragt, ob die Passkeys als 2FA-Schlüssel bleiben.
* Wird derselbe Schlüssel erst als 2FA und dann als Passkey registriert, wird er
  beim Aktivieren von „passwortlos“ automatisch umgestellt.

Gilt für das Web-UI im Repo `smemo-server` (`backend/app`).

## 0. Was bereits funktioniert

* **TOTP-Hardware-Token** (Variante B): funktioniert ohne Änderungen – ein
  YubiKey mit Yubico Authenticator oder ein OATH-Token nutzt das 2FA-Secret aus
  `/users` (QR/Text).
* **FIDO2/WebAuthn als zweiter Faktor** (Variante A):
  * Konto-Seite `/users` → **Hardware-Schlüssel** → „Schlüssel hinzufügen“.
  * Beim Login wird nach korrektem Passwort der Schlüssel (Touch/Biometrie)
    verlangt. Ist zusätzlich **TOTP** aktiv, wird der zweite Faktor akzeptiert,
    wenn **entweder** der Schlüssel **oder** ein gültiger TOTP-Code vorliegt –
    so bleiben PC-Client und Mobile-App (ohne WebAuthn) nutzbar.
  * Admins können Schlüssel in der Benutzerverwaltung **zurücksetzen**.
  * API: `GET /api/auth/webauthn`, `POST /api/auth/webauthn/register/begin|finish`,
    `PATCH/DELETE /api/auth/webauthn/{id}`, `DELETE /api/users/{id}/webauthn`;
    Login-Abschluss: `POST /api/auth/login/webauthn`.
  * Voraussetzung: **HTTPS oder `http://localhost`** (Browser-Regel). Ohne
    sicheren Kontext ist der Knopf deaktiviert/Fehlermeldung.
  * Abhängigkeit: `fido2` (reines Python, keine Cloud-Aufrufe) – siehe
    `backend/requirements.txt`.
  * Tests: `backend/tests/test_webauthn.py` (echter ES256-Software-Authenticator,
    kein Mock).
* **Passwortloser Login (Passkeys)** (Phase 2, umgesetzt):
  * Login-Seite `/login` → Knopf **🔑 Mit Passkey anmelden** – mit (optional)
    Benutzernamen oder ganz ohne (Discoverable Credential, das Gerät zeigt die
    Kontoauswahl).
  * Registrierung legt den Schlüssel als **Passkey** an (`residentKey: required`).
  * API: `POST /api/auth/webauthn/passwordless/begin|finish`.
  * Benutzerverifikation ist vorgeschrieben (PIN/Biometrie), weil dieser Login
    allein einen Faktor darstellt.
  * **Native Clients (PC/App) ohne WebAuthn:** Für passwortlose Konten meldet
    sich der Aufnahme-Client über einen **Geräte-Code** an (RFC 8628): Die App
    zeigt einen Code, der Browser erledigt die Passkey-Anmeldung und bestätigt
    ihn unter `/device`, danach erhält die App die Sitzung. API:
    `POST /api/auth/device/start`, `POST /api/auth/device/token`,
    `POST /api/auth/device/approve` (angemeldet). Der Code ist kurzlebig und
    einmalig; der `device_code` liegt serverseitig nur als Hash.

## 1. Ziel

Neben Benutzername/Passwort (und dem bestehenden TOTP-2FA) soll man sich mit
einem **physischen Hardware-Token** anmelden können – als zweiter Faktor
(„Password + Token“) oder optional sogar **passwortlos**.

„Hardware-Token“ kann zwei verschiedene Dinge heißen; beide sind machbar, haben
aber unterschiedlichen Aufwand und Sicherheitswert:

| Variante | Was der Nutzer hat | Beispiele |
| --- | --- | --- |
| **A. FIDO2/WebAuthn-Sicherheitsschlüssel** | USB/NFC-Stick + Gerät | YubiKey, Nitrokey, Feitian, Windows Hello, Touch ID, Android-Biometrie |
| **B. TOTP-Hardware-Token** | Gerät, das einen 6-stelligen Code anzeigt | YubiKey OTP/Yubico Authenticator, klassische OATH-Hardware-Tokens |

> **Kurzfassung:** Variante **B funktioniert bereits** – Smemo nutzt TOTP
> (`app/totp.py`, RFC 6238), und ein TOTP-Hardware-Gerät (z. B. YubiKey mit
> Yubico Authenticator oder ein klassischer OATH-Token) lässt sich ohne jede
> Code-Änderung als „Authenticator-App“ einsetzen: einfach das Secret beim
> Einrichten als QR/Text übernehmen. **Variante A** ist die eigentlich moderne
> „Hardware-Token“-Lösung und benötigt neuen Code (WebAuthn). Sie ist in dieser
> App gut umsetzbar und passt zur „alles bleibt lokal“-Architektur.

## 2. Machbarkeit

### 2.1 Variante B (TOTP-Token) – sofort nutzbar

- Vorhandene 2FA (`/users` → **2FA einrichten**) erzeugt Secret + QR-Code.
- Ein YubiKey mit **Yubico Authenticator** (nur bei Geräten der 5er-Serie) oder
  ein beliebiges OATH-TOTP-Gerät zeigt 6-stellige Codes für dasselbe Secret.
- **Keine Änderung nötig.** Nur dokumentieren: „Im 2FA-Schritt den QR-Code/Secret
  in den Hardware-Token übernehmen.“

Grenze: Der Token ist nur Faktor 2 – das Passwort bleibt nötig. Außerdem kann ein
TOTP-Secret abgelesen/dupliziert werden.

### 2.2 Variante A (WebAuthn/FIDO2) – machbar, mittlerer Aufwand

Voraussetzungen und Rahmenbedingungen im Projekt:

- **Sicherer Kontext erforderlich.** `navigator.credentials` funktioniert nur
  über **HTTPS oder `http://localhost`** – nie über `http://<IP>`. Das passt zur
  bestehenden LAN-Anleitung (TLS über Caddy, Abschnitt 4g im Haupt-README).
  Für eine reine HTTP-LAN-Installation wäre WebAuthn also **nicht** nutzbar.
- **RP-ID/Origin müssen stabil sein** (`SMEMO_PUBLIC_ORIGIN`, z. B.
  `https://smemo.lan`). Ein Wechsel der Domain/Scheme macht registrierte
  Schlüssel ungültig – wie bei jedem FIDO-System.
- **Bibliothek statt Eigenbau.** Das attestationObject/authenticatorData ist
  CBOR/COSE-kodiert. Selbst zu parsen ist fehleranfällig und sicherheitskritisch.
  Empfehlung: **`python-fido2`** (reines Python, keine Cloud-/Netzwerkzugriffe,
  damit konform zur lokalen Architektur) oder `py_webauthn`. Beide sind
  **serverseitig abhängigkeitsarm** und laufen ohne externe Dienste.
- **Localhost/kein Internet:** WebAuthn benötigt **keinen** Internetzugang. Der
  Challenge-Response läuft komplett lokal im Browser ↔ Server. Passt zur App.
- **Native Clients:** Der Python-Aufnahme-Client (`smemo-client`) und die
  Expo-App können WebAuthn **nicht** direkt nutzen. Für sie bleibt der Weg
  Passwort + TOTP. Optional könnte der PC-Client per `python-fido2` (USB-HID)
  einen angeschlossenen Stick ansprechen – aufwendig und auf Sonderfälle
  beschränkt; **nicht empfohlen** in Phase 1.

**Fazit:** WebAuthn ist **gut machbar** für das Web-UI. Es ist die richtige
Antwort auf „Hardware-Token zum Einloggen“. Der Aufwand liegt bei ca. **1–2
Entwicklungstagen** für einen soliden ersten Wurf (Registrierung + Login als
zweiter Faktor + Admin-Reset), plus Test-Touren auf Windows/macOS/Android.

## 3. Umsetzungsvorschlag (WebAuthn)

### 3.1 Datenmodell

Neue Tabelle, z. B. `webauthn_credentials` (Migration wie bei anderen Tabellen
in `app/db.py`; Felder analog vorhandenem Muster):

| Spalte | Bedeutung |
| --- | --- |
| `id` | interne ID |
| `user_id` | Besitzer (Bindung an `users.id`) |
| `credential_id` | Base64url der Credential-ID (eindeutig, indiziert) |
| `public_key` | COSE-Public-Key (Base64) – **kein Geheimnis**, unverschlüsselt speicherbar |
| `sign_count` | Signaturzähler (Replay-Erkennung, wird bei jeder Anmeldung erhöht) |
| `transports` | z. B. `usb,nfc,internal` |
| `aaguid`, `label` | Geräte-Info + Anzeigename („YubiKey 5 NFC“) |
| `created_at`, `last_used_at` | Statistik/Anzeige |

Ergänzend ein Feld `users.webauthn_enabled` (oder Ableitung aus „hat
Credentials“) sowie kurzlebige **Challenge-Speicherung** (siehe 3.4).

### 3.2 Registrierung (Schlüssel hinzufügen)

Ablauf, eingebaut analog zu `start_totp`/`enable_totp` in `app/auth.py`:

1. **Server** (`POST /api/auth/webauthn/register/begin`): erzeugt Challenge
   (`secrets.token_bytes(32)`), merkt sie kurzzeitig (siehe 3.4), liefert
   `PublicKeyCredentialCreationOptions` (rp_id = Host aus `SMEMO_PUBLIC_ORIGIN`,
   `user.id`, `user.name`, `pubKeyCredParams` mit `-7` ES256 / `-257` RS256,
   `authenticatorSelection`).
2. **Browser**: `navigator.credentials.create({publicKey: …})` → Nutzer berührt
   den Stick / bestätigt Biometrie.
3. **Server** (`POST .../register/finish`): prüft Response mit `python-fido2`
   (`verify_registration_response`), speichert Credential + `sign_count`.
   Fehler/„User verweigert“ sauber melden.

UI: In `/users` (Abschnitt **Sicherheit**, direkt neben dem 2FA-Block) ein
Button **„Hardware-Schlüssel hinzufügen“**, darunter die Liste der registrierten
Schlüssel mit **Umbenennen** und **Entfernen** (Passwort-/2FA-Rückfrage).

### 3.3 Anmeldung (Assertion)

Zwei mögliche Stufen – beide gut kombinierbar:

- **Zweiter Faktor (empfohlen, Phase 1):** Login-Flow wie heute Passwort →
  wenn `webauthn_enabled`, statt/neben TOTP eine Assertion verlangen.
  1. `POST /api/auth/login` liefert sinngemäß „weiterer Faktor nötig“
     (neues Ergebnis neben dem bestehenden `TotpRequired`), inkl. Challenge.
  2. Browser: `navigator.credentials.get({publicKey: {challenge, allowCredentials}})`
  3. `POST /api/auth/login/webauthn` verifiziert die Assertion
     (`verify_authentication_response`, `sign_count` prüfen) → Sitzung anlegen
     (`_start_session`), Login-Event protokollieren.
- **Passwortlos (Phase 2, optional):** „Mit Hardware-Schlüssel anmelden“ auf der
  Login-Seite. Nutzt **Resident/Discoverable Credentials** (`residentKey:
  "required"` bei Registrierung), sodass der Browser den Nutzer selbst vorschlägt
  (passkey). Der Benutzername wird dann aus der Credential-ID aufgelöst.

### 3.4 Challenges, Replay & Missbrauch

- Challenge **nie** fest speichern: kurzlebig (z. B. 2 Minuten) in einer kleinen
  In-Memory-Map (Prozess) oder – bei mehreren Workern – in der DB mit
  Ablaufzeit, gebunden an eine HttpOnly-Cookie-Kennung/Sitzung. Danach löschen.
- `sign_count` monoton prüfen (0 bei manchen Authenticators = keine Zählung;
  dann tolerieren, aber dokumentieren).
- Fehlversuche in die **bestehende Sperr-/Rate-Limit-Logik** einbeziehen
  (`_note_failed_attempt`, `app/ratelimit.py`) und in `login_events`
  protokollieren (neue Methode `webauthn`).
- **Wiederherstellung:** eine Admin-Aktion **„Schlüssel zurücksetzen“** (analog
  `reset_totp`) sowie der kombinierte **Admin-Kontoreset** (siehe unten). Ohne das
  kann ein verlorener Stick das Konto aussperren. Recovery-Codes gibt es bewusst
  nicht.
- `rp_id`/`origin` aus den Settings ableiten und streng prüfen (kein `*`).

### 3.5 Betroffene Dateien

| Datei | Änderung |
| --- | --- |
| `app/db.py` | Tabelle `webauthn_credentials` + Migration |
| `app/repository.py` | CRUD für Credentials |
| `app/webauthn.py` *(neu)* | Wrapper um `python-fido2`, Challenge-Verwaltung |
| `app/auth.py` | `start/finish_webauthn_*`, Login-Ergebnis, Reset |
| `app/api/routes_users.py` | Endpunkte Registrierung/Verwaltung |
| `app/api/routes_system.py` / `routes_auth*` | Login-Assertion-Endpunkt |
| `templates/users.html`, `static/page-users.js` | Verwaltungs-UI |
| `templates/login.html`, `static/page-login.js` | Faktor-Abfrage/passwortlos |
| `requirements.txt` | `python-fido2` (oder `py_webauthn`) |
| `i18n.py` | neue Texte (de/en) |
| Tests | `tests/test_webauthn.py` (Mock-Verifier, wie Mock-Engines) |

## 4. Sicherheitsbetrachtung

- **Kein neues Angriffs-„Geheimnis“ auf dem Server:** Public Keys sind keine
  Secrets; der private Schlüssel verlässt den Token nie. Das ist der große
  Vorteil gegenüber TOTP (Secret ist kopierbar).
- **Phishing-resistent** (Origin-Bindung) – deutlich stärker als TOTP.
- **Origin/rp_id-Konfiguration ist kritisch:** falsch gesetzt = komplette
  Funktionsuntüchtigkeit; deshalb explizit dokumentieren und im Setup-Assistenten
  ableiten.
- **Datenschutz/„lokal“:** Es findet **keine** Cloud-Kommunikation statt; nur
  Browser ↔ lokaler Server. Passt zur Architektur und zu `docs/SECURITY.md`.
- **Einschränkung HTTP-LAN:** Ohne HTTPS ist WebAuthn nicht verfügbar
  (Self-signed-CA-Ausnahme fehlt). Für LAN muss TLS (Caddy) aktiv sein.

## 5. Aufwand & Phasenplan (Vorschlag)

| Phase | Inhalt | Aufwand |
| --- | --- | --- |
| 0 | Doku: TOTP-Hardware-Token als Faktor 2 nutzen | 0,5 h (erledigt) |
| 1 | WebAuthn-Registrierung + Login als **zweiter Faktor**, Verwaltung im Konto, Admin-Reset, Tests, i18n | ~1,5–2 Tage (**umgesetzt**) |
| 2 | **Passwortlos** (Passkeys/Resident Credentials), mehrere Schlüssel pro Konto | +1 Tag (**umgesetzt**) |
| 3 | Optional: Hardware-Token im nativen PC-Client via USB-HID | +2–3 Tage (aufwendig) |

**Empfehlung:** Phasen 0–2 sind umgesetzt. Offen ist nur noch Phase 3 (Hardware
im PC-Client). Als Notfallzugang dienen **keine** Recovery-Codes, sondern der
Admin-Kontoreset (siehe unten).

## 6. Kontowiederherstellung durch Admin

Es gibt **keinen** Selbst-Notfallzugang (keine Wiederherstellungscodes) – bei
passwortlosen Konten wäre ein ausgedruckter Code die schwächste Stelle. Der
einzige Weg zurück ist der **Admin-Kontoreset** über die Benutzerverwaltung
(`/users` → **Konto zurücksetzen …**):

1. **Aktivitätsprüfung:** Das Formular lädt die letzten Aktivitäten des Kontos
   (`GET /api/users/{id}/activity`, nur Admin **mit Begründung**, letzte 90 Tage).
   Angezeigt werden Uploads, Umbenennungen, Verschiebungen, Tags, Passwort-/
   2FA-/Schlüssel-Änderungen und Anmeldungen (aus `user_activity` +
   `login_events` zusammengeführt). Aus den jüngsten Einträgen werden 2–3
   **Prüf-Fragen** erzeugt (z. B. zur zuletzt umbenannten Aufnahme), die der
   Admin mit der betroffenen Person abgleicht.
2. **Reset:** `POST /api/users/{id}/reset` mit `{new_password, reason, answers}`.
   Der Server entfernt **alle** Passkeys und 2FA, setzt ein neues Startpasswort
   (Wechselpflicht) und **widerruft alle Sitzungen** des Kontos.
3. **Audit:** Fragen, Antworten und Begründung werden im manipulationssicheren
   Audit-Log festgehalten (`account.full_reset`, `GET /api/system/audit`,
   Prüfung über `/api/system/audit/verify`). Aktivitäts- und Audit-Einträge sind
   **nur lesbar**; es gibt keinen Lösch-Endpunkt. Aktivitäten werden nach 180
   Tagen automatisch aufgeräumt, das Audit-Log **nie**.

Der frühere Selbst-Notfallzugang über Wiederherstellungscodes ist vollständig
entfernt.
