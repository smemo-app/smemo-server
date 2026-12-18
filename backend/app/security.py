"""Security-Bausteine: Upload-Validierung, Token-Auth, Pfad-Härtung.

Grundhaltung („Security by Design“):
* Nur bekannte Audio-Container werden akzeptiert – geprüft anhand der Magic Bytes,
  nicht nur anhand der Dateiendung.
* Uploads landen unter generierten Namen; der Originalname wird nur als Metadatum
  (bereinigt) gespeichert.
* Optionale Token-Auth per Header, Bearer oder HttpOnly-Cookie.
"""

from __future__ import annotations

import hashlib
import re
import secrets
from pathlib import Path

from fastapi import HTTPException, Request, UploadFile, status

from .auth import CSRF_HEADER, ROLE_ADMIN, ROLE_USER, SESSION_COOKIE
from .config import Settings
from .crypto.context import Actor, set_actor

TOKEN_HEADER = "X-API-Token"
TOKEN_COOKIE = "smemo_token"
# "Zugangs-Token" (Gate): muss vor der Login-Seite/Anmeldung vorgelegt werden.
# Im Cookie liegt nur der SHA-256-Digest des Tokens, nie der Token selbst.
GATE_COOKIE = "smemo_gate"
_READ_CHUNK = 1 << 20  # 1 MiB
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")

# Erlaubte Container je Dateiendung (Sniffing-Ergebnis -> Endung).
CONTAINERS_BY_EXTENSION: dict[str, frozenset[str]] = {
    "wav": frozenset({"wav"}),
    "mp3": frozenset({"mp3"}),
    "m4a": frozenset({"mp4"}),
    "mp4": frozenset({"mp4"}),
    "aac": frozenset({"mp4", "mp3"}),
    "flac": frozenset({"flac"}),
    "ogg": frozenset({"ogg"}),
    "oga": frozenset({"ogg"}),
    "opus": frozenset({"ogg"}),
    "webm": frozenset({"webm"}),
    "wma": frozenset({"wma"}),
    "aiff": frozenset({"aiff"}),
}


def sniff_audio_container(head: bytes) -> str | None:
    """Erkennt den Audio-Container anhand der ersten Bytes."""
    if len(head) < 12:
        return None
    if head[:4] in (b"RIFF", b"RF64") and head[8:12] == b"WAVE":
        return "wav"
    if head[:4] == b"fLaC":
        return "flac"
    if head[:4] == b"OggS":
        return "ogg"
    if head[4:8] == b"ftyp":
        return "mp4"
    if head[:3] == b"ID3":
        return "mp3"
    if head[:4] == b"\x1aE\xdf\xa3":
        return "webm"
    if head[:4] == b"FORM" and head[8:12] in (b"AIFF", b"AIFC"):
        return "aiff"
    if head[:8] == b"\x30\x26\xb2\x75\x8e\x66\xcf\x11":
        return "wma"
    if head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:  # MPEG-Frame-Sync (MP3/ADTS)
        return "mp3"
    return None


def sanitize_display_name(filename: str) -> str:
    """Originalname als reines Metadatum: Verzeichnisse und Steuerzeichen entfernen."""
    name = (filename or "").replace("\\", "/").split("/")[-1]
    name = _CONTROL_CHARS.sub("", name).strip()
    return name[:160] or "audio"


def validate_upload_name(filename: str, settings: Settings) -> tuple[str, str]:
    """Prüft die Endung gegen die Allowlist. Gibt (extension, anzeigename) zurück."""
    display_name = sanitize_display_name(filename)
    extension = display_name.rsplit(".", 1)[-1].lower() if "." in display_name else ""
    if not extension:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Datei ohne Endung – erlaubt: " + ", ".join(sorted(settings.audio_extensions)),
        )
    if extension not in settings.audio_extensions:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"Dateityp '.{extension}' ist nicht erlaubt.",
        )
    if extension not in CONTAINERS_BY_EXTENSION:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"Dateityp '.{extension}' wird nicht unterstützt.",
        )
    return extension, display_name



