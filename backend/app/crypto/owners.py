"""Envelope-Verschlüsselung pro Owner: User-KEK, DEK-Verpackung, Admin-Zugang.

Modell:

* Jede Datei/jeder Textwert bekommt einen **eigenen DEK** (32 Byte, AES-256-GCM).
* Der DEK wird mit dem **User-KEK** des Besitzers verpackt und neben dem
  Ciphertext gespeichert (Datei-Header bzw. Feld-Envelope). Im Envelope steht
  ``ver`` = Version des User-KEK (``u1``, ``u2`` …).
* Ein User-KEK ist zufällig und wird **zweifach** verpackt abgelegt:
  - ``kek_wrapped`` mit dem Master-KEK (normaler Serverbetrieb),
  - ``kek_admin_wrapped`` mit dem **separaten Admin-KEK** (Recovery/Support).
* Ein Admin, der auf fremde Daten zugreift, löst den Admin-Pfad aus – dabei
  wird **immer** ein Audit-Eintrag geschrieben (Pflicht).
* Rotation:
  - **Master-Key** rotieren ⇒ nur die KEK-Verpackungen erneuern
    (``rewrap_wrappers``); Nutzdaten und DEKs bleiben unverändert.
  - **User-KEK** rotieren ⇒ neuer zufälliger KEK, DEKs des Owners umverpacken
    (``rewrap_dek``); die Nutzdaten (Ciphertext) bleiben unverändert.
"""

from __future__ import annotations

import logging
import secrets
from typing import Any, Iterable

from . import envelope
from .audit import AuditLog
from .context import audit_once, current_actor
from .keys import CryptoError, Keyring

logger = logging.getLogger(__name__)

SYSTEM_OWNER = "system"
KEK_BYTES = 32
FIRST_KEK_VERSION = "u1"


def kek_aad(owner_id: str) -> str:
    return f"user-kek:{owner_id}"


def admin_kek_aad(owner_id: str) -> str:
    return f"admin-kek:{owner_id}"


def dek_aad(owner_id: str, scope: str) -> str:
    """AAD bindet den DEK an Owner und Objekt (Datei/Feld)."""
    return f"dek:{owner_id}:{scope}"


