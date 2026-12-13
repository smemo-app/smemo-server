"""Feld-Verschlüsselung: kleine Texte (Transkripte, Titel, Labels …) als Envelope.

Format (als JSON-String in einer TEXT-Spalte):

    {"v":1,"kind":"field","kid":"<key-id>","n":"<nonce>","c":"<ciphertext>"}

Die **AAD** bindet den Ciphertext an Tabelle/Zeile/Spalte, z. B.
``sessions:<id>:title``. Ein kopierter Ciphertext in eine andere Zeile wird
dadurch beim Entschlüsseln abgelehnt.
"""

from __future__ import annotations

import json
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .envelope import _b64decode, _b64encode
from .errors import CryptoError

FIELD_VERSION = 1


def is_envelope(value: object) -> bool:
    """True, wenn ``value`` ein verschlüsselter Envelope ist (sonst Klartext)."""
    if not isinstance(value, str) or not value.startswith("{"):
        return False
    try:
        payload = json.loads(value)
    except (TypeError, ValueError):
        return False
    return isinstance(payload, dict) and payload.get("kind") in {"field", "dek"}


def seal_text(key: bytes, plaintext: str, *, aad: str, key_id: str = "") -> str:
    """Verschlüsselt ``plaintext`` mit ``key`` (AES-256-GCM) und liefert den Envelope."""
    if not isinstance(plaintext, str):
        raise CryptoError("Nur Texte können versiegelt werden.")
    nonce = secrets.token_bytes(12)
    sealed = AESGCM(key).encrypt(nonce, plaintext.encode("utf-8"), aad.encode("utf-8"))
    envelope: dict[str, object] = {
        "v": FIELD_VERSION,
        "kind": "field",
        "n": _b64encode(nonce),
        "c": _b64encode(sealed),
    }
    if key_id:
        envelope["kid"] = key_id
    return json.dumps(envelope, separators=(",", ":"))


def open_text(key: bytes, value: str, *, aad: str) -> str:
    """Entschlüsselt einen Envelope; Klartext (Altbestand) wird unverändert zurückgegeben."""
    if not is_envelope(value):
        return value
    try:
        payload = json.loads(value)
        nonce = _b64decode(str(payload["n"]))
        sealed = _b64decode(str(payload["c"]))
    except (TypeError, ValueError, KeyError) as exc:
        raise CryptoError("Verschlüsselter Wert ist beschädigt.") from exc
    try:
        return AESGCM(key).decrypt(nonce, sealed, aad.encode("utf-8")).decode("utf-8")
    except Exception as exc:  # noqa: BLE001 - alle GCM-Fehler gleich behandeln
        raise CryptoError(
            "Wert konnte nicht entschlüsselt werden (falscher Schlüssel oder manipulierte Daten)."
        ) from exc


__all__ = ["CryptoError", "is_envelope", "open_text", "seal_text"]
