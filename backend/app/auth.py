"""Benutzerkonten, Passwort-Hashes und Anmelde-Sitzungen.

* **Passwörter** werden mit **Argon2id** gehasht (PHC-String in der DB) – nie
  verschlüsselt, nie im Klartext, nie geloggt.
* **Anmelde-Sitzungen** sind zufällige Tokens; in der DB liegt nur ihr
  SHA-256-Hash. Der Token steckt im HttpOnly-Cookie (Browser) oder im
  ``Authorization: Bearer``-Header (App/CLI).
* **CSRF**: Für Cookie-Anmeldungen wird zusätzlich ein Double-Submit-Token
  (``smemo_csrf``-Cookie + ``X-CSRF-Token``-Header) verlangt.
* Pro Benutzer existiert ein **DEK** (Datenschlüssel), mit dem KEK verpackt –
  Grundlage für die Datei-/Feldverschlüsselung.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import secrets
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

from . import repository as repo
from . import totp as totp_util
from . import webauthn as webauthn_util
from .config import Settings
from .crypto import CryptoError, Keyring
from .db import Database
from .utils import utcnow

logger = logging.getLogger(__name__)

ROLE_ADMIN = "admin"
ROLE_USER = "user"
#: Anmeldemodus des Kontos: Passwort (optional 2FA) oder passwortlos (Passkey).
AUTH_MODE_PASSWORD = "password"
AUTH_MODE_PASSWORDLESS = "passwordless"
#: Verwendungszweck eines WebAuthn-Schlüssels.
USAGE_SECOND_FACTOR = "second_factor"
USAGE_PASSWORDLESS = "passwordless"
#: Anzeigefenster des Aktivitätsprotokolls (Standard-Limit und Aufbewahrung).
ACTIVITY_DEFAULT_LIMIT = 30
ACTIVITY_MAX_LIMIT = 100
ACTIVITY_WINDOW_DAYS = 90
DEFAULT_ADMIN_USERNAME = "admin"
# Standard-Zugang beim ersten Start (lokal, ohne Zwangswechsel). Über
# ``SMEMO_ADMIN_INITIAL_PASSWORD`` lässt sich das beim ersten Start überschreiben.
DEFAULT_ADMIN_PASSWORD = "admin"
SESSION_COOKIE = "smemo_sid"
CSRF_COOKIE = "smemo_csrf"
CSRF_HEADER = "X-CSRF-Token"
MIN_PASSWORD_LENGTH = 10
#: Gültigkeit einer Geräte-Anmeldung (RFC 8628) in Sekunden.
DEVICE_CODE_TTL_SECONDS = 600
#: Empfohlenes Abfrage-Intervall der App in Sekunden.
DEVICE_POLL_INTERVAL_SECONDS = 5
#: Zeichenvorrat für den kurzen User-Code (ohne 0/O/1/I zur besseren Lesbarkeit).
_DEVICE_USER_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

_hasher = PasswordHasher(
    time_cost=3, memory_cost=65536, parallelism=2, hash_len=32, salt_len=16
)
# Dummy-Hash: gleicht die Antwortzeit bei unbekanntem Benutzernamen an.
_DUMMY_HASH = _hasher.hash("dummy-password-for-timing")


class AuthError(RuntimeError):
    """Anmeldung/Benutzerverwaltung fehlgeschlagen (Klartext für die UI)."""


class TotpRequired(AuthError):
    """Passwort korrekt, aber der 2FA-Code fehlt (kein Fehlversuch)."""


class WebAuthnRequired(AuthError):
    """Passwort korrekt, aber ein Hardware-Schlüssel fehlt (kein Fehlversuch)."""

    def __init__(self, user_id: str) -> None:
        super().__init__("Hardware-Schlüssel erforderlich.")
        self.user_id = str(user_id)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        _hasher.verify(password_hash, password)
        return True
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False
    except Exception:  # noqa: BLE001 - defekter Hash darf nicht 500 auslösen
        logger.warning("Passwort-Hash ist unlesbar – bitte Passwort neu setzen.")
        return False


def password_needs_rehash(password_hash: str) -> bool:
    try:
        return _hasher.check_needs_rehash(password_hash)
    except Exception:  # noqa: BLE001
        return True


def validate_password(password: str) -> str:
    """Mindestanforderungen an Passwörter (Klartext nur im Speicher)."""
    value = (password or "").strip()
    if len(value) < MIN_PASSWORD_LENGTH:
        raise AuthError(f"Passwort muss mindestens {MIN_PASSWORD_LENGTH} Zeichen haben.")
    if value.lower() in {"passwort123", "administrator", "smemo1234"}:
        raise AuthError("Dieses Passwort ist zu einfach.")
    return value


def token_digest(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def write_initial_password(path: Path, password: str) -> Path:
    """Startpasswort mit Rechten 0600 ablegen (nie im Log).

    Die Datei wird bewusst **nicht** überschrieben: existiert sie bereits, gilt
    das dort hinterlegte Passwort weiter.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    try:
        handle = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return target
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write(password + "\n")
    try:  # Windows kennt keine 0600-Rechte - best effort
        os.chmod(target, 0o600)
    except OSError:  # pragma: no cover - Windows/Container
        pass
    return target


def public_user(user: dict[str, Any]) -> dict[str, Any]:
    """Benutzer ohne Hashes/Schlüssel für API/UI."""
    return {
        "id": str(user.get("id")),
        "username": str(user.get("username")),
        "role": str(user.get("role") or ROLE_USER),
        "is_active": bool(user.get("is_active", 1)),
        "must_change_password": bool(user.get("must_change_password")),
        "created_at": user.get("created_at"),
        "last_login": user.get("last_login"),
        "totp_enabled": bool(user.get("totp_enabled")),
        "totp_confirmed_at": user.get("totp_confirmed_at") or "",
        "context_latest_limit": int(user.get("context_latest_limit") or 5),
        "auth_mode": str(user.get("auth_mode") or AUTH_MODE_PASSWORD),
    }


