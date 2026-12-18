"""Health, Systeminfo, Auth und Formatliste.

``public_router`` ist absichtlich ohne Token-Prüfung (Healthcheck, Login).
Alles andere hängt an der Token-Dependency aus ``main.py``.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import secrets
import subprocess
from pathlib import Path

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
    TotpRequired,
)
from ..clientinfo import describe_client, ip_scope
from ..config import __version__ as app_version
from ..exporters import FORMATS
from ..llm import is_local_llm_url
from ..logs import read_entries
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


def _cuda_available() -> bool:
    """CUDA im Container nutzbar? (CTranslate2 zählt die Geräte)"""
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count()) > 0
    except Exception:  # noqa: BLE001 - fehlendes Paket/Laufzeitproblem
        return False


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
    # Optionaler TOTP-Code (nur nötig, wenn für das Konto aktiviert).
    totp: str | None = Field(default=None, max_length=16)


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


class TotpEnableRequest(BaseModel):
    """Code aus der Authenticator-App zum Abschließen der Einrichtung."""

    code: str = Field(min_length=6, max_length=16)


class TotpDisableRequest(BaseModel):
    """2FA deaktivieren: Passwort (und bei aktivem 2FA zusätzlich Code)."""

    password: str = Field(min_length=1, max_length=256)
    code: str | None = Field(default=None, max_length=16)


def _cookie_secure(request: Request) -> bool:
    """``Secure``-Flag: hinter TLS immer, sonst abhängig vom Schema."""
    settings = context(request).settings
    return settings.cookie_secure_always or request.url.scheme == "https"


# -- Rate-Limit (Gate/Login) ---------------------------------------------------
RATE_LIMIT_DETAIL = "Zu viele Fehlversuche – bitte einen Moment warten."

#: Nach korrektem Gate-Token sind Login-Fehler absichtlich generisch:
#: Sie verraten nicht, ob Benutzer, Passwort, 2FA-Code oder Kontostatus
#: die Ursache sind. Der echte Grund steht nur im Anmeldeverlauf/Log.
GENERIC_LOGIN_FAILED = (
    "Anmeldung fehlgeschlagen – Benutzername/Passwort oder 2FA-Code falsch."
)
SERVER_ERROR_LOGIN = (
    "Anmeldung derzeit nicht möglich (Serverfehler). Bitte später erneut versuchen."
)
#: Ein noch fehlender 2FA-Code ist kein Fehler, sondern der nächste Schritt.
NEEDS_TOTP_DETAIL = "2FA-Code erforderlich."


def _client_host(request: Request) -> str:
    client = request.client
    host = (client.host if client and client.host else "").strip()
    return host or "unbekannt"


def _log_login(
    request: Request,
    *,
    user: dict | None = None,
    username: str = "",
    success: bool,
    method: str,
    reason: str = "",
) -> None:
    """Login-Versuch protokollieren (für das Konto-Profil)."""
    try:
        ctx = context(request)
        target = user
        if target is None and username:
            # Fehlversuch einem bestehenden Konto zuordnen, damit es im
            # eigenen Anmeldeverlauf sichtbar ist (unbekannte Namen: None).
            target = repo.get_user_by_name(ctx.db, username)
        ip = _client_host(request)
        agent = request.headers.get("user-agent", "")
        repo.add_login_event(
            ctx.db,
            user_id=str((target or {}).get("id") or "") or None,
            username=username or str((target or {}).get("username") or ""),
            success=success,
            method=method,
            reason=reason,
            ip=ip,
            scope=ip_scope(ip),
            client=describe_client(agent),
            user_agent=agent,
            request_id=request.headers.get("x-request-id", ""),
        )
    except Exception:  # noqa: BLE001 - Protokoll darf Login nie blockieren
        logger.debug("Login-Ereignis konnte nicht gespeichert werden", exc_info=True)


def _account_user(request: Request) -> dict:
    """Angemeldetes Benutzerkonto verlangen (kein Shared-Token)."""
    user = current_user(request)
    if user is None or not user.get("id"):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Diese Funktion ist nur mit Benutzerkonto möglich.",
        )
    return user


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
    _log_login(
        request,
        user=user,
        success=True,
        method="register",
        reason="Selbst-Registrierung",
    )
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
                payload.username or "", payload.password or "", totp_code=payload.totp
            )
        except AuthError as exc:
            reason = str(exc)
            _register_auth_failure(request, "login")
            _log_login(
                request,
                username=payload.username or "",
                success=False,
                method="password",
                reason=reason,
            )
            await asyncio.sleep(0.2)  # bremst Rate-Versuche
            # Generisch nach korrektem Gate-Token – nur der Hinweis auf das
            # 2FA-Feld bleibt konkret (sonst weiß der Nutzer nicht weiter).
            detail = NEEDS_TOTP_DETAIL if isinstance(exc, TotpRequired) else GENERIC_LOGIN_FAILED
            raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail=detail) from exc
        except Exception as exc:  # noqa: BLE001 - keine rohen Serverfehler nach außen
            logger.exception("Anmeldung fehlgeschlagen (unerwarteter Serverfehler)")
            _log_login(
                request,
                username=payload.username or "",
                success=False,
                method="password",
                reason="Serverfehler",
            )
            await asyncio.sleep(0.2)
            raise HTTPException(
                status.HTTP_500_INTERNAL_SERVER_ERROR,
                detail=SERVER_ERROR_LOGIN,
            ) from exc
        _reset_auth_limit(request, "login")
        _log_login(
            request,
            user=user,
            success=True,
            method="totp" if user.get("totp_enabled") else "password",
        )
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
        _log_login(
            request,
            username="(api-token)",
            success=False,
            method="token",
            reason="Ungültiger Token.",
        )
        await asyncio.sleep(0.3)  # bremst Rate-Versuche
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Ungültiger Token.")
    _reset_auth_limit(request, "login")
    _log_login(request, username="(api-token)", success=True, method="token")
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


@router.get("/auth/logins")
async def list_logins(
    request: Request, limit: int = Query(default=25, ge=1, le=100)
) -> dict:
    """Eigene Anmelde-Historie (Zeit, Ergebnis, Client, IP, Netz, Methode)."""
    user = _account_user(request)
    ctx = context(request)
    events = repo.list_login_events(ctx.db, user_id=str(user["id"]), limit=limit)
    return {
        "events": [
            {
                "at": row.get("at"),
                "success": bool(row.get("success")),
                "method": row.get("method") or "",
                "reason": row.get("reason") or "",
                "ip": row.get("ip") or "",
                "scope": row.get("scope") or "",
                "client": row.get("client") or "",
            }
            for row in events
        ]
    }


@router.get("/auth/totp")
async def totp_status(request: Request) -> dict:
    """2FA-Status des eigenen Kontos."""
    user = _account_user(request)
    try:
        return context(request).auth.totp_status(str(user["id"]))
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/auth/totp/setup")
async def totp_setup(request: Request) -> dict:
    """Neues TOTP-Secret erzeugen; QR-Code + Secret für die App zurückgeben."""
    user = _account_user(request)
    try:
        return context(request).auth.start_totp(
            str(user["id"]), str(user.get("username") or "")
        )
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/auth/totp/enable")
async def totp_enable(request: Request, payload: TotpEnableRequest) -> dict:
    """2FA nach erfolgreicher Code-Prüfung aktivieren."""
    user = _account_user(request)
    try:
        result = context(request).auth.enable_totp(str(user["id"]), payload.code)
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"ok": True, **result}


@router.post("/auth/totp/disable")
async def totp_disable(request: Request, payload: TotpDisableRequest) -> dict:
    """2FA deaktivieren (Passwort, bei aktivem 2FA zusätzlich Code)."""
    user = _account_user(request)
    try:
        result = context(request).auth.disable_totp(
            str(user["id"]), payload.password, payload.code
        )
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"ok": True, **result}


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
            # Effektiv genutztes Gerät (cuda kann zur Laufzeit auf cpu fallen).
            "whisper_effective_device": getattr(
                ctx.engines.stt, "effective_device", ""
            )
            or settings.whisper_device,
            "whisper_effective_compute_type": getattr(
                ctx.engines.stt, "effective_compute", ""
            )
            or settings.whisper_compute_type,
            "cuda_available": _cuda_available(),
            "whisper_language": settings.whisper_language or "auto",
            "diarization_engine": settings.diarization_engine,
            "speaker_match_threshold": settings.speaker_match_threshold,
            "ollama_url": settings.ollama_base_url,
            "ollama_model": settings.ollama_model,
            # Zeitlimit je LLM-Anfrage – die häufigste Ursache für „Timeout“.
            "ollama_timeout_seconds": settings.ollama_timeout_seconds,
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


# --- Logdatei (Admin-Diagnose im Web) ---------------------------------------
@router.get("/system/logs")
async def system_logs(
    request: Request,
    level: str = Query("INFO", max_length=16, description="Mindeststufe"),
    q: str = Query("", max_length=200, description="Textsuche (Nachricht/Logger)"),
    logger_name: str = Query("", alias="logger", max_length=160, description="Logger-Präfix"),
    file: str = Query("", max_length=160, description="Dateiname aus der Dateiliste"),
    minutes: int = Query(0, ge=0, le=10080, description="Nur die letzten N Minuten"),
    limit: int = Query(300, ge=1, le=2000, description="Maximale Anzahl Einträge"),
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict:
    """Gefilterte Log-Einträge der Anwendung (nur Admins).

    Gedacht für die Diagnose im Web – z. B. wenn eine KI-Auswertung nach
    ``SMEMO_OLLAMA_TIMEOUT_SECONDS`` (Standard 300 s) mit einem Timeout endet.
    """
    try:
        return read_entries(
            context(request).settings,
            level=level,
            query=q,
            logger_name=logger_name,
            filename=file,
            minutes=minutes,
            limit=limit,
        )
    except ValueError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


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


# --- Dashboard (Plan 08) ----------------------------------------------------
def _dir_size_bytes(root: Path, *, cache: dict, ttl: float = 30.0) -> int:
    import time

    now = time.monotonic()
    cached = cache.get("value")
    if cached is not None and now - float(cache.get("at") or 0) < ttl:
        return int(cached)
    total = 0
    try:
        for path in Path(root).rglob("*"):
            try:
                if path.is_file():
                    total += path.stat().st_size
            except OSError:
                continue
    except OSError:
        total = 0
    cache["value"] = total
    cache["at"] = now
    return total


@router.get("/dashboard")
async def dashboard(
    request: Request, _admin: None = Depends(require_admin_in_multi_user)
) -> dict:
    """Betriebsüberblick (Admin): Mengen, Speicher, Modelle, Fehler."""
    ctx = context(request)
    db = ctx.db
    settings = ctx.settings

    totals = db.query_one(
        "SELECT COUNT(*) AS total, COALESCE(SUM(duration_ms), 0) AS duration FROM sessions"
    ) or {}
    by_status = {
        str(row["status"]): int(row["count"])
        for row in db.query("SELECT status, COUNT(*) AS count FROM sessions GROUP BY status")
    }
    today = utcnow_iso()[:10]
    today_row = db.query_one(
        "SELECT COUNT(*) AS total FROM sessions WHERE created_at >= ?",
        (f"{today}T00:00:00",),
    ) or {}
    analyses = db.query_one("SELECT COUNT(*) AS total FROM analyses") or {}
    chats = db.query_one("SELECT COUNT(*) AS total FROM chats") or {}

    cache = getattr(request.app.state, "dashboard_size_cache", None)
    if cache is None:
        cache = {}
        request.app.state.dashboard_size_cache = cache
    storage: dict[str, int] = {}
    for area in ("raw", "work", "exports", "profiles", "chats", "tmp"):
        storage[area] = _dir_size_bytes(
            settings.data_root / area, cache=cache.setdefault(area, {})
        )
    try:
        storage["database"] = settings.db_path.stat().st_size
    except OSError:
        storage["database"] = 0

    health = await ctx.llm.health_all()
    models = [
        {
            "name": name,
            "available": bool(status.available),
            "detail": status.detail,
            "active_model": status.active_model,
        }
        for name, status in health.items()
    ]
    pull = getattr(request.app.state, "model_pull", {}) or {}
    return {
        "sessions": {
            "total": int(totals.get("total") or 0),
            "duration_ms": int(totals.get("duration") or 0),
            "today": int(today_row.get("total") or 0),
            "by_status": by_status,
        },
        "analyses": int(analyses.get("total") or 0),
        "chats": int(chats.get("total") or 0),
        "active_captures": int(by_status.get("capturing", 0)),
        "worker": ctx.worker.describe(),
        "storage_bytes": storage,
        "models": models,
        "model_pull": {
            "status": pull.get("status"),
            "model": pull.get("model"),
            "detail": pull.get("detail"),
        },
        "events": repo.recent_events(db, limit=15),
        "multi_user": settings.multi_user,
    }


# --- Control Panel (Plan 10) ------------------------------------------------
class ShareTokenRotate(BaseModel):
    pass


@router.get("/system/share-token")
async def share_token_status(
    request: Request, _admin: None = Depends(require_admin_in_multi_user)
) -> dict:
    runtime = getattr(request.app.state, "runtime", None)
    settings = context(request).settings
    return {
        "rotated": bool(runtime and runtime.has_rotated_token()),
        "set_at": runtime.share_token_set_at() if runtime else "",
        "env_set": bool(settings.api_token.strip()),
        "rotation_allowed": settings.allow_token_rotation,
    }


@router.post("/system/share-token/rotate")
async def share_token_rotate(
    request: Request, _admin: None = Depends(require_admin_in_multi_user)
) -> dict:
    settings = context(request).settings
    runtime = getattr(request.app.state, "runtime", None)
    if not settings.allow_token_rotation:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="Token-Rotation ist deaktiviert."
        )
    if runtime is None:
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Laufzeit-Einstellungen fehlen.",
        )
    token = secrets.token_urlsafe(32)
    runtime.set_share_token(token)
    logger.warning(
        "Share-Token rotiert durch %s",
        (current_user(request) or {}).get("username") or "admin",
    )
    return {"token": token, "set_at": runtime.share_token_set_at()}


def _renew_certificate(settings) -> dict:
    from urllib.parse import urlparse

    from ..certificates import CertificateRequest, issue_server_certificate

    host = "smemo.lan"
    if settings.public_origin_url:
        host = urlparse(settings.public_origin_url).hostname or host
    ips: list[str] = []
    for item in settings.allowed_host_list:
        try:
            ipaddress.ip_address(item)
            ips.append(item)
        except ValueError:
            continue
    bundle = issue_server_certificate(
        settings.certs_dir,
        CertificateRequest(hostname=host, ip_addresses=tuple(ips)),
        force=True,
    )
    reloaded = False
    detail = ""
    if settings.tls_reload_command:
        try:
            proc = subprocess.run(
                settings.tls_reload_command, shell=True, capture_output=True,
                text=True, timeout=60,
            )
            reloaded = proc.returncode == 0
            detail = ((proc.stdout or "") + (proc.stderr or "")).strip()[:300]
        except Exception as exc:  # noqa: BLE001 - Reload ist best effort
            detail = f"Reload fehlgeschlagen: {exc}"
    return {
        "renewed": True,
        "hostname": bundle.hostname,
        "not_after": bundle.not_after.date().isoformat() if bundle.not_after else "",
        "reloaded": reloaded,
        "detail": detail,
    }


@router.get("/system/tls")
async def tls_status(
    request: Request, _admin: None = Depends(require_admin_in_multi_user)
) -> dict:
    settings = context(request).settings
    server_cert = settings.certs_dir / "server.crt"
    not_after = ""
    try:
        from cryptography import x509

        if server_cert.is_file():
            cert = x509.load_pem_x509_certificate(server_cert.read_bytes())
            not_after = cert.not_valid_after_utc.date().isoformat()
    except Exception:  # noqa: BLE001 - Status ist optional
        not_after = ""
    return {
        "certs_dir": str(settings.certs_dir),
        "server_cert": str(server_cert),
        "not_after": not_after,
        "renew_allowed": settings.allow_tls_renew,
    }


@router.post("/system/tls/renew")
async def tls_renew(
    request: Request, _admin: None = Depends(require_admin_in_multi_user)
) -> dict:
    settings = context(request).settings
    if not settings.allow_tls_renew:
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="Zertifikatserneuerung ist deaktiviert."
        )
    return await asyncio.to_thread(_renew_certificate, settings)


@public_router.get("/i18n")
async def i18n_dictionary(request: Request) -> dict:
    """Übersetzungen der aktiven Sprache (für die JS-Oberfläche)."""
    from ..i18n import translations_for

    lang = str(getattr(request.state, "lang", "de"))
    return {"lang": lang, "t": translations_for(lang)}
