"""Health, Systeminfo, Auth und Formatliste.

``public_router`` ist absichtlich ohne Token-Prüfung (Healthcheck, Login).
Alles andere hängt an der Token-Dependency aus ``main.py``.
"""

from __future__ import annotations

import asyncio
import logging
import secrets

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from .. import repository as repo
from ..audio import ffmpeg_available
from ..auth import (
    CSRF_COOKIE,
    ROLE_ADMIN,
    SESSION_COOKIE,
    AuthError,
)
from ..config import __version__ as app_version
from ..exporters import FORMATS
from ..llm import is_local_llm_url
from ..ratelimit import RateLimiter
from ..security import (
    GATE_COOKIE,
    TOKEN_COOKIE,
    extract_session_token,
    gate_digest,
    gate_token_ok,
    shared_token_ok,
)
from ..utils import utcnow_iso
from .deps import (
    AppContext,
    context,
    current_user,
    is_admin,
    require_admin_in_multi_user,
)

logger = logging.getLogger(__name__)

public_router = APIRouter(prefix="/api", tags=["system"])
router = APIRouter(prefix="/api", tags=["system"])


def _stt_threads(engine: object, default: int) -> int:
    """Tatsächliche STT-Threads (falls die Engine sie kennt) für die Diagnose."""
    getter = getattr(engine, "cpu_threads", None)
    if callable(getter):
        try:
            return int(getter())
        except (TypeError, ValueError):
            pass
    return int(default)


def _profile_count(request: Request, ctx: AppContext) -> int:
    """Anzahl sichtbarer Voice-Profile (Admin sieht alle)."""
    user = current_user(request)
    scope = None if (user is None or is_admin(user)) else str(user.get("id") or "")
    return len(repo.list_profiles(ctx.db, user_id=scope))


class LoginRequest(BaseModel):
    # Entweder Benutzername+Passwort (Mehrbenutzer-Betrieb) oder API-Token.
    token: str | None = Field(default=None, max_length=256)
    username: str | None = Field(default=None, max_length=64)
    password: str | None = Field(default=None, max_length=256)


class GateRequest(BaseModel):
    """Zugangs-Token (Gate) vor der Anmeldung."""

    token: str = Field(min_length=1, max_length=256)


class RegisterRequest(BaseModel):
    """Selbst-Registrierung: Konto anlegen (nur mit gültigem Gate-Token)."""

    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=256)


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)


def _cookie_secure(request: Request) -> bool:
    """``Secure``-Flag: hinter TLS immer, sonst abhängig vom Schema."""
    settings = context(request).settings
    return settings.cookie_secure_always or request.url.scheme == "https"


# -- Rate-Limit (Gate/Login) ---------------------------------------------------
RATE_LIMIT_DETAIL = "Zu viele Fehlversuche – bitte einen Moment warten."


def _client_host(request: Request) -> str:
    client = request.client
    host = (client.host if client and client.host else "").strip()
    return host or "unbekannt"


def _auth_limiter(request: Request) -> RateLimiter | None:
    return getattr(request.app.state, "auth_limiter", None)


def _limit_key(request: Request, scope: str) -> str:
    return f"{scope}:{_client_host(request)}"


def _check_auth_limit(request: Request, scope: str) -> None:
    limiter = _auth_limiter(request)
    if limiter is None:
        return
    allowed, retry_after = limiter.check(_limit_key(request, scope))
    if not allowed:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            detail=RATE_LIMIT_DETAIL,
            headers={"Retry-After": str(max(1, int(retry_after)))},
        )


def _register_auth_failure(request: Request, scope: str) -> None:
    limiter = _auth_limiter(request)
    if limiter is not None:
        limiter.register(_limit_key(request, scope))


def _reset_auth_limit(request: Request, scope: str) -> None:
    limiter = _auth_limiter(request)
    if limiter is not None:
        limiter.reset(_limit_key(request, scope))


def _set_auth_cookies(response: Response, request: Request, token: str, csrf: str) -> None:
    settings = context(request).settings
    max_age = max(60, settings.session_ttl_hours * 3600)
    response.set_cookie(
        SESSION_COOKIE,
        token,
        httponly=True,
        samesite="strict",
        secure=_cookie_secure(request),
        max_age=max_age,
        path="/",
    )
    # CSRF-Cookie ist absichtlich für JavaScript lesbar (Double-Submit-Verfahren).
    response.set_cookie(
        CSRF_COOKIE,
        csrf,
        httponly=False,
        samesite="strict",
        secure=_cookie_secure(request),
        max_age=max_age,
        path="/",
    )