async def store_upload(
    upload: UploadFile,
    destination: Path,
    *,
    extension: str,
    settings: Settings,
) -> int:
    """Streamt einen Upload validiert auf die Platte und liefert die Byteanzahl.

    Die Datei wird erst als ``.part`` geschrieben und nach vollständiger Prüfung
    atomar umbenannt – halbe Uploads hinterlassen keine gültig wirkenden Dateien.
    """
    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_name(destination.name + ".part")
    max_bytes = settings.max_upload_bytes
    allowed_containers = CONTAINERS_BY_EXTENSION.get(extension, frozenset())
    total = 0
    first_chunk = True
    try:
        with partial.open("wb") as handle:
            while True:
                chunk = await upload.read(_READ_CHUNK)
                if not chunk:
                    break
                if first_chunk:
                    container = sniff_audio_container(chunk[:64])
                    if container is None:
                        raise HTTPException(
                            status.HTTP_400_BAD_REQUEST,
                            detail="Dateiinhalt ist kein erkennbares Audio-Format.",
                        )
                    if container not in allowed_containers:
                        raise HTTPException(
                            status.HTTP_400_BAD_REQUEST,
                            detail=(
                                f"Inhalt ({container}) passt nicht zur Endung '.{extension}'."
                            ),
                        )
                    first_chunk = False
                total += len(chunk)
                if total > max_bytes:
                    raise HTTPException(
                        status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
                        detail=f"Datei überschreitet das Limit von {settings.max_upload_mb} MB.",
                    )
                handle.write(chunk)
        if total == 0:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Datei ist leer.")
        partial.replace(destination)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    finally:
        await upload.close()
    return total


def extract_token(request: Request) -> str:
    """Pre-Secret aus Header oder ``Authorization: Bearer`` lesen.

    Cookies werden hier **nicht** gelesen: im Cookie liegt nur der SHA-256-Digest
    (``smemo_token``), der separat geprüft wird – so steht der Token nie im
    Browser-Profil.
    """
    header_value = request.headers.get(TOKEN_HEADER, "").strip()
    if header_value:
        return header_value
    authorization = request.headers.get("Authorization", "").strip()
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def extract_session_token(request: Request) -> str:
    """Anmelde-Token aus Cookie (Browser) oder ``Authorization: Bearer`` (App/CLI)."""
    cookie = request.cookies.get(SESSION_COOKIE, "").strip()
    if cookie:
        return cookie
    authorization = request.headers.get("Authorization", "").strip()
    if authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return ""


def gate_digest(token: str) -> str:
    """Digest des Zugangs-Tokens (wird im Gate-Cookie abgelegt)."""
    return hashlib.sha256(str(token or "").encode("utf-8")).hexdigest()


def _runtime_token_digest(request: Request) -> str:
    state = getattr(getattr(request, "app", None), "state", None)
    runtime = getattr(state, "runtime", None) if state is not None else None
    getter = getattr(runtime, "share_token_digest", None)
    return str(getter() or "") if callable(getter) else ""


def _valid_gate_digests(request: Request, settings: Settings) -> set[str]:
    """Akzeptierte Gate-Digests: rotierter Token hat Vorrang vor dem Umgebungs-Token."""
    digest = _runtime_token_digest(request)
    if digest:
        return {digest}
    if settings.api_token.strip():
        return {gate_digest(settings.api_token)}
    return set()


def _digest_matches(value: str, valid: set[str]) -> bool:
    candidate = str(value or "")
    return any(secrets.compare_digest(candidate, expected) for expected in valid)


def gate_token_ok(request: Request, settings: Settings) -> bool:
    """True, wenn der Zugangs-Token vorgelegt wurde (Cookie oder Header/Bearer)."""
    if not settings.token_required:
        # Kein Token konfiguriert -> kein Gate (Altbetrieb/Test).
        return True
    valid = _valid_gate_digests(request, settings)
    if not valid:
        return False
    cookie = request.cookies.get(GATE_COOKIE, "").strip()
    if cookie and _digest_matches(cookie, valid):
        return True
    provided = request.headers.get(TOKEN_HEADER, "").strip()
    if not provided:
        authorization = request.headers.get("Authorization", "").strip()
        if authorization.lower().startswith("bearer "):
            provided = authorization[7:].strip()
    return bool(provided) and _digest_matches(gate_digest(provided), valid)


