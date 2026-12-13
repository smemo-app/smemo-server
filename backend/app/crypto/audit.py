"""Manipulationssicheres Audit-Log für Admin-Zugriffe auf Schlüssel/Daten.

Jeder Eintrag wird per **HMAC-SHA256** über den vorherigen Hash und die
kanonischen Felder verkettet. Damit fallen Löschungen, Änderungen und
Umsortierungen beim Verifizieren auf. Der Audit-Schlüssel wird aus der
Master-Key-Version abgeleitet, mit der der Eintrag geschrieben wurde
(``key_version``/``kid`` in der Zeile), damit die Kette auch nach einer
Rotation prüfbar bleibt.

Protokolliert werden **nicht** die Daten selbst, sondern Metadaten:
Akteur, Aktion, betroffener Owner, Objektart/-ID, Begründung, Request-ID.
"""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any

from ..utils import utcnow_iso
from .context import Actor
from .envelope import fingerprint
from .keys import Keyring

CHAIN_START = ""


class AuditLog:
    def __init__(self, db: Any, keyring: Keyring) -> None:
        self.db = db
        self.keyring = keyring

    def record(
        self,
        *,
        actor: Actor | None,
        action: str,
        target_owner: str,
        target_kind: str,
        target_id: str = "",
        reason: str = "",
        details: str = "",
    ) -> int:
        version = self.keyring.active_version
        key = self.keyring.audit_key_for(version)
        entry = {
            "at": utcnow_iso(),
            "actor_id": str((actor.user_id if actor else "") or "system"),
            "actor_name": str((actor.username if actor else "") or ""),
            "action": str(action),
            "target_owner": str(target_owner),
            "target_kind": str(target_kind),
            "target_id": str(target_id),
            "reason": str(reason or (actor.reason if actor else "") or ""),
            "request_id": str((actor.request_id if actor else "") or ""),
            "details": str(details),
        }
        previous = self.db.query_one(
            "SELECT entry_hash FROM key_access_log ORDER BY id DESC LIMIT 1"
        )
        prev_hash = str((previous or {}).get("entry_hash") or CHAIN_START)
        entry_hash = _chain_hash(key, prev_hash, entry)
        return int(
            self.db.execute(
                "INSERT INTO key_access_log (at, actor_id, actor_name, action, target_owner,"
                " target_kind, target_id, reason, request_id, details, prev_hash,"
                " entry_hash, key_version, kid) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    entry["at"],
                    entry["actor_id"],
                    entry["actor_name"],
                    entry["action"],
                    entry["target_owner"],
                    entry["target_kind"],
                    entry["target_id"],
                    entry["reason"],
                    entry["request_id"],
                    entry["details"],
                    prev_hash,
                    entry_hash,
                    version,
                    fingerprint(key),
                ),
            )
        )

    def entries(self, limit: int = 200) -> list[dict[str, Any]]:
        return self.db.query(
            "SELECT * FROM key_access_log ORDER BY id DESC LIMIT ?",
            (max(1, min(int(limit), 2000)),),
        )

    def verify(self) -> dict[str, Any]:
        """Kette und HMACs prüfen. Liefert ``ok``, Anzahl und ersten Fehler."""
        rows = self.db.query("SELECT * FROM key_access_log ORDER BY id")
        expected_prev = CHAIN_START
        for row in rows:
            entry_id = row.get("id")
            if str(row.get("prev_hash") or "") != expected_prev:
                return {
                    "ok": False,
                    "checked": len(rows),
                    "error": f"Kette unterbrochen bei Eintrag {entry_id}",
                }
            version = str(row.get("key_version") or "")
            try:
                key = self.keyring.audit_key_for(version)
            except Exception:  # noqa: BLE001 - unbekannte/entfernte Version
                return {
                    "ok": False,
                    "checked": len(rows),
                    "error": f"Audit-Schlüssel {version} fehlt (Eintrag {entry_id})",
                }
            if str(row.get("kid") or "") != fingerprint(key):
                return {
                    "ok": False,
                    "checked": len(rows),
                    "error": f"Key-ID passt nicht (Eintrag {entry_id})",
                }
            entry = {
                "at": row.get("at"),
                "actor_id": row.get("actor_id"),
                "actor_name": row.get("actor_name"),
                "action": row.get("action"),
                "target_owner": row.get("target_owner"),
                "target_kind": row.get("target_kind"),
                "target_id": row.get("target_id"),
                "reason": row.get("reason"),
                "request_id": row.get("request_id"),
                "details": row.get("details"),
            }
            expected = _chain_hash(key, expected_prev, entry)
            if not hmac.compare_digest(str(row.get("entry_hash") or ""), expected):
                return {
                    "ok": False,
                    "checked": len(rows),
                    "error": f"HMAC ungültig bei Eintrag {entry_id}",
                }
            expected_prev = expected
        return {"ok": True, "checked": len(rows), "error": ""}


def _chain_hash(key: bytes, prev_hash: str, entry: dict[str, Any]) -> str:
    payload = json.dumps(entry, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    message = f"{prev_hash}|{payload}".encode("utf-8")
    return hmac.new(key, message, hashlib.sha256).hexdigest()


__all__ = ["AuditLog", "CHAIN_START"]