def _clear_auth_cookies(response: Response) -> None:
    response.delete_cookie(SESSION_COOKIE, path="/")
    response.delete_cookie(CSRF_COOKIE, path="/")


@public_router.get("/health")
async def health(request: Request) -> dict:
    """Minimaler Healthcheck (Docker/CLI). Ohne Token nur Status + Zeit."""
    ctx = context(request)
    payload: dict = {"status": "ok", "time": utcnow_iso()}
    if not ctx.settings.token_required:
        payload["engines"] = {
            kind: {"name": item.name, "available": item.available}
            for kind, item in ctx.engines.statuses().items()
        }
        payload["version"] = app_version
    return payload


@public_router.get("/auth/status")
async def auth_status(request: Request) -> dict:
    settings = context(request).settings
    return {
        "multi_user": settings.multi_user,
        "token_required": settings.token_required,
        # Gate: Zugangs-Token muss im Mehrbenutzer-Betrieb vor dem Login kommen.
        "gate_required": bool(settings.multi_user and settings.token_required),
        "gate_ok": gate_token_ok(request, settings),
        # Diagnose für UI/Launcher (keine Geheimnisse):
        "gate_mode": settings.gate_mode,
        "allow_insecure": settings.allow_insecure,
        "break_glass": settings.break_glass,
        "registration": bool(settings.multi_user and settings.allow_registration),
        "public_origin": settings.public_origin_url,
        "https": settings.https_enabled or request.url.scheme == "https",
    }


@public_router.post("/auth/gate")
async def auth_gate(request: Request, payload: GateRequest) -> Response:
    """Zugangs-Token prüfen und (als Digest) in einem HttpOnly-Cookie merken."""
    settings = context(request).settings
    if not settings.token_required:
        return JSONResponse({"ok": True, "gate_required": False})
    _check_auth_limit(request, "gate")
    provided = (payload.token or "").strip()
    if not provided or not secrets.compare_digest(provided, settings.api_token):
        _register_auth_failure(request, "gate")
        await asyncio.sleep(0.2)  # bremst Rate-Versuche
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, detail="Ungültiger Zugangs-Token."
        )
    _reset_auth_limit(request, "gate")
    response = JSONResponse({"ok": True, "gate_required": True})
    response.set_cookie(
        GATE_COOKIE,
        gate_digest(settings.api_token),
        httponly=True,
        samesite="strict",
        secure=_cookie_secure(request),
        max_age=max(60, settings.session_ttl_hours * 3600),
        path="/",
    )
    return response


@public_router.post("/auth/register")
async def register(request: Request, payload: RegisterRequest) -> Response:
    """Selbst-Registrierung: mit gültigem Gate-Token ein Benutzerkonto anlegen.

    Legt **immer** die Rolle ``user`` an (nie Admin) und meldet direkt an.
    Ohne Gate-Token, bei deaktivierten Konten oder abgeschalteter Registrierung
    wird der Wunsch abgelehnt.
    """
    ctx = context(request)
    settings = ctx.settings
    if not settings.multi_user:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Benutzerkonten sind deaktiviert (SMEMO_MULTI_USER=false).",
        )
    if not settings.allow_registration:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail="Selbst-Registrierung ist deaktiviert (SMEMO_ALLOW_REGISTRATION=false).",
        )
    if settings.token_required and not gate_token_ok(request, settings):
        await asyncio.sleep(0.2)
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail=(
                "Zugangs-Token erforderlich – bitte zuerst den gemeinsamen Token "
                "auf der Zugangsseite eingeben."
            ),
        )
    _check_auth_limit(request, "register")
    try:
        ctx.auth.register(payload.username, payload.password)
        user, token, csrf = ctx.auth.login(payload.username, payload.password)
    except AuthError as exc:
        _register_auth_failure(request, "register")
        await asyncio.sleep(0.2)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    _reset_auth_limit(request, "register")
    response = JSONResponse(
        {"ok": True, "user": user, "csrf_token": csrf, "registered": True}
    )
    _set_auth_cookies(response, request, token, csrf)
    return response


