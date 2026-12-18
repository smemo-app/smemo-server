"""Laufzeit-Einstellungen in der Datenbank (Plan 10).

Ergänzt die statische Konfiguration aus ``Settings`` um Werte, die zur Laufzeit
geändert werden dürfen – aktuell der **rotierte Share-Token** (Gate-Token). Es
wird nur der **SHA-256-Digest** gespeichert, nie das Token selbst.
"""

from __future__ import annotations

import hashlib
from typing import Any

from .utils import utcnow_iso

SHARE_TOKEN_HASH = "share_token_hash"
SHARE_TOKEN_SET_AT = "share_token_set_at"


def share_token_digest(token: str) -> str:
    """SHA-256-Digest eines Share-Tokens (im Cookie/DB nie das Token selbst)."""
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


class RuntimeSettings:
    """Kleiner, thread-sicherer Zugriff auf ``system_settings``."""

    def __init__(self, db: Any) -> None:
        self.db = db
        self._cache: dict[str, str] = {}
        self.load()

    def load(self) -> None:
        self._cache = {
            str(row["key"]): str(row.get("value") or "")
            for row in self.db.query("SELECT key, value FROM system_settings")
        }

    def get(self, key: str, default: str = "") -> str:
        return self._cache.get(key, default)

    def set(self, key: str, value: str) -> None:
        self.db.execute(
            "INSERT INTO system_settings (key, value, updated_at) VALUES (?, ?, ?)"
            " ON CONFLICT(key) DO UPDATE SET value = excluded.value,"
            " updated_at = excluded.updated_at",
            (key, str(value), utcnow_iso()),
        )
        self._cache[key] = str(value)

    # -- Share-Token ---------------------------------------------------------
    def share_token_digest(self) -> str:
        return self.get(SHARE_TOKEN_HASH, "")

    def share_token_set_at(self) -> str:
        return self.get(SHARE_TOKEN_SET_AT, "")

    def set_share_token(self, token: str) -> None:
        self.set(SHARE_TOKEN_HASH, share_token_digest(token))
        self.set(SHARE_TOKEN_SET_AT, utcnow_iso())

    def has_rotated_token(self) -> bool:
        return bool(self.share_token_digest())


__all__ = ["RuntimeSettings", "SHARE_TOKEN_HASH", "SHARE_TOKEN_SET_AT", "share_token_digest"]