class KeyService:
    def __init__(
        self,
        db: Any,
        keyring: Keyring,
        admin_keyring: Keyring,
        audit: AuditLog,
    ) -> None:
        self.db = db
        self.keyring = keyring
        self.admin_keyring = admin_keyring
        self.audit = audit

    # -- Owner-Registry ------------------------------------------------------
    def record(self, owner_id: str) -> dict[str, Any]:
        """Aktuellen KEK-Zeiger des Owners laden (fehlende Owner werden angelegt)."""
        owner = str(owner_id or SYSTEM_OWNER)
        row = self.db.query_one("SELECT * FROM keyrings WHERE owner_id = ?", (owner,))
        return row if row is not None else self._create(owner)

    def _next_version(self, owner_id: str) -> str:
        rows = self.db.query(
            "SELECT kek_version FROM keyring_versions WHERE owner_id = ?", (owner_id,)
        )
        numbers = [
            int(str(row["kek_version"])[1:])
            for row in rows
            if str(row["kek_version"]).startswith("u") and str(row["kek_version"])[1:].isdigit()
        ]
        return f"u{max(numbers, default=1) + 1}"

    def _store_version(self, owner_id: str, version: str) -> None:
        """Neuen zufälligen User-KEK anlegen und (Master + Admin) verpackt ablegen."""
        kek = secrets.token_bytes(KEK_BYTES)
        wrapped = envelope.seal_key(
            self.keyring.kek,
            kek,
            aad=kek_aad(owner_id),
            version=self.keyring.active_version,
            kid=self.keyring.key_id,
        )
        admin_wrapped = envelope.seal_key(
            self.admin_keyring.kek,
            kek,
            aad=admin_kek_aad(owner_id),
            version=self.admin_keyring.active_version,
            kid=self.admin_keyring.key_id,
        )
        from ..utils import utcnow_iso

        self.db.execute(
            "INSERT OR REPLACE INTO keyring_versions (owner_id, kek_version, kek_wrapped,"
            " kek_admin_wrapped, created_at) VALUES (?, ?, ?, ?, ?)",
            (owner_id, version, wrapped, admin_wrapped, utcnow_iso()),
        )

    def _create(self, owner_id: str) -> dict[str, Any]:
        from ..utils import utcnow_iso

        version = FIRST_KEK_VERSION
        self._store_version(owner_id, version)
        now = utcnow_iso()
        self.db.execute(
            "INSERT OR IGNORE INTO keyrings (owner_id, kek_version, created_at, rotated_at)"
            " VALUES (?, ?, ?, '')",
            (owner_id, version, now),
        )
        row = self.db.query_one("SELECT * FROM keyrings WHERE owner_id = ?", (owner_id,))
        if row is None:  # pragma: no cover - paralleler Erstzugriff
            raise CryptoError(f"KEK für '{owner_id}' konnte nicht angelegt werden.")
        return row

    def ensure_all(self, owners: Iterable[str] | None = None) -> int:
        """System-, Benutzer- und Daten-Owner mit KEK ausstatten."""
        if owners is None:
            names = {SYSTEM_OWNER}
            names |= {str(row["id"]) for row in self.db.query("SELECT id FROM users")}
            names |= {
                str(row["user_id"])
                for row in self.db.query(
                    "SELECT DISTINCT user_id FROM sessions WHERE user_id IS NOT NULL"
                )
            }
            names |= {
                str(row["user_id"])
                for row in self.db.query(
                    "SELECT DISTINCT user_id FROM voice_profiles WHERE user_id IS NOT NULL"
                )
            }
        else:
            names = {str(name or SYSTEM_OWNER) for name in owners}
        created = 0
        for name in names:
            existing = self.db.query_one(
                "SELECT owner_id FROM keyrings WHERE owner_id = ?", (name,)
            )
            if existing is None:
                self._create(name)
                created += 1
        return created

    # -- KEK / DEK -----------------------------------------------------------
    def new_dek(self) -> bytes:
        """Zufälligen DEK für ein Objekt erzeugen."""
        return secrets.token_bytes(32)

    def _version_row(
        self, owner_id: str, version: str | None = None
    ) -> tuple[dict[str, Any], dict[str, Any], str]:
        owner = str(owner_id or SYSTEM_OWNER)
        pointer = self.record(owner)
        name = str(version or pointer.get("kek_version") or FIRST_KEK_VERSION)
        row = self.db.query_one(
            "SELECT * FROM keyring_versions WHERE owner_id = ? AND kek_version = ?",
            (owner, name),
        )
        if row is None:
            raise CryptoError(
                f"KEK-Version {name} für '{owner}' fehlt – Daten können nicht "
                "entschlüsselt werden."
            )
        return pointer, row, name

    def _owner_kek(
        self, owner_id: str, *, version: str | None = None, use_admin: bool = False
    ) -> tuple[bytes, str]:
        owner = str(owner_id or SYSTEM_OWNER)
        _pointer, row, name = self._version_row(owner, version)
        field = "kek_admin_wrapped" if use_admin else "kek_wrapped"
        wrapped = str(row.get(field) or "")
        if not wrapped:
            raise CryptoError(
                f"KEK {name} von '{owner}' ist nicht mit dem "
                + ("Admin-KEK" if use_admin else "Master-Key")
                + " verpackt."
            )
        ring = self.admin_keyring if use_admin else self.keyring
        kek = envelope.open_key(
            ring.kek_for(envelope.key_version(wrapped)),
            wrapped,
            aad=(admin_kek_aad(owner) if use_admin else kek_aad(owner)),
        )
        return kek, name

    def current_kek_version(self, owner_id: str) -> str:
        return str(self.record(owner_id).get("kek_version") or FIRST_KEK_VERSION)

    def _cross_admin(self, owner_id: str) -> bool:
        actor = current_actor()
        return bool(
            actor
            and actor.is_admin
            and str(actor.user_id or "") != str(owner_id or SYSTEM_OWNER)
        )

    def _audit(
        self,
        owner_id: str,
        action: str,
        target_kind: str,
        target_id: str = "",
        details: str = "",
    ) -> None:
        actor = current_actor()
        if actor is None:
            return  # System-/Hintergrundzugriff, kein Admin
        marker = f"{owner_id}:{target_kind}:{target_id}:{action}"
        if not audit_once(marker):
            return
        self.audit.record(
            actor=actor,
            action=action,
            target_owner=str(owner_id),
            target_kind=target_kind,
            target_id=target_id,
            reason=(actor.reason or "admin-access"),
            details=details,
        )

    def wrap_dek(self, owner_id: str, dek: bytes, *, scope: str) -> str:
        """DEK mit dem aktiven User-KEK verpacken (``ver`` = KEK-Version)."""
        kek, version = self._owner_kek(owner_id, use_admin=False)
        return envelope.seal_key(
            kek,
            dek,
            aad=dek_aad(owner_id, scope),
            version=version,
            kid=envelope.fingerprint(kek),
        )

    def unwrap_dek(
        self,
        value: object,
        owner_id: str,
        *,
        scope: str,
        target_kind: str,
        target_id: str = "",
    ) -> bytes:
        """DEK entpacken – Admin-Zugriff auf fremde Owner wird auditiert."""
        version = envelope.key_version(value)
        cross = self._cross_admin(owner_id)
        kek, kek_version = self._owner_kek(
            owner_id, version=version, use_admin=cross
        )
        dek = envelope.open_key(kek, value, aad=dek_aad(owner_id, scope))
        if cross:
            self._audit(
                owner_id,
                "admin-read-dek",
                target_kind,
                target_id,
                f"scope={scope}; kek={kek_version}",
            )
        return dek

    def rewrap_dek(self, value: object, owner_id: str, *, scope: str) -> str:
        """DEK auf die aktuelle User-KEK-Version umverpacken (Inhalt bleibt)."""
        if envelope.key_version(value) == self.current_kek_version(owner_id):
            return str(value)
        dek = self.unwrap_dek(
            value, owner_id, scope=scope, target_kind="rotate"
        )
        return self.wrap_dek(owner_id, dek, scope=scope)

    # -- Rotation ------------------------------------------------------------
    def rewrap_wrappers(self, owner_id: str | None = None) -> int:
        """KEK-Verpackungen auf die aktiven Master-/Admin-Versionen umstellen."""
        if owner_id is None:
            rows = self.db.query("SELECT * FROM keyring_versions")
        else:
            rows = self.db.query(
                "SELECT * FROM keyring_versions WHERE owner_id = ?", (str(owner_id),)
            )
        changed = 0
        for row in rows:
            owner = str(row["owner_id"])
            version = str(row["kek_version"])
            wrapped = str(row.get("kek_wrapped") or "")
            admin_wrapped = str(row.get("kek_admin_wrapped") or "")
            if not wrapped or not admin_wrapped:
                continue
            if (
                envelope.key_version(wrapped) == self.keyring.active_version
                and envelope.key_version(admin_wrapped)
                == self.admin_keyring.active_version
            ):
                continue
            kek = envelope.open_key(
                self.keyring.kek_for(envelope.key_version(wrapped)),
                wrapped,
                aad=kek_aad(owner),
            )
            admin_kek = envelope.open_key(
                self.admin_keyring.kek_for(envelope.key_version(admin_wrapped)),
                admin_wrapped,
                aad=admin_kek_aad(owner),
            )
            self.db.execute(
                "UPDATE keyring_versions SET kek_wrapped = ?, kek_admin_wrapped = ?"
                " WHERE owner_id = ? AND kek_version = ?",
                (
                    envelope.seal_key(
                        self.keyring.kek,
                        kek,
                        aad=kek_aad(owner),
                        version=self.keyring.active_version,
                        kid=self.keyring.key_id,
                    ),
                    envelope.seal_key(
                        self.admin_keyring.kek,
                        admin_kek,
                        aad=admin_kek_aad(owner),
                        version=self.admin_keyring.active_version,
                        kid=self.admin_keyring.key_id,
                    ),
                    owner,
                    version,
                ),
            )
            changed += 1
        return changed

    def rotate_master(self) -> str:
        """Neue Master-Version aktivieren und **nur** KEK-Verpackungen erneuern."""
        version = self.keyring.rotate_master()
        changed = self.rewrap_wrappers()
        logger.warning(
            "Master-Rotation abgeschlossen: %s, %d KEK-Verpackung(en) erneuert.",
            version,
            changed,
        )
        return version

    def rotate_owner_kek(self, owner_id: str) -> str:
        """Neuen User-KEK anlegen; DEKs werden per ``rewrap_dek`` nachgezogen."""
        from ..utils import utcnow_iso

        owner = str(owner_id or SYSTEM_OWNER)
        self.record(owner)
        version = self._next_version(owner)
        self._store_version(owner, version)
        self.db.execute(
            "UPDATE keyrings SET kek_version = ?, rotated_at = ? WHERE owner_id = ?",
            (version, utcnow_iso(), owner),
        )
        logger.warning(
            "User-KEK rotiert: %s → %s. Alte DEKs bleiben bis zum Rewrap lesbar.",
            owner,
            version,
        )
        return version

    def retire_versions(self, owner_id: str) -> int:
        """Alte User-KEK-Versionen löschen (nur nach vollständigem Rewrap!)."""
        owner = str(owner_id or SYSTEM_OWNER)
        current = self.current_kek_version(owner)
        rows = self.db.query(
            "SELECT kek_version FROM keyring_versions WHERE owner_id = ?"
            " AND kek_version <> ?",
            (owner, current),
        )
        for row in rows:
            self.db.execute(
                "DELETE FROM keyring_versions WHERE owner_id = ? AND kek_version = ?",
                (owner, str(row["kek_version"])),
            )
        return len(rows)

    # -- Admin-Recovery ------------------------------------------------------
    def verify_owner(self, owner_id: str) -> dict[str, object]:
        """Lesbarkeit der KEK-Versionen prüfen (Master- und Admin-Verpackung)."""
        owner = str(owner_id or SYSTEM_OWNER)
        rows = self.db.query(
            "SELECT kek_version, kek_wrapped, kek_admin_wrapped FROM keyring_versions"
            " WHERE owner_id = ? ORDER BY kek_version",
            (owner,),
        )
        readable = admin_readable = 0
        broken: list[str] = []
        for row in rows:
            version = str(row["kek_version"])
            try:
                envelope.open_key(
                    self.keyring.kek_for(envelope.key_version(row["kek_wrapped"])),
                    row["kek_wrapped"],
                    aad=kek_aad(owner),
                )
                readable += 1
            except Exception:  # noqa: BLE001 - defekter/fremder Wrapper
                broken.append(version)
            try:
                envelope.open_key(
                    self.admin_keyring.kek_for(
                        envelope.key_version(row["kek_admin_wrapped"])
                    ),
                    row["kek_admin_wrapped"],
                    aad=admin_kek_aad(owner),
                )
                admin_readable += 1
            except Exception:  # noqa: BLE001
                pass
        return {
            "owner": owner,
            "versions": len(rows),
            "readable": readable,
            "admin_readable": admin_readable,
            "broken": broken,
        }

    def admin_key_access(self, owner_id: str, *, reason: str) -> dict[str, Any]:
        """Admin-Notzugang prüfen und **zwingend** auditieren.

        Liefert nur Metadaten (Version/Fingerabdruck), nie Schlüsselmaterial.
        """
        actor = current_actor()
        if actor is None or not actor.is_admin:
            raise PermissionError("Nur Administratoren dürfen auf User-Keys zugreifen.")
        owner = str(owner_id or "").strip()
        if not owner or owner == SYSTEM_OWNER:
            raise CryptoError("Für diesen Owner ist kein User-Key-Zugriff möglich.")
        if str(actor.user_id or "") == owner:
            raise CryptoError("Der eigene Owner benötigt keinen Admin-Zugriff.")
        text = (reason or "").strip()
        if len(text) < 3:
            raise ValueError("Eine Begründung (mindestens 3 Zeichen) ist erforderlich.")
        kek, version = self._owner_kek(owner, use_admin=True)
        self.audit.record(
            actor=actor,
            action="admin-key-access",
            target_owner=owner,
            target_kind="user-kek",
            target_id=owner,
            reason=text,
            details=f"kek={version}",
        )
        return {
            "owner": owner,
            "kek_version": version,
            "kid": envelope.fingerprint(kek),
        }


__all__ = [
    "FIRST_KEK_VERSION",
    "KeyService",
    "SYSTEM_OWNER",
    "admin_kek_aad",
    "dek_aad",
    "kek_aad",
]