class AuthService:
    def __init__(
        self,
        settings: Settings,
        db: Database,
        keyring: Keyring,
        *,
        keys: Any | None = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.keyring = keyring
        self.keys = keys

    # -- Schlüssel -----------------------------------------------------------
    @staticmethod
    def _dek_aad(user_id: str) -> str:
        return f"user:{user_id}:dek"

    def user_dek(self, user_id: str) -> bytes:
        """Entpackt den Datenschlüssel eines Benutzers (für Datei-/Feld-Crypto)."""
        user = repo.get_user(self.db, user_id)
        if user is None:
            raise AuthError("Benutzer nicht gefunden.")
        try:
            return self.keyring.unwrap_dek(
                str(user["dek_wrapped"]), aad=self._dek_aad(user_id)
            )
        except CryptoError as exc:
            raise AuthError(str(exc)) from exc

    # -- Bootstrap -----------------------------------------------------------
    def bootstrap_admin(self) -> str | None:
        """Legt beim ersten Start den Admin an und übernimmt Bestands-Sessions.

        Das Startpasswort kommt aus ``SMEMO_ADMIN_INITIAL_PASSWORD``. Ist dort
        nichts gesetzt, wird **kein** Standardpasswort vergeben, sondern ein
        zufälliges erzeugt und in ``<data>/initial-admin-password.txt`` (0600)
        abgelegt – der Pfad, nie das Passwort, landet im Log. Nur mit
        ``SMEMO_ALLOW_DEFAULT_ADMIN=true`` gilt bewusst der dokumentierte
        Standard-Login ``admin``/``admin`` (lokale Entwicklung).
        """
        if repo.count_users(self.db) > 0:
            return None
        from_env = (os.environ.get("SMEMO_ADMIN_INITIAL_PASSWORD") or "").strip()
        generated = False
        if from_env:
            password = from_env
        elif self.settings.allow_default_admin:
            password = DEFAULT_ADMIN_PASSWORD
            logger.warning(
                "SMEMO_ALLOW_DEFAULT_ADMIN=true: Standard-Login 'admin'/'admin' aktiv. "
                "Nur für lokale Entwicklung – Passwort nach dem ersten Login ändern."
            )
        else:
            password = secrets.token_urlsafe(18)
            generated = True
        user = self.create_user(
            username=DEFAULT_ADMIN_USERNAME,
            password=password,
            role=ROLE_ADMIN,
            must_change_password=generated,
            enforce_policy=False,
        )
        adopted = repo.assign_orphan_sessions(self.db, str(user["id"]))
        if generated:
            path = write_initial_password(self.settings.initial_admin_password_file, password)
            logger.warning(
                "Benutzerverwaltung aktiv: Admin '%s' mit zufälligem Startpasswort angelegt. "
                "Passwort steht in %s (Rechte 0600). Nach dem ersten Login ändern – "
                "die Datei wird dabei gelöscht. Alternativ vor dem ersten Start "
                "SMEMO_ADMIN_INITIAL_PASSWORD setzen.",
                DEFAULT_ADMIN_USERNAME,
                path,
            )
        else:
            logger.warning(
                "Benutzerverwaltung aktiv: Admin '%s' angelegt%s. "
                "Startpasswort aus SMEMO_ADMIN_INITIAL_PASSWORD verwenden. "
                "Passwort bitte auf der Konto-Seite /users ändern.",
                DEFAULT_ADMIN_USERNAME,
                f", {adopted} bestehende Aufnahme(n) übernommen" if adopted else "",
            )
        return None

    # -- Benutzer ------------------------------------------------------------
    def create_user(
        self,
        *,
        username: str,
        password: str,
        role: str = ROLE_USER,
        must_change_password: bool = False,
        enforce_policy: bool = True,
    ) -> dict[str, Any]:
        name = (username or "").strip()
        if len(name) < 3 or len(name) > 64:
            raise AuthError("Benutzername muss 3–64 Zeichen haben.")
        if role not in {ROLE_ADMIN, ROLE_USER}:
            raise AuthError("Unbekannte Rolle.")
        if repo.get_user_by_name(self.db, name) is not None:
            raise AuthError(f"Benutzername '{name}' ist bereits vergeben.")
        # Nur der Bootstrap-Admin darf an der Passwort-Richtlinie vorbei
        # (Standard-Login admin/admin); alle anderen Konten bleiben streng.
        clean = validate_password(password) if enforce_policy else str(password or "").strip()
        if not clean:
            raise AuthError("Passwort darf nicht leer sein.")
        user_id = repo.new_id()
        dek = self.keyring.new_dek()
        wrapped = self.keyring.wrap_dek(dek, aad=self._dek_aad(user_id))
        user = repo.create_user(
            self.db,
            user_id=user_id,
            username=name,
            password_hash=hash_password(clean),
            dek_wrapped=wrapped,
            role=role,
            must_change_password=must_change_password,
        )
        if self.keys is not None:
            # User-KEK (mit Master- und Admin-KEK verpackt) für die Envelope-
            # Verschlüsselung anlegen.
            self.keys.ensure_all([user_id])
        logger.info("Benutzer angelegt: %s (%s)", name, role)
        return public_user(user)

    def list_users(self) -> list[dict[str, Any]]:
        users: list[dict[str, Any]] = []
        for user in repo.list_users(self.db):
            item = public_user(user)
            item["webauthn_count"] = repo.count_webauthn_credentials(
                self.db, str(user["id"])
            )
            item["passwordless_count"] = repo.count_webauthn_credentials_by_usage(
                self.db, str(user["id"]), USAGE_PASSWORDLESS
            )
            users.append(item)
        return users

    def set_password(self, user_id: str, password: str, *, must_change: bool = False) -> None:
        clean = validate_password(password)
        repo.update_user(
            self.db,
            user_id,
            password_hash=hash_password(clean),
            must_change_password=int(must_change),
            failed_attempts=0,
            locked_until=None,
        )
        repo.delete_user_sessions(self.db, user_id)
        self._discard_initial_password()

    def _discard_initial_password(self) -> None:
        """Startpasswort-Datei nach dem ersten Wechsel entfernen (kein Secret liegen lassen)."""
        try:
            self.settings.initial_admin_password_file.unlink(missing_ok=True)
        except OSError:
            pass

    def change_password(self, user_id: str, current: str, new: str) -> None:
        user = repo.get_user(self.db, user_id)
        if user is None:
            raise AuthError("Benutzer nicht gefunden.")
        if not verify_password(str(user["password_hash"]), current or ""):
            raise AuthError("Aktuelles Passwort ist falsch.")
        self.set_password(user_id, new)

    def update_user(
        self,
        user_id: str,
        *,
        role: str | None = None,
        is_active: bool | None = None,
        password: str | None = None,
    ) -> dict[str, Any]:
        user = repo.get_user(self.db, user_id)
        if user is None:
            raise AuthError("Benutzer nicht gefunden.")
        if role is not None:
            if role not in {ROLE_ADMIN, ROLE_USER}:
                raise AuthError("Unbekannte Rolle.")
            if role != ROLE_ADMIN and str(user["role"]) == ROLE_ADMIN:
                self._ensure_not_last_admin(user_id)
            repo.update_user(self.db, user_id, role=role)
        if is_active is not None:
            if not is_active and str(user["role"]) == ROLE_ADMIN:
                self._ensure_not_last_admin(user_id)
            repo.update_user(self.db, user_id, is_active=int(bool(is_active)))
            if not is_active:
                repo.delete_user_sessions(self.db, user_id)
        if password is not None:
            self.set_password(user_id, password, must_change=True)
        return public_user(repo.get_user(self.db, user_id) or {})

    def delete_user(self, user_id: str, *, acting_user_id: str | None) -> None:
        user = repo.get_user(self.db, user_id)
        if user is None:
            raise AuthError("Benutzer nicht gefunden.")
        if acting_user_id == user_id:
            raise AuthError("Das eigene Konto kann nicht gelöscht werden.")
        if str(user["role"]) == ROLE_ADMIN:
            self._ensure_not_last_admin(user_id)
        repo.delete_user(self.db, user_id)
        logger.info("Benutzer gelöscht: %s", user.get("username"))

    def _ensure_not_last_admin(self, user_id: str) -> None:
        if repo.count_users(self.db, role=ROLE_ADMIN) <= 1:
            raise AuthError("Der letzte Admin kann nicht entzogen/gelöscht werden.")

    # -- Anmeldung -----------------------------------------------------------
    def _note_failed_attempt(self, user: dict[str, Any]) -> None:
        """Fehlversuch zählen und ggf. das Konto zeitweise sperren."""
        attempts = int(user.get("failed_attempts") or 0) + 1
        fields: dict[str, Any] = {"failed_attempts": attempts}
        if attempts >= self.settings.login_max_failed_attempts:
            fields["locked_until"] = (
                utcnow() + timedelta(minutes=self.settings.login_lock_minutes)
            ).isoformat(timespec="seconds")
            fields["failed_attempts"] = 0
            logger.warning("Konto gesperrt nach Fehlversuchen: %s", user.get("username"))
        repo.update_user(self.db, str(user["id"]), **fields)

    def login(
        self,
        username: str,
        password: str,
        *,
        totp_code: str | None = None,
    ) -> tuple[dict[str, Any], str, str]:
        """Prüft Zugangsdaten (inkl. optionalem 2FA) und legt eine Sitzung an.

        **Passwortlose** Konten können sich hier nicht anmelden – dafür dient
        der Passkey-Login.
        """
        user = repo.get_user_by_name(self.db, username)
        if user is None:
            verify_password(_DUMMY_HASH, password or "")  # Antwortzeit angleichen
            raise AuthError("Benutzername oder Passwort falsch.")
        locked_until = user.get("locked_until")
        if locked_until and str(locked_until) > utcnow().isoformat(timespec="seconds"):
            # Keine Auskunft über den Kontozustand (verhindert Enumeration);
            # der Grund bleibt im Log nachvollziehbar.
            logger.warning("Anmeldung für gesperrtes Konto: %s", user.get("username"))
            raise AuthError("Benutzername oder Passwort falsch.")
        if not bool(user.get("is_active", 1)):
            logger.warning("Anmeldung für deaktiviertes Konto: %s", user.get("username"))
            raise AuthError("Benutzername oder Passwort falsch.")

        if str(user.get("auth_mode") or AUTH_MODE_PASSWORD) == AUTH_MODE_PASSWORDLESS:
            # Passwortloses Konto: der Passwortweg ist gesperrt (kein Passwort).
            verify_password(_DUMMY_HASH, password or "")  # Antwortzeit angleichen
            logger.warning("Passwort-Login für passwortloses Konto: %s", user.get("username"))
            raise AuthError("Benutzername oder Passwort falsch.")

        if not verify_password(str(user["password_hash"]), password or ""):
            self._note_failed_attempt(user)
            raise AuthError("Benutzername oder Passwort falsch.")

        # Zweiter Faktor: TOTP (falls aktiviert) **oder** Hardware-Schlüssel
        # (falls registriert). So bleiben auch Clients ohne WebAuthn (PC/Mobile)
        # nutzbar, solange TOTP gesetzt ist.
        totp_enabled = bool(user.get("totp_enabled"))
        has_webauthn = (
            repo.count_webauthn_credentials_by_usage(
                self.db, str(user["id"]), USAGE_SECOND_FACTOR
            )
            > 0
        )
        code = str(totp_code or "").strip()
        if totp_enabled and code:
            if not totp_util.verify(self._totp_secret(user), code):
                self._note_failed_attempt(user)
                raise AuthError("2FA-Code ist ungültig.")
        elif has_webauthn:
            # Passwort (ggf. + kein TOTP-Code) korrekt – Hardware-Schlüssel ist
            # der nächste Schritt (kein Fehlversuch).
            repo.update_user(
                self.db, str(user["id"]), failed_attempts=0, locked_until=None
            )
            raise WebAuthnRequired(str(user["id"]))
        elif totp_enabled:
            # Passwort war korrekt: ein fehlender Code darf das Konto nicht
            # sperren (das 2FA-Feld erscheint erst nach der Fehlermeldung).
            repo.update_user(
                self.db,
                str(user["id"]),
                failed_attempts=0,
                locked_until=None,
            )
            raise TotpRequired("2FA-Code erforderlich.")

        if password_needs_rehash(str(user["password_hash"])):
            repo.update_user(self.db, str(user["id"]), password_hash=hash_password(password))
        repo.update_user(
            self.db,
            str(user["id"]),
            failed_attempts=0,
            locked_until=None,
            last_login=utcnow().isoformat(timespec="seconds"),
        )
        token, csrf = self._start_session(str(user["id"]))
        fresh = repo.get_user(self.db, str(user["id"])) or user
        return public_user(fresh), token, csrf

    def disable_passwordless(
        self,
        user_id: str,
        *,
        new_password: str,
        keep_as_second_factor: bool,
        revoke_sessions: bool = False,
    ) -> dict[str, Any]:
        """Passwortlose Anmeldung entfernen und ein (neues) Passwort setzen.

        ``keep_as_second_factor=True`` stuft die Passkeys zu 2FA-Schlüsseln um,
        sonst werden sie gelöscht. Danach ist wieder der Passwort-Login aktiv.
        """
        user = repo.get_user(self.db, user_id)
        if user is None:
            raise AuthError("Benutzer nicht gefunden.")
        if str(user.get("auth_mode") or AUTH_MODE_PASSWORD) != AUTH_MODE_PASSWORDLESS:
            raise AuthError("Die passwortlose Anmeldung ist für dieses Konto nicht aktiv.")
        clean = validate_password(new_password)
        rows = repo.list_webauthn_credentials_by_usage(
            self.db, user_id, USAGE_PASSWORDLESS
        )
        if keep_as_second_factor:
            for row in rows:
                repo.update_webauthn_credential(
                    self.db, str(row["id"]), usage=USAGE_SECOND_FACTOR
                )
        else:
            for row in rows:
                repo.delete_webauthn_credential(self.db, str(row["id"]))
        repo.update_user(
            self.db,
            user_id,
            password_hash=hash_password(clean),
            auth_mode=AUTH_MODE_PASSWORD,
            must_change_password=0,
            failed_attempts=0,
            locked_until=None,
        )
        if revoke_sessions:
            repo.delete_user_sessions(self.db, user_id)
        logger.warning(
            "Passwortlose Anmeldung deaktiviert: %s (Passkeys %s)",
            user.get("username"),
            "als 2FA behalten" if keep_as_second_factor else "gelöscht",
        )
        return public_user(repo.get_user(self.db, user_id) or {})

    # -- Zwei-Faktor (TOTP) --------------------------------------------------
    def _totp_secret(self, user: dict[str, Any]) -> str:
        """Entsiegelten TOTP-Secret lesen (leer, wenn nicht eingerichtet)."""
        value = str(user.get("totp_secret") or "")
        if not value:
            return ""
        try:
            opened = self.db.codec.open(
                "users", "totp_secret", value, owner_id=str(user["id"])
            )
        except CryptoError as exc:
            raise AuthError(
                "2FA-Secret kann nicht gelesen werden (Schlüssel fehlt?)."
            ) from exc
        return str(opened or "")

    def _store_totp_secret(self, user_id: str, secret: str) -> None:
        sealed = self.db.codec.seal(
            "users", "totp_secret", secret, owner_id=str(user_id)
        )
        repo.update_user(self.db, user_id, totp_secret=str(sealed or ""))

    def totp_status(self, user_id: str) -> dict[str, Any]:
        user = repo.get_user(self.db, user_id)
        if user is None:
            raise AuthError("Benutzer nicht gefunden.")
        return {
            "enabled": bool(user.get("totp_enabled")),
            "confirmed_at": user.get("totp_confirmed_at") or "",
        }

    def start_totp(self, user_id: str, username: str) -> dict[str, Any]:
        """Neues Secret erzeugen und (noch deaktiviert) speichern."""
        user = repo.get_user(self.db, user_id)
        if user is None:
            raise AuthError("Benutzer nicht gefunden.")
        if bool(user.get("totp_enabled")):
            raise AuthError(
                "2FA ist bereits aktiv – zum Ändern zuerst deaktivieren."
            )
        secret = totp_util.generate_secret()
        self._store_totp_secret(user_id, secret)
        repo.update_user(
            self.db, user_id, totp_enabled=0, totp_confirmed_at=""
        )
        uri = totp_util.provisioning_uri(secret, username or str(user["username"]))
        return {
            "secret": secret,
            "uri": uri,
            "qr_svg": totp_util.qr_svg(uri),
            "enabled": False,
        }

    def enable_totp(self, user_id: str, code: str) -> dict[str, Any]:
        user = repo.get_user(self.db, user_id)
        if user is None:
            raise AuthError("Benutzer nicht gefunden.")
        secret = self._totp_secret(user)
        if not secret:
            raise AuthError("Bitte zuerst die 2FA-Einrichtung starten.")
        if not totp_util.verify(secret, code or ""):
            raise AuthError("2FA-Code ist ungültig.")
        confirmed_at = utcnow().isoformat(timespec="seconds")
        repo.update_user(
            self.db, user_id, totp_enabled=1, totp_confirmed_at=confirmed_at
        )
        logger.info("2FA aktiviert: %s", user.get("username"))
        return {"enabled": True, "confirmed_at": confirmed_at}

    def disable_totp(
        self, user_id: str, password: str, code: str | None = None
    ) -> dict[str, Any]:
        user = repo.get_user(self.db, user_id)
        if user is None:
            raise AuthError("Benutzer nicht gefunden.")
        if not verify_password(str(user["password_hash"]), password or ""):
            raise AuthError("Passwort ist falsch.")
        if bool(user.get("totp_enabled")) and not totp_util.verify(
            self._totp_secret(user), code or ""
        ):
            raise AuthError("2FA-Code ist ungültig.")
        repo.update_user(
            self.db, user_id, totp_secret="", totp_enabled=0, totp_confirmed_at=""
        )
        logger.warning("2FA deaktiviert: %s", user.get("username"))
        return {"enabled": False}

    def reset_totp(self, user_id: str) -> dict[str, Any]:
        """Admin-Reset: 2FA entfernen (z. B. Gerät verloren)."""
        user = repo.get_user(self.db, user_id)
        if user is None:
            raise AuthError("Benutzer nicht gefunden.")
        repo.update_user(
            self.db, user_id, totp_secret="", totp_enabled=0, totp_confirmed_at=""
        )
        repo.delete_user_sessions(self.db, user_id)
        logger.warning("2FA durch Admin zurückgesetzt: %s", user.get("username"))
        return public_user(repo.get_user(self.db, user_id) or {})

    # -- Hardware-Schlüssel (FIDO2/WebAuthn) --------------------------------
    @staticmethod
    def _webauthn_public(row: dict[str, Any]) -> dict[str, Any]:
        return {
            "id": str(row.get("id")),
            "label": str(row.get("label") or ""),
            "transports": str(row.get("transports") or ""),
            "usage": str(row.get("usage") or USAGE_SECOND_FACTOR),
            "created_at": str(row.get("created_at") or ""),
            "last_used_at": str(row.get("last_used_at") or ""),
        }

    def list_webauthn(self, user_id: str) -> dict[str, Any]:
        rows = repo.list_webauthn_credentials(self.db, user_id)
        return {
            "enabled": bool(rows),
            "credentials": [self._webauthn_public(row) for row in rows],
        }

    def _verify_password_for_sensitive(
        self, user: dict[str, Any], password: str | None, totp_code: str | None
    ) -> None:
        """Passwort-/2FA-Re-Auth für heikle Änderungen (z. B. Schlüssel anlegen).

        Passwortlose Konten haben kein Passwort – dort genügt die Passkey-Sitzung.
        """
        if str(user.get("auth_mode") or AUTH_MODE_PASSWORD) == AUTH_MODE_PASSWORDLESS:
            return
        if not verify_password(str(user.get("password_hash") or ""), password or ""):
            raise AuthError("Passwort ist falsch.")
        if bool(user.get("totp_enabled")):
            if not totp_util.verify(self._totp_secret(user), str(totp_code or "")):
                raise AuthError("2FA-Code ist ungültig.")

    def start_webauthn_registration(
        self,
        user_id: str,
        username: str,
        rp_id: str,
        *,
        usage: str = USAGE_SECOND_FACTOR,
        password: str | None = None,
        totp_code: str | None = None,
    ) -> dict[str, Any]:
        """Registrierung starten (als 2FA-Schlüssel oder als Passkey).

        Vor dem Ausstellen der Challenge wird das Passwort (und ggf. der
        2FA-Code) erneut verlangt; passwortlose Konten bestätigen über den
        bestehenden Passkey.
        """
        user = repo.get_user(self.db, user_id)
        if user is None:
            raise AuthError("Benutzer nicht gefunden.")
        mode = str(user.get("auth_mode") or AUTH_MODE_PASSWORD)
        if usage not in {USAGE_SECOND_FACTOR, USAGE_PASSWORDLESS}:
            raise AuthError("Unbekannter Verwendungszweck.")
        if usage == USAGE_SECOND_FACTOR and mode == AUTH_MODE_PASSWORDLESS:
            raise AuthError(
                "Passwortlose Konten haben keinen zweiten Faktor. Zuerst die "
                "passwortlose Anmeldung deaktivieren."
            )
        self._verify_password_for_sensitive(user, password, totp_code)
        rows = repo.list_webauthn_credentials(self.db, user_id)
        server = webauthn_util.build_server(rp_id)
        options, state = webauthn_util.register_begin(
            server,
            {"id": user_id, "username": username},
            webauthn_util.credentials_from_rows(rows),
            passwordless=(usage == USAGE_PASSWORDLESS),
        )
        repo.purge_expired_webauthn_challenges(self.db, utcnow().isoformat(timespec="seconds"))
        challenge_id = repo.create_webauthn_challenge(
            self.db,
            user_id=user_id,
            purpose="register",
            state={"fido": state, "usage": usage},
            ttl_seconds=webauthn_util.CHALLENGE_TTL,
        )
        return {"challenge_id": challenge_id, "options": options, "usage": usage}

    def finish_webauthn_registration(
        self,
        user_id: str,
        challenge_id: str,
        response: dict[str, Any],
        label: str,
        rp_id: str,
    ) -> dict[str, Any]:
        stored = self._consume_webauthn_challenge(challenge_id, "register", user_id=user_id)
        fido_state = stored.get("fido") if isinstance(stored.get("fido"), dict) else stored
        usage = str(stored.get("usage") or USAGE_SECOND_FACTOR)
        server = webauthn_util.build_server(rp_id)
        credential = webauthn_util.register_complete(server, fido_state, response)
        row = webauthn_util.credential_to_row(credential)
        existing = repo.get_webauthn_credential_by_credential_id(
            self.db, row["credential_id"]
        )
        converted = False
        if existing is not None:
            if str(existing.get("user_id")) != str(user_id):
                raise AuthError(
                    "Dieser Hardware-Schlüssel ist bereits bei einem anderen Konto registriert."
                )
            existing_usage = str(existing.get("usage") or USAGE_SECOND_FACTOR)
            if usage == USAGE_PASSWORDLESS and existing_usage == USAGE_SECOND_FACTOR:
                # Derselbe Schlüssel war schon als 2FA registriert -> umstellen.
                repo.update_webauthn_credential(
                    self.db,
                    str(existing["id"]),
                    public_key=row["public_key"],
                    aaguid=row["aaguid"],
                    sign_count=0,
                    usage=USAGE_PASSWORDLESS,
                    label=(label or str(existing.get("label") or "") or "Passkey"),
                )
                created = repo.get_webauthn_credential(self.db, str(existing["id"])) or {}
                converted = True
            else:
                raise AuthError("Dieser Hardware-Schlüssel ist bereits registriert.")
        else:
            created = repo.create_webauthn_credential(
                self.db,
                user_id=user_id,
                credential_id=row["credential_id"],
                public_key=row["public_key"],
                aaguid=row["aaguid"],
                label=label
                or ("Passkey" if usage == USAGE_PASSWORDLESS else "Hardware-Schlüssel"),
                usage=usage,
            )
        logger.info("Hardware-Schlüssel registriert: %s (%s)", user_id, usage)
        result = self._webauthn_public(created)
        result["converted"] = converted

        result["switched"] = False
        if usage == USAGE_PASSWORDLESS:
            user = repo.get_user(self.db, user_id) or {}
            switching = (
                str(user.get("auth_mode") or AUTH_MODE_PASSWORD)
                != AUTH_MODE_PASSWORDLESS
            )
            result["switched"] = switching
            if switching:
                # Konto wird passwortlos: Passwort entwerten. Es gibt keine
                # Wiederherstellungscodes; im Notfall hilft nur der Admin-Reset.
                repo.update_user(
                    self.db,
                    user_id,
                    auth_mode=AUTH_MODE_PASSWORDLESS,
                    password_hash="",
                    must_change_password=0,
                    failed_attempts=0,
                    locked_until=None,
                )
            result["auth_mode"] = AUTH_MODE_PASSWORDLESS
        return result

    # -- Zweiter Faktor per Hardware-Schlüssel (nach dem Passwort) ----------
    def begin_webauthn_login(self, user_id: str, rp_id: str) -> dict[str, Any]:
        rows = repo.list_webauthn_credentials_by_usage(
            self.db, user_id, USAGE_SECOND_FACTOR
        )
        if not rows:
            raise AuthError("Kein Hardware-Schlüssel registriert.")
        server = webauthn_util.build_server(rp_id)
        options, state = webauthn_util.authenticate_begin(
            server, webauthn_util.credentials_from_rows(rows)
        )
        repo.purge_expired_webauthn_challenges(self.db, utcnow().isoformat(timespec="seconds"))
        challenge_id = repo.create_webauthn_challenge(
            self.db,
            user_id=user_id,
            purpose="login",
            state=state,
            ttl_seconds=webauthn_util.CHALLENGE_TTL,
        )
        return {"challenge_id": challenge_id, "options": options}

    def finish_webauthn_login(
        self, challenge_id: str, response: dict[str, Any], rp_id: str
    ) -> tuple[dict[str, Any], str, str]:
        state = self._consume_webauthn_challenge(challenge_id, "login")
        challenge_user = str(state.pop("_user_id", "") or "")
        user = repo.get_user(self.db, challenge_user)
        if user is None or not bool(user.get("is_active", 1)):
            raise AuthError("Anmeldung fehlgeschlagen.")
        user_id = str(user["id"])
        rows = repo.list_webauthn_credentials_by_usage(
            self.db, user_id, USAGE_SECOND_FACTOR
        )
        server = webauthn_util.build_server(rp_id)
        try:
            credential, counter = webauthn_util.authenticate_complete(
                server, state, webauthn_util.credentials_from_rows(rows), response
            )
        except webauthn_util.WebAuthnError as exc:
            raise AuthError(str(exc)) from exc
        row = repo.get_webauthn_credential_by_credential_id(
            self.db, webauthn_util.credential_to_row(credential)["credential_id"]
        )
        if row is None or str(row.get("user_id")) != user_id:
            raise AuthError("Unbekannter Hardware-Schlüssel.")
        previous = int(row.get("sign_count") or 0)
        # Zähler steigt normalerweise; 0 = Authenticator zählt nicht.
        if previous and counter and counter <= previous:
            logger.warning("WebAuthn-Zähler nicht monoton – möglicher Replay: %s", user_id)
            raise AuthError("Hardware-Schlüssel ungültig (Sicherheitszähler).")
        repo.update_webauthn_credential(
            self.db,
            str(row["id"]),
            sign_count=counter or previous,
            last_used_at=utcnow().isoformat(timespec="seconds"),
        )
        repo.update_user(
            self.db,
            user_id,
            failed_attempts=0,
            locked_until=None,
            last_login=utcnow().isoformat(timespec="seconds"),
        )
        token, csrf = self._start_session(user_id)
        fresh = repo.get_user(self.db, user_id) or user
        return public_user(fresh), token, csrf

    # -- Passwortloser Login (Passkeys) -------------------------------------
    def begin_passwordless_login(self, username: str, rp_id: str) -> dict[str, Any]:
        """Passkey-Anmeldung starten.

        Der **Benutzername ist Pflicht**: nur so werden dem Gerät gezielt die
        Passkeys dieses Kontos angeboten (mehrere Personen können dasselbe Gerät
        nutzen). Unbekannter Benutzer oder kein Passkey -> generischer Fehler,
        kein Rückfall auf die Geräteauswahl.
        """
        name = (username or "").strip()
        if not name:
            raise AuthError("Bitte den Benutzernamen eingeben.")
        user = repo.get_user_by_name(self.db, name)
        if user is None or not bool(user.get("is_active", 1)):
            raise AuthError("Passkey-Anmeldung nicht möglich.")
        if str(user.get("auth_mode") or AUTH_MODE_PASSWORD) != AUTH_MODE_PASSWORDLESS:
            raise AuthError("Für dieses Konto ist die passwortlose Anmeldung nicht aktiv.")
        user_id = str(user["id"])
        rows = repo.list_webauthn_credentials_by_usage(
            self.db, user_id, USAGE_PASSWORDLESS
        )
        if not rows:
            raise AuthError("Für dieses Konto ist kein Passkey registriert.")
        server = webauthn_util.build_server(rp_id)
        options, state = webauthn_util.authenticate_begin_passwordless(
            server, webauthn_util.credentials_from_rows(rows)
        )
        repo.purge_expired_webauthn_challenges(self.db, utcnow().isoformat(timespec="seconds"))
        challenge_id = repo.create_webauthn_challenge(
            self.db,
            user_id=user_id,
            purpose="passwordless",
            state=state,
            ttl_seconds=webauthn_util.CHALLENGE_TTL,
        )
        return {"challenge_id": challenge_id, "options": options}

    def finish_passwordless_login(
        self, challenge_id: str, response: dict[str, Any], rp_id: str
    ) -> tuple[dict[str, Any], str, str]:
        state = self._consume_webauthn_challenge(challenge_id, "passwordless")
        hint = str(state.pop("_user_id", "") or "")
        if not hint:
            raise AuthError("Bitte den Benutzernamen eingeben.")
        user = repo.get_user(self.db, hint)
        if user is None or not bool(user.get("is_active", 1)):
            raise AuthError("Anmeldung fehlgeschlagen.")
        if str(user.get("auth_mode") or AUTH_MODE_PASSWORD) != AUTH_MODE_PASSWORDLESS:
            raise AuthError("Für dieses Konto ist die passwortlose Anmeldung nicht aktiv.")
        user_id = str(user["id"])
        rows = repo.list_webauthn_credentials_by_usage(
            self.db, user_id, USAGE_PASSWORDLESS
        )
        server = webauthn_util.build_server(rp_id)
        try:
            credential, counter = webauthn_util.authenticate_complete(
                server, state, webauthn_util.credentials_from_rows(rows), response
            )
        except webauthn_util.WebAuthnError as exc:
            raise AuthError(str(exc)) from exc
        row = repo.get_webauthn_credential_by_credential_id(
            self.db, webauthn_util.credential_to_row(credential)["credential_id"]
        )
        if (
            row is None
            or str(row.get("user_id") or "") != user_id
            or str(row.get("usage") or USAGE_SECOND_FACTOR) != USAGE_PASSWORDLESS
        ):
            raise AuthError("Unbekannter Passkey.")
        previous = int(row.get("sign_count") or 0)
        if previous and counter and counter <= previous:
            logger.warning("WebAuthn-Zähler nicht monoton – möglicher Replay: %s", user_id)
            raise AuthError("Passkey ungültig (Sicherheitszähler).")
        repo.update_webauthn_credential(
            self.db,
            str(row["id"]),
            sign_count=counter or previous,
            last_used_at=utcnow().isoformat(timespec="seconds"),
        )
        repo.update_user(
            self.db,
            user_id,
            failed_attempts=0,
            locked_until=None,
            last_login=utcnow().isoformat(timespec="seconds"),
        )
        token, csrf = self._start_session(user_id)
        return public_user(user), token, csrf

    def _consume_webauthn_challenge(
        self, challenge_id: str, purpose: str, *, user_id: str | None = None
    ) -> dict[str, Any]:
        """Challenge laden, prüfen und einmalig verbrauchen (löscht sie)."""
        challenge = repo.get_webauthn_challenge(self.db, challenge_id)
        if challenge is None or str(challenge.get("purpose")) != purpose:
            raise AuthError("Die Anfrage ist abgelaufen – bitte erneut versuchen.")
        if user_id is not None and str(challenge.get("user_id") or "") != str(user_id):
            raise AuthError("Die Anfrage passt nicht zum Konto.")
        if str(challenge.get("expires_at") or "") < utcnow().isoformat(timespec="seconds"):
            repo.delete_webauthn_challenge(self.db, challenge_id)
            raise AuthError("Die Anfrage ist abgelaufen – bitte erneut versuchen.")
        # Einmalig: sofort löschen (schützt vor Wiederverwendung).
        repo.delete_webauthn_challenge(self.db, challenge_id)
        try:
            state = json.loads(str(challenge.get("state") or "{}"))
        except ValueError as exc:
            raise AuthError("Ungültige Anfrage.") from exc
        if purpose in {"login", "passwordless"}:
            state["_user_id"] = str(challenge.get("user_id") or "")
        return state

    def delete_webauthn_credential(self, user_id: str, identifier: str) -> None:
        row = repo.get_webauthn_credential(self.db, identifier)
        if row is None or str(row.get("user_id")) != str(user_id):
            raise AuthError("Hardware-Schlüssel nicht gefunden.")
        if str(row.get("usage") or USAGE_SECOND_FACTOR) == USAGE_PASSWORDLESS:
            remaining = repo.count_webauthn_credentials_by_usage(
                self.db, user_id, USAGE_PASSWORDLESS
            )
            if remaining <= 1:
                raise AuthError(
                    "Der letzte Passkey kann nicht entfernt werden – sonst wäre keine "
                    "Anmeldung mehr möglich. Stattdessen „Passwortlos deaktivieren“ "
                    "nutzen (oder den Admin um einen Kontoreset bitten)."
                )
        repo.delete_webauthn_credential(self.db, identifier)

    def rename_webauthn_credential(self, user_id: str, identifier: str, label: str) -> dict[str, Any]:
        row = repo.get_webauthn_credential(self.db, identifier)
        if row is None or str(row.get("user_id")) != str(user_id):
            raise AuthError("Hardware-Schlüssel nicht gefunden.")
        repo.update_webauthn_credential(self.db, identifier, label=str(label or ""))
        return self._webauthn_public(repo.get_webauthn_credential(self.db, identifier) or {})

    def reset_webauthn(self, user_id: str) -> dict[str, Any]:
        """Admin-Reset: alle Hardware-Schlüssel eines Kontos entfernen."""
        user = repo.get_user(self.db, user_id)
        if user is None:
            raise AuthError("Benutzer nicht gefunden.")
        if str(user.get("auth_mode") or AUTH_MODE_PASSWORD) == AUTH_MODE_PASSWORDLESS:
            raise AuthError(
                "Für passwortlose Konten zuerst die passwortlose Anmeldung deaktivieren "
                "(dabei wird ein neues Passwort gesetzt)."
            )
        removed = repo.delete_webauthn_credentials_for_user(self.db, user_id)
        repo.delete_user_sessions(self.db, user_id)
        logger.warning(
            "Hardware-Schlüssel durch Admin zurückgesetzt: %s (%d)", user.get("username"), removed
        )
        return public_user(repo.get_user(self.db, user_id) or {})

    def reset_account(self, user_id: str, new_password: str) -> dict[str, Any]:
        """Admin-Reset: Konto vollständig wiederherstellen (Notfallweg).

        Entfernt alle Hardware-Schlüssel und 2FA, setzt ein neues Startpasswort
        (Wechselpflicht beim nächsten Login) und widerruft alle Anmeldungen. Das
        Konto ist danach wieder per Passwort erreichbar. Es gibt **keine**
        Wiederherstellungscodes – nur dieser Admin-Reset.
        """
        user = repo.get_user(self.db, user_id)
        if user is None:
            raise AuthError("Benutzer nicht gefunden.")
        clean = validate_password(new_password)
        webauthn_removed = repo.delete_webauthn_credentials_for_user(self.db, user_id)
        sessions_revoked = repo.count_user_sessions(self.db, user_id)
        repo.update_user(
            self.db,
            user_id,
            password_hash=hash_password(clean),
            auth_mode=AUTH_MODE_PASSWORD,
            totp_secret="",
            totp_enabled=0,
            totp_confirmed_at="",
            must_change_password=1,
            failed_attempts=0,
            locked_until=None,
            is_active=1,
        )
        repo.delete_user_sessions(self.db, user_id)
        repo.record_activity(
            self.db,
            user_id=user_id,
            kind="account_full_reset",
            details={
                "by_admin": True,
                "window": {"limit": ACTIVITY_DEFAULT_LIMIT, "days": ACTIVITY_WINDOW_DAYS},
                # Zustand vor/nach dem Reset (nie das Passwort selbst).
                "before": "users.state_2fa_on" if bool(user.get("totp_enabled")) else "users.state_2fa_off",
                "after": "users.state_account_reset",
            },
        )
        logger.warning("Konto durch Admin zurückgesetzt: %s", user.get("username"))
        return {
            "user": public_user(repo.get_user(self.db, user_id) or {}),
            "webauthn_removed": webauthn_removed,
            "sessions_revoked": sessions_revoked,
        }

    # -- Geräte-Anmeldung (RFC 8628) ----------------------------------------
    @staticmethod
    def _new_user_code() -> str:
        raw = "".join(secrets.choice(_DEVICE_USER_CODE_ALPHABET) for _ in range(8))
        return f"{raw[:4]}-{raw[4:]}"

    @staticmethod
    def _normalize_user_code(value: str) -> str:
        """User-Code vereinheitlichen (Großbuchstaben; Bindestrich optional)."""
        text = "".join(ch for ch in str(value or "").upper() if ch.isalnum())
        if len(text) == 8:
            return f"{text[:4]}-{text[4:]}"
        return str(value or "").strip().upper()

    @staticmethod
    def _seconds_since(stamp: str) -> float | None:
        try:
            then = datetime.fromisoformat(stamp)
        except (TypeError, ValueError):
            return None
        return (utcnow() - then).total_seconds()

    def start_device_authorization(self, client_name: str = "") -> dict[str, Any]:
        """Neue Geräte-Anmeldung anlegen (App zeigt den Code, Browser bestätigt)."""
        now = utcnow()
        now_iso = now.isoformat(timespec="seconds")
        repo.purge_expired_device_authorizations(self.db, now_iso)
        device_code = secrets.token_urlsafe(32)
        user_code = self._new_user_code()
        for _ in range(5):  # Kollisionen sind unwahrscheinlich, aber möglich.
            if repo.get_device_authorization_by_user_code(self.db, user_code) is None:
                break
            user_code = self._new_user_code()
        repo.create_device_authorization(
            self.db,
            device_code_hash=token_digest(device_code),
            user_code=user_code,
            expires_at=(
                now + timedelta(seconds=DEVICE_CODE_TTL_SECONDS)
            ).isoformat(timespec="seconds"),
            interval_seconds=DEVICE_POLL_INTERVAL_SECONDS,
            client_name=client_name,
        )
        return {
            "device_code": device_code,
            "user_code": user_code,
            "expires_in": DEVICE_CODE_TTL_SECONDS,
            "interval": DEVICE_POLL_INTERVAL_SECONDS,
        }

    def approve_device_authorization(
        self, user_code: str, user_id: str, *, approve: bool = True
    ) -> dict[str, Any]:
        """Bestätigung aus dem Browser: Code einem Konto zuordnen (oder ablehnen)."""
        code = self._normalize_user_code(user_code)
        row = repo.get_device_authorization_by_user_code(self.db, code)
        if row is None:
            raise AuthError(
                "Der Code ist unbekannt – bitte in der App einen neuen Code holen."
            )
        if str(row.get("expires_at") or "") < utcnow().isoformat(timespec="seconds"):
            repo.delete_device_authorization(self.db, str(row["device_code_hash"]))
            raise AuthError("Der Code ist abgelaufen – bitte in der App neu starten.")
        status = "approved" if approve else "denied"
        repo.update_device_authorization(
            self.db, str(row["device_code_hash"]), status=status, user_id=str(user_id)
        )
        logger.info("Geräte-Anmeldung %s: %s", status, code)
        return {"status": status, "user_code": code}

    def poll_device_authorization(self, device_code: str) -> dict[str, Any]:
        """Abfrage der App: ``pending``/``slow_down``/``denied``/``expired``/``approved``."""
        digest = token_digest((device_code or "").strip())
        row = repo.get_device_authorization(self.db, digest)
        if row is None:
            return {"status": "expired"}
        now = utcnow()
        now_iso = now.isoformat(timespec="seconds")
        if str(row.get("expires_at") or "") < now_iso:
            repo.delete_device_authorization(self.db, digest)
            return {"status": "expired"}
        status = str(row.get("status") or "pending")
        if status == "denied":
            repo.delete_device_authorization(self.db, digest)
            return {"status": "denied"}
        if status != "approved":
            interval = int(row.get("interval_seconds") or DEVICE_POLL_INTERVAL_SECONDS)
            elapsed = self._seconds_since(str(row.get("last_poll_at") or ""))
            if elapsed is not None and elapsed < interval:
                return {"status": "slow_down", "interval": interval}
            repo.update_device_authorization(self.db, digest, last_poll_at=now_iso)
            return {"status": "pending"}
        user_id = str(row.get("user_id") or "")
        user = repo.get_user(self.db, user_id) if user_id else None
        if user is None or not bool(user.get("is_active", 1)):
            repo.delete_device_authorization(self.db, digest)
            return {"status": "expired"}
        # Einmalig: Eintrag sofort entfernen, dann die Sitzung anlegen.
        repo.delete_device_authorization(self.db, digest)
        token, _csrf = self._start_session(user_id)
        repo.update_user(
            self.db,
            user_id,
            failed_attempts=0,
            locked_until=None,
            last_login=now_iso,
        )
        return {
            "status": "approved",
            "token": token,
            "user": public_user(repo.get_user(self.db, user_id) or user),
        }

    def _start_session(self, user_id: str) -> tuple[str, str]:
        now = utcnow()
        token = secrets.token_urlsafe(32)
        csrf = secrets.token_urlsafe(24)
        repo.create_auth_session(
            self.db,
            token_hash=token_digest(token),
            user_id=user_id,
            csrf_token=csrf,
            expires_at=(now + timedelta(hours=self.settings.session_ttl_hours)).isoformat(
                timespec="seconds"
            ),
            idle_expires_at=(
                now + timedelta(minutes=self.settings.session_idle_minutes)
            ).isoformat(timespec="seconds"),
        )
        return token, csrf

    def user_for_token(self, token: str) -> dict[str, Any] | None:
        """Löst ein Sitzungs-Token auf (prüft Ablauf/Untätigkeit, verlängert idle)."""
        if not token:
            return None
        digest = token_digest(token)
        session = repo.get_auth_session(self.db, digest)
        if session is None:
            return None
        now = utcnow()
        now_iso = now.isoformat(timespec="seconds")
        if str(session["expires_at"]) < now_iso or str(session["idle_expires_at"]) < now_iso:
            repo.delete_auth_session(self.db, digest)
            return None
        user = repo.get_user(self.db, str(session["user_id"]))
        if user is None or not bool(user.get("is_active", 1)):
            repo.delete_auth_session(self.db, digest)
            return None
        # Untätigkeitsfrist verlängern – aber höchstens einmal pro Minute
        # schreiben (die UI pollt alle 1,5 s).
        extend_until = now + timedelta(minutes=self.settings.session_idle_minutes)
        if str(session["idle_expires_at"]) < (
            extend_until - timedelta(minutes=1)
        ).isoformat(timespec="seconds"):
            repo.touch_auth_session(
                self.db, digest, extend_until.isoformat(timespec="seconds")
            )
        payload = public_user(user)
        payload["csrf_token"] = str(session["csrf_token"])
        return payload

    def logout(self, token: str) -> None:
        if token:
            repo.delete_auth_session(self.db, token_digest(token))

    def purge_expired(self) -> int:
        now_iso = utcnow().isoformat(timespec="seconds")
        removed = repo.purge_expired_auth_sessions(self.db, now_iso)
        repo.purge_expired_device_authorizations(self.db, now_iso)
        # Anmeldeverlauf begrenzen (Standard: 180 Tage) – verhindert unbegrenztes
        # Wachstum; die Anzeige ist ohnehin auf die letzten Einträge begrenzt.
        cutoff = (utcnow() - timedelta(days=180)).isoformat(timespec="seconds")
        repo.purge_login_events(self.db, cutoff)
        # Aktivitätsprotokoll ebenfalls begrenzen (nur die Anzeige-Aufbewahrung;
        # das Audit-Log wird nie gelöscht).
        repo.purge_user_activity(self.db, cutoff)
        return removed


__all__ = [
    "AUTH_MODE_PASSWORD",
    "AUTH_MODE_PASSWORDLESS",
    "AuthError",
    "AuthService",
    "CSRF_COOKIE",
    "CSRF_HEADER",
    "MIN_PASSWORD_LENGTH",
    "ROLE_ADMIN",
    "ROLE_USER",
    "SESSION_COOKIE",
    "TotpRequired",
    "USAGE_PASSWORDLESS",
    "USAGE_SECOND_FACTOR",
    "WebAuthnRequired",
    "hash_password",
    "password_needs_rehash",
    "public_user",
    "token_digest",
    "validate_password",
    "verify_password",
    "write_initial_password",
]
