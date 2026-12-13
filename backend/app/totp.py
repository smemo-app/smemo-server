"""TOTP (RFC 6238) ohne Zusatzabhängigkeit, plus QR-Code als SVG.

* 20 Byte Secret (Base32), 6 Stellen, 30 Sekunden, SHA-1 (wie bei allen gängigen
  Authenticator-Apps).
* Verifikation erlaubt ±1 Zeitfenster (Uhren-Drift).
* QR-Code wird nur erzeugt, wenn das optionale Paket ``qrcode`` installiert ist;
  sonst liefert ``qr_svg`` einen leeren String und die UI zeigt das Secret als
  Text (manuelle Eingabe funktioniert immer).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import re
import secrets
import struct
import time
from urllib.parse import quote

DIGITS = 6
PERIOD = 30
SECRET_BYTES = 20
ISSUER = "Smemo"
_B32 = re.compile(r"[^A-Z2-7]")


def generate_secret() -> str:
    """Zufälliges Base32-Secret (ohne Padding)."""
    return base64.b32encode(secrets.token_bytes(SECRET_BYTES)).decode("ascii").rstrip("=")


def normalize_secret(secret: str) -> str:
    """Base32-Secret normalisieren (Großbuchstaben, ohne Trenner/Padding)."""
    text = _B32.sub("", str(secret or "").upper())
    if not text:
        raise ValueError("TOTP-Secret ist leer.")
    return text


def _key(secret: str) -> bytes:
    text = normalize_secret(secret)
    padded = text + "=" * (-len(text) % 8)
    try:
        return base64.b32decode(padded)
    except (ValueError, TypeError) as exc:
        raise ValueError("TOTP-Secret ist kein gültiges Base32.") from exc


def _hotp(secret: str, counter: int) -> str:
    digest = hmac.new(_key(secret), struct.pack(">Q", int(counter)), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset : offset + 4])[0] & 0x7FFFFFFF
    return f"{value % (10 ** DIGITS):0{DIGITS}d}"


def code_at(secret: str, at: float | None = None) -> str:
    """Aktueller Code für einen Zeitpunkt (Sekunden seit Epoch)."""
    moment = time.time() if at is None else float(at)
    return _hotp(secret, int(moment // PERIOD))


def verify(secret: str, code: str, at: float | None = None, *, window: int = 1) -> bool:
    """Code prüfen (±``window`` Zeitfenster); True bei Übereinstimmung."""
    text = re.sub(r"\s+", "", str(code or ""))
    if not text.isdigit() or len(text) != DIGITS:
        return False
    moment = time.time() if at is None else float(at)
    counter = int(moment // PERIOD)
    for delta in range(-int(window), int(window) + 1):
        if hmac.compare_digest(_hotp(secret, counter + delta), text):
            return True
    return False


def provisioning_uri(secret: str, account: str, *, issuer: str = ISSUER) -> str:
    """``otpauth://``-URI für Authenticator-Apps."""
    label = f"{quote(issuer, safe='')}:{quote(account, safe='')}"
    params = (
        f"secret={normalize_secret(secret)}&issuer={quote(issuer)}"
        f"&algorithm=SHA1&digits={DIGITS}&period={PERIOD}"
    )
    return f"otpauth://totp/{label}?{params}"


def qr_svg(uri: str) -> str:
    """QR-Code als SVG-String (leer, wenn ``qrcode`` nicht installiert ist)."""
    try:
        import qrcode
        import qrcode.image.svg  # noqa: F401 - registriert die SVG-Factory
    except ImportError:  # pragma: no cover - optionale Abhängigkeit
        return ""
    image = qrcode.make(
        uri, image_factory=qrcode.image.svg.SvgPathImage, box_size=6, border=2
    )
    buffer = io.BytesIO()
    image.save(buffer)
    return buffer.getvalue().decode("utf-8")


__all__ = [
    "DIGITS",
    "ISSUER",
    "PERIOD",
    "code_at",
    "generate_secret",
    "normalize_secret",
    "provisioning_uri",
    "qr_svg",
    "verify",
]