@public_router.get("/auth/me")
async def auth_me(request: Request) -> dict:
    """Aktueller Anmeldezustand (immer 200; ``authenticated`` entscheidet)."""
    settings = context(request).settings
    if not settings.multi_user:
        authenticated = shared_token_ok(request, settings) or not settings.token_required
        return {
            "multi_user": False,
            "authenticated": authenticated,
            "user": {"id": None, "username": "(token)", "role": ROLE_ADMIN}
            if authenticated
            else None,
        }
    user = context(request).auth.user_for_token(extract_session_token(request))
    if user is None:
        return {"multi_user": True, "authenticated": False, "user": None}
    return {
        "multi_user": True,
        "authenticated": True,
        "user": {key: value for key, value in user.items() if key != "csrf_token"},
    }


@public_router.post("/auth/login")
async def login(request: Request, payload: LoginRequest) -> Response:
    """Anmeldung per Benutzerkonto (Mehrbenutzer) oder per API-Token."""
    ctx = context(request)
    settings = ctx.settings
    # Fehlversuche je Client-IP begrenzen (ergänzt die Kontosperre).
    _check_auth_limit(request, "login")

    # Zugangs-Token (Gate): ohne gültigen Token ist keine Anmeldung möglich.
    if settings.multi_user and settings.token_required and not gate_token_ok(request, settings):
        await asyncio.sleep(0.2)
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail=(
                "Zugangs-Token erforderlich – bitte zuerst den gemeinsamen Token "
                "auf der Zugangsseite eingeben."
            ),
        )

    if payload.username or payload.password:
        if not settings.multi_user:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail="Benutzerkonten sind deaktiviert (SMEMO_MULTI_USER=false).",
            )
        try:
            user, token, csrf = ctx.auth.login(
                payload.username or "", payload.password or ""
            )
        except AuthError as exc:
            _register_auth_failure(request, "login")
            await asyncio.sleep(0.2)  # bremst Rate-Versuche
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc
        _reset_auth_limit(request, "login")
        response = JSONResponse(
            {"ok": True, "multi_user": True, "user": user, "csrf_token": csrf}
        )
        _set_auth_cookies(response, request, token, csrf)
        return response

    # Legacy: Shared-Token (Break-Glass) – nur wenn einer konfiguriert ist.
    provided = (payload.token or "").strip()
    if not settings.token_required:
        return JSONResponse({"ok": True, "token_required": False})
    if not provided or not secrets.compare_digest(provided, settings.api_token):
        _register_auth_failure(request, "login")
        await asyncio.sleep(0.3)  # bremst Rate-Versuche
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Ungültiger Token.")
    _reset_auth_limit(request, "login")
    response = JSONResponse({"ok": True, "token_required": True})
    response.set_cookie(
        # Nur der Digest liegt im Cookie – der Token selbst nie im Browserprofil.
        TOKEN_COOKIE,
        gate_digest(settings.api_token),
        httponly=True,
        samesite="strict",
        secure=_cookie_secure(request),
        max_age=12 * 60 * 60,
        path="/",
    )
    return response


@public_router.post("/auth/logout")
async def logout(request: Request) -> Response:
    ctx = context(request)
    token = extract_session_token(request)
    if token:
        try:
            ctx.auth.logout(token)
        except Exception:  # noqa: BLE001 - Abmelden darf nie scheitern
            logger.debug("Sitzung konnte nicht widerrufen werden", exc_info=True)
    response = JSONResponse({"ok": True})
    _clear_auth_cookies(response)
    response.delete_cookie(TOKEN_COOKIE, path="/")
    return response


@router.post("/auth/password")
async def change_password(request: Request, payload: PasswordChange) -> dict:
    """Eigenes Passwort ändern (nur mit Benutzerkonto)."""
    ctx = context(request)
    user = current_user(request)
    if user is None or not user.get("id"):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Passwort ändern ist nur mit Benutzerkonto möglich.",
        )
    try:
        ctx.auth.change_password(
            str(user["id"]), payload.current_password, payload.new_password
        )
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"ok": True}