def shared_token_ok(request: Request, settings: Settings) -> bool:
    """Pre-Secret gültig? Header/Bearer im Klartext, Cookie nur als Digest.

    Der Digest-Cookie (``smemo_token``) entsteht beim Login mit dem gemeinsamen
    Token (Altbetrieb/Browser). Damit liegt der Token nie im Browser-Profil.
    """
    if not settings.token_required:
        return False
    valid = _valid_gate_digests(request, settings)
    if not valid:
        return False
    provided = extract_token(request)
    if provided and _digest_matches(gate_digest(provided), valid):
        return True
    cookie = request.cookies.get(TOKEN_COOKIE, "").strip()
    if cookie and _digest_matches(cookie, valid):
        return True
    return False


SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
REASON_HEADER = "X-Smemo-Reason"
REASON_COOKIE = "smemo_reason"


def admin_reason(request: Request) -> str:
    """Begründung eines Admin-Zugriffs: Header, Cookie (UI) oder Query."""
    for value in (
        request.headers.get(REASON_HEADER),
        request.cookies.get(REASON_COOKIE),
        request.query_params.get("reason"),
    ):
        text = str(value or "").strip()
        if text:
            return text
    return ""


def _actor_for(request: Request, user: dict) -> Actor:
    """Audit-Kontext für Krypto-Zugriffe (inkl. Begründung/Request-ID)."""
    return Actor(
        user_id=str(user.get("id")) if user.get("id") else None,
        username=str(user.get("username") or ""),
        role=str(user.get("role") or ROLE_USER),
        reason=admin_reason(request),
        request_id=str(getattr(request.state, "request_id", "") or ""),
    )


async def require_token(request: Request) -> None:
    """FastAPI-Dependency: prüft Anmeldung (Benutzerkonten) bzw. den Shared-Token.

    Im Mehrbenutzer-Betrieb wird der angemeldete Benutzer in ``request.state.user``
    hinterlegt; der bisherige ``SMEMO_API_TOKEN`` bleibt als Break-Glass-Zugang
    (Admin) gültig.
    """
    settings: Settings = request.app.state.settings
    if not settings.multi_user:
        if not settings.token_required:
            return
        if not shared_token_ok(request, settings):
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED,
                detail="Ungültiges oder fehlendes Pre-Secret (SMEMO_API_TOKEN).",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return

    # Break-Glass: gültiges Pre-Secret gilt als Admin – abschaltbar über
    # ``SMEMO_BREAK_GLASS=false`` (empfohlen, sobald Benutzerkonten genutzt werden).
    if settings.break_glass and shared_token_ok(request, settings):
        request.state.user = {
            "id": None,
            "username": "(api-token)",
            "role": ROLE_ADMIN,
            "via": "token",
        }
        set_actor(_actor_for(request, request.state.user))
        return

    auth = request.app.state.context.auth
    user = auth.user_for_token(extract_session_token(request))
    if user is None:
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED,
            detail="Anmeldung erforderlich.",
            headers={"WWW-Authenticate": "Bearer"},
        )
    request.state.user = user
    set_actor(_actor_for(request, user))

    # CSRF-Schutz für zustandsändernde Anfragen, die über das Cookie kommen.
    if request.method not in SAFE_METHODS and request.cookies.get(SESSION_COOKIE):
        header = request.headers.get(CSRF_HEADER, "").strip()
        expected = str(user.get("csrf_token") or "")
        if not header or not expected or not secrets.compare_digest(header, expected):
            raise HTTPException(
                status.HTTP_403_FORBIDDEN,
                detail="CSRF-Token fehlt oder ist ungültig.",
            )
