"""Feld-Verschlüsselung für SQLite-Texte (Envelope, pro Wert).

Neu (v2): Jeder Textwert bekommt einen **eigenen DEK**, der mit dem User-KEK des
Besitzers verpackt im Wert steht. Der Ciphertext selbst bleibt an die Spalte
gebunden (AAD ``db:<tabelle>:<spalte>``). Gespeichert wird::

    {"v":2,"kind":"field","dek":"<verpackter DEK>","n":"<nonce>","c":"<ct>"}

Altbestand (v1, globaler DB-Schlüssel) wird weiterhin gelesen; neue/aktualisierte
Werte werden als v2 geschrieben. ``encrypt_fields=false`` schaltet beides ab.

Rotationslogik: ``rewrap`` tauscht **nur** den verpackten DEK (``dek``) aus –
``n``/``c`` bleiben unverändert, es werden also keine Nutzdaten neu verschlüsselt.
"""

from __future__ import annotations

import json
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .crypto import CryptoError, is_envelope, open_text, seal_text
from .crypto.envelope import ENVELOPE_VERSION
from .crypto.owners import SYSTEM_OWNER, KeyService

SEALED_COLUMNS: dict[str, tuple[str, ...]] = {
    "sessions": ("title", "suggested_title", "notes", "recording_pauses"),
    "segments": ("text", "speaker_label"),
    "speaker_clusters": ("label", "role", "suggested_label", "suggested_role"),
    "voice_profiles": ("name",),
    "analyses": ("content",),
    "events": ("message",),
    "custom_prompts": ("title", "description", "body"),
    # Chats werden wie Audios/Auswertungen verschlüsselt (Titel, Inhalte, Anhänge).
    "chats": ("title", "notes"),
    # Ordner-Namen versiegeln (Metadaten wie Titel).
    "folders": ("name",),
    "chat_messages": ("content", "reasoning", "attachments", "sources"),
    "custom_chat_skills": ("title", "description", "instruction"),
    # Hardwareschlüssel: nur die Beschriftung (Gerätename) ist sensibel.
    "webauthn_credentials": ("label",),
    # Farbige Tags (Plan 02): Bezeichnung versiegelt, Farbe nicht sensibel.
    "tags": ("label",),
    # Globale Personen (Plan 06): Name/Notiz versiegelt, kein Audio.
    "people": ("name", "notes"),
    # RAG (Plan 03): Embedding-Vektor versiegelt (verrät Inhalte indirekt).
    "segment_embeddings": ("vector",),
    # 2FA-Secret wird mit dem User-KEK versiegelt (kein Klartext in der DB).
    "users": ("totp_secret",),
    # Aktivitätsprotokoll: die Details (JSON) versiegeln, Metadaten bleiben klar.
    "user_activity": ("details",),
}


def sealed_columns(table: str) -> tuple[str, ...]:
    """Spalten, die für ``table`` versiegelt werden."""
    return SEALED_COLUMNS.get(table, ())


def _b64encode(raw: bytes) -> str:
    import base64

    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(text: object) -> bytes:
    import base64

    try:
        value = str(text)
        return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except (ValueError, TypeError) as exc:
        raise CryptoError("Beschädigter Feld-Envelope (Base64).") from exc


def is_value_envelope(value: object) -> bool:
    """v2-Feld-Envelope (DEK + Ciphertext)? v1 zählt ebenfalls als Envelope."""
    return is_envelope(value)


