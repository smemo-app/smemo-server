"""Envelope-Verschlüsselung: kleine Schlüssel-Envelopes (DEK/KEK).

Ein **DEK** (Data Encryption Key, 32 Byte) verschlüsselt genau ein Objekt
(Datei oder Textwert). Gespeichert wird nur der **verpackte** DEK:

    {"v":2,"kind":"dek","ver":"v1","kid":"<fingerabdruck>","n":"<nonce>","c":"<ct>"}

* ``ver``  = Version des KEK, mit dem der DEK verpackt ist (Rotation).
* ``kid``  = Fingerabdruck dieses KEK (Diagnose, Mehrschlüssel-Betrieb).
* ``n``/``c`` = AES-256-GCM-Nonce/Ciphertext des DEK.

Die AAD bindet den Envelope an seinen Zweck/Owner (z. B. ``user-kek:<id>`` oder
``dek:<owner>:file:<pfad>``). Ein Envelope lässt sich damit nicht zwischen
Ownern oder Objektarten umhängen.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .errors import CryptoError

ENVELOPE_VERSION = 2
KIND_KEY = "dek"
KEY_BYTES = 32
NONCE_BYTES = 12


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(str(text) + "=" * (-len(str(text)) % 4))
    except (ValueError, TypeError) as exc:
        raise CryptoError("Ungültiger Base64-Inhalt im Schlüssel-Envelope.") from exc


def fingerprint(key: bytes) -> str:
    """Kurzer Fingerabdruck eines Schlüssels (12 Hex-Zeichen)."""
    return hashlib.sha256(key).hexdigest()[:12]


def parse(value: object) -> dict | None:
    """Envelope als Dict lesen (``None`` = kein Schlüssel-Envelope)."""
    if not isinstance(value, str) or not value.startswith("{"):
        return None
    try:
        payload = json.loads(value)
    except (TypeError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("kind") != KIND_KEY:
        return None
    return payload


def is_key_envelope(value: object) -> bool:
    return parse(value) is not None


def key_version(value: object) -> str:
    """Version des verpackenden KEK (``"v1"`` als Altbestand-Default)."""
    payload = parse(value) or {}
    return str(payload.get("ver") or "v1")


def envelope_kid(value: object) -> str:
    payload = parse(value) or {}
    return str(payload.get("kid") or "")


def seal_key(
    kek: bytes,
    key: bytes,
    *,
    aad: str,
    version: str,
    kid: str = "",
    nonce: bytes | None = None,
) -> str:
    """``key`` mit ``kek`` verpacken (AES-256-GCM) und als JSON liefern."""
    if len(kek) != KEY_BYTES:
        raise CryptoError("KEK muss 32 Byte lang sein.")
    if len(key) != KEY_BYTES:
        raise CryptoError("DEK muss 32 Byte lang sein.")
    nonce = nonce or secrets.token_bytes(NONCE_BYTES)
    sealed = AESGCM(kek).encrypt(nonce, key, aad.encode("utf-8"))
    payload: dict[str, object] = {
        "v": ENVELOPE_VERSION,
        "kind": KIND_KEY,
        "ver": version,
        "n": _b64encode(nonce),
        "c": _b64encode(sealed),
    }
    if kid:
        payload["kid"] = kid
    return json.dumps(payload, separators=(",", ":"), sort_keys=True)


def open_key(kek: bytes, envelope: object, *, aad: str) -> bytes:
    """Verpackten DEK mit ``kek`` entpacken."""
    payload = parse(envelope)
    if payload is None:
        raise CryptoError("Kein gültiger Schlüssel-Envelope.")
    try:
        nonce = _b64decode(str(payload["n"]))
        sealed = _b64decode(str(payload["c"]))
    except KeyError as exc:
        raise CryptoError("Schlüssel-Envelope ist unvollständig.") from exc
    try:
        return AESGCM(kek).decrypt(nonce, sealed, aad.encode("utf-8"))
    except Exception as exc:  # noqa: BLE001 - alle GCM-Fehler = falscher Schlüssel/AAD
        raise CryptoError(
            "Schlüssel konnte nicht entpackt werden (falscher KEK, falsche AAD "
            "oder manipulierte Daten)."
        ) from exc


def rewrap_key(
    envelope: object,
    *,
    old_kek: bytes,
    new_kek: bytes,
    aad: str,
    new_version: str,
    new_kid: str = "",
) -> str:
    """DEK mit neuem KEK verpacken, ohne den DEK/Inhalt zu ändern."""
    key = open_key(old_kek, envelope, aad=aad)
    return seal_key(new_kek, key, aad=aad, version=new_version, kid=new_kid)


__all__ = [
    "ENVELOPE_VERSION",
    "KIND_KEY",
    "envelope_kid",
    "fingerprint",
    "is_key_envelope",
    "key_version",
    "open_key",
    "parse",
    "rewrap_key",
    "seal_key",
]