@router.get("/system/info")
async def system_info(
    request: Request, _admin: None = Depends(require_admin_in_multi_user)
) -> dict:
    """Systemstatus/-diagnose. Im Mehrbenutzer-Betrieb nur für Admins."""
    ctx = context(request)
    settings = ctx.settings
    statuses = ctx.engines.statuses()
    llm_health_map = await ctx.llm.health_all()
    default_provider = ctx.llm.default_provider
    llm_health = llm_health_map.get(default_provider) or await ctx.llm.health(None)
    default_info = ctx.llm.info(None)
    llm_allowed, llm_reason = is_local_llm_url(
        default_info.url or settings.ollama_base_url, allow_remote=settings.allow_remote_llm
    )
    return {
        "version": app_version,
        "config": {
            "host": settings.host,
            "port": settings.port,
            "token_required": settings.token_required,
            "mock_pipeline": settings.mock_pipeline,
            # Arbeits-Thread der Pipeline (Kerne/Priorität) – hilft bei Diagnose
            # „Web-UI reagiert während der Verarbeitung langsam“.
            "pipeline_worker": ctx.worker.describe(),
            "stt_threads": _stt_threads(ctx.engines.stt, settings.whisper_cpu_threads),
            "stt_engine": settings.stt_engine,
            "whisper_model": settings.whisper_model,
            "whisper_device": settings.whisper_device,
            "whisper_compute_type": settings.whisper_compute_type,
            "whisper_language": settings.whisper_language or "auto",
            "diarization_engine": settings.diarization_engine,
            "speaker_match_threshold": settings.speaker_match_threshold,
            "ollama_url": settings.ollama_base_url,
            "ollama_model": settings.ollama_model,
            "allow_remote_llm": settings.allow_remote_llm,
            "auto_analyze_template": settings.auto_analyze_template,
            "max_upload_mb": settings.max_upload_mb,
            "max_chunk_mb": settings.max_chunk_mb,
            "capture_session_ttl_minutes": settings.capture_session_ttl_minutes,
            "data_dir": str(settings.data_root),
            "models_dir": str(settings.models_root),
        },
        "engines": {
            kind: {"name": item.name, "available": item.available, "detail": item.detail}
            for kind, item in statuses.items()
        },
        "llm": {
            "backend": default_provider,
            "provider_type": ctx.llm.provider_type(default_provider),
            "available": llm_health.available,
            "detail": llm_health.detail,
            "models": llm_health.models,
            "active_model": llm_health.active_model or default_info.default_model,
            "providers": [
                {
                    **ctx.llm.info(name).as_dict(),
                    "available": bool(status.available),
                    "detail": status.detail,
                }
                for name, status in llm_health_map.items()
            ],
        },
        "llm_url_allowed": llm_allowed,
        "llm_url_reason": llm_reason,
        "ffmpeg_available": ffmpeg_available(settings),
        "profile_count": _profile_count(request, ctx),
        "multi_user": settings.multi_user,
        # Verschlüsselung: Envelope (DEK/KEK), Dateien und Key-Versionen.
        "encryption": {
            "files": bool(settings.encrypt_files),
            "fields": bool(settings.encrypt_fields),
            "envelope": True,
            "key_id": ctx.keyring.key_id,
            "master_version": ctx.keyring.active_version,
            "master_versions": list(ctx.keyring.versions),
            "admin_key_version": ctx.keys.admin_keyring.active_version,
            "master_key_created_now": bool(getattr(ctx.keyring, "created", False)),
        },
        "user": {key: value for key, value in (current_user(request) or {}).items()
                 if key != "csrf_token"},
        "formats": [
            {"key": item.key, "label": item.label, "extension": item.extension}
            for item in FORMATS.values()
        ],
    }


@router.get("/exports/formats")
async def export_formats() -> dict:
    return {
        "formats": [
            {"key": item.key, "label": item.label, "extension": item.extension}
            for item in FORMATS.values()
        ]
    }


# --- Audit-Log (Admin-Zugriffe, manipulationssicher) ------------------------
@router.get("/system/audit")
async def audit_entries(
    request: Request,
    limit: int = Query(100, ge=1, le=1000),
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict:
    """Letzte Audit-Einträge (Metadaten, keine Nutzdaten)."""
    return {"entries": context(request).audit.entries(limit)}


@router.get("/system/audit/verify")
async def audit_verify(
    request: Request, _admin: None = Depends(require_admin_in_multi_user)
) -> dict:
    """Hash-Kette und HMACs des Audit-Logs prüfen."""
    return context(request).audit.verify()