class FieldCodec:
    """Versiegelt/entsiegelt Textspalten – pro Wert ein eigener DEK (v2)."""

    __slots__ = ("key", "key_id", "enabled", "keys")

    def __init__(
        self,
        key: bytes | None = None,
        *,
        key_id: str = "",
        enabled: bool = True,
        keys: KeyService | None = None,
    ) -> None:
        self.key = key if key is not None else b"\x00" * 32
        self.key_id = key_id
        self.keys = keys
        self.enabled = bool(enabled) and (keys is not None or len(self.key) == 32)

    @classmethod
    def disabled(cls) -> "FieldCodec":
        """Codec ohne Wirkung (Tests, Werkzeuge, ``encrypt_fields=false``)."""
        return cls(b"\x00" * 32, enabled=False)

    @staticmethod
    def aad(table: str, column: str) -> str:
        return f"db:{table}:{column}"

    @staticmethod
    def _scope(table: str, column: str) -> str:
        return f"field:{table}:{column}"

    @staticmethod
    def _parse(value: object) -> dict | None:
        if not isinstance(value, str) or not value.startswith("{"):
            return None
        try:
            payload = json.loads(value)
        except (TypeError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    def seal(
        self, table: str, column: str, value: object, *, owner_id: str | None = None
    ) -> object:
        """Wert versiegeln (idempotent: vorhandene Envelopes bleiben unverändert)."""
        if not self.enabled or not isinstance(value, str) or not value:
            return value
        if is_envelope(value):
            return value
        aad = self.aad(table, column)
        if self.keys is None:  # Altbestand/Test: globaler DB-Schlüssel (v1)
            return seal_text(self.key, value, aad=aad, key_id=self.key_id)
        owner = str(owner_id or SYSTEM_OWNER)
        dek = secrets.token_bytes(32)
        nonce = secrets.token_bytes(12)
        sealed = AESGCM(dek).encrypt(nonce, value.encode("utf-8"), aad.encode("utf-8"))
        return json.dumps(
            {
                "v": ENVELOPE_VERSION,
                "kind": "field",
                "dek": self.keys.wrap_dek(owner, dek, scope=self._scope(table, column)),
                "n": _b64encode(nonce),
                "c": _b64encode(sealed),
            },
            separators=(",", ":"),
            sort_keys=True,
        )

    def open(
        self, table: str, column: str, value: object, *, owner_id: str | None = None
    ) -> object:
        """Wert entsiegeln; Klartext-Altbestand kommt unverändert zurück."""
        if not self.enabled or not isinstance(value, str) or not value:
            return value
        payload = self._parse(value)
        if payload is None:
            return value
        aad = self.aad(table, column)
        if int(payload.get("v") or 0) >= ENVELOPE_VERSION and payload.get("dek") and self.keys:
            owner = str(owner_id or SYSTEM_OWNER)
            dek = self.keys.unwrap_dek(
                payload["dek"],
                owner,
                scope=self._scope(table, column),
                target_kind="field",
                target_id=f"{table}.{column}",
            )
            try:
                plain = AESGCM(dek).decrypt(
                    _b64decode(payload.get("n")),
                    _b64decode(payload.get("c")),
                    aad.encode("utf-8"),
                )
            except Exception as exc:  # noqa: BLE001 - GCM-Fehler gleich behandeln
                raise CryptoError(
                    "Wert konnte nicht entschlüsselt werden (falscher Schlüssel "
                    "oder manipulierte Daten)."
                ) from exc
            return plain.decode("utf-8")
        # v1-Altbestand (globaler DB-Schlüssel)
        return open_text(self.key, value, aad=aad)

    def rewrap(
        self, table: str, column: str, value: object, *, owner_id: str | None = None
    ) -> object:
        """Nur den DEK umverpacken (``n``/``c`` bleiben identisch)."""
        payload = self._parse(value)
        if (
            payload is None
            or int(payload.get("v") or 0) < ENVELOPE_VERSION
            or not payload.get("dek")
            or self.keys is None
        ):
            return value
        owner = str(owner_id or SYSTEM_OWNER)
        updated = dict(payload)
        updated["dek"] = self.keys.rewrap_dek(
            payload["dek"], owner, scope=self._scope(table, column)
        )
        return json.dumps(updated, separators=(",", ":"), sort_keys=True)


__all__ = [
    "FieldCodec",
    "SEALED_COLUMNS",
    "is_value_envelope",
    "sealed_columns",
]
