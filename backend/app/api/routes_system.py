"""Health, Systeminfo, Auth und Formatliste.

``public_router`` ist absichtlich ohne Anmeldeprüfung (Healthcheck, Login).
Alles andere hängt an der Anmelde-Dependency aus ``main.py``.
"""

from __future__ import annotations

import asyncio
import ipaddress
import logging
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from typing import Any, get_type_hints

from .. import repository as repo
from .. import webauthn as webauthn_util
from ..audio import ffmpeg_available
from ..auth import (
    CSRF_COOKIE,
    ROLE_ADMIN,
    SESSION_COOKIE,
    USAGE_PASSWORDLESS,
    USAGE_SECOND_FACTOR,
    AuthError,
    TotpRequired,
    WebAuthnRequired,
)
from ..clientinfo import describe_client, ip_scope
from ..config import Settings, persist_config_values
from ..config import __version__ as app_version
from ..exporters import FORMATS
from ..gpu import gpu_stats as _gpu_stats
from ..hardware import hardware_report as _hardware_report
from ..llm import TaskConfig, is_local_llm_url
from ..logs import read_entries
from ..ratelimit import RateLimiter
from ..security import extract_session_token
from ..stt import catalog as stt_catalog
from ..stt import cuda_available as _stt_cuda_available
from ..stt import cuda_compute_types as _stt_cuda_compute_types
from ..stt import cuda_usable as _stt_cuda_usable
from ..utils import utcnow, utcnow_iso
from .deps import (
    AppContext,
    activity_client,
    can_access_session,
    context,
    current_user,
    is_admin,
    record_activity,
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
    return _stt_cuda_available()


def _transcription_status(ctx, settings) -> dict:
    """Kurzstatus der Transkription (Gerät, CUDA-Nutzbarkeit, Fallback-Grund)."""
    engine = ctx.engines.stt
    return {
        "engine": settings.stt_engine,
        "wanted_device": settings.whisper_device,
        "effective_device": getattr(engine, "effective_device", "")
        or settings.whisper_device,
        "effective_compute": getattr(engine, "effective_compute", "")
        or settings.whisper_compute_type,
        "cuda_available": _stt_cuda_available(),
        "cuda_usable": _stt_cuda_usable(),
        "cuda_compute_types": list(_stt_cuda_compute_types()),
        "fallback_reason": str(getattr(engine, "fallback_reason", "") or ""),
    }


def _profile_count(request: Request, ctx: AppContext) -> int:
    """Anzahl sichtbarer Voice-Profile (Admin sieht alle)."""
    user = current_user(request)
    if is_admin(user):
        # Die Statistik benötigt keine entschlüsselten Namen anderer Konten.
        row = ctx.db.query_one("SELECT COUNT(*) AS total FROM voice_profiles")
        return int(row["total"])
    scope = None if user is None else str(user.get("id") or "")
    return len(repo.list_profiles(ctx.db, user_id=scope))


class LoginRequest(BaseModel):
    # Benutzername + Passwort (immer; es gibt keinen API-Token mehr).
    username: str = Field(default=None, max_length=64)
    password: str = Field(default=None, max_length=256)
    # Optionaler TOTP-Code (nur nötig, wenn für das Konto aktiviert).
    totp: str | None = Field(default=None, max_length=16)


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)


class PreferencesUpdate(BaseModel):
    # Anzahl der „letzten“ Sessions, die im Chat-Kontext oben angezeigt werden.
    context_latest_limit: int = Field(default=5, ge=1, le=50)


class TotpEnableRequest(BaseModel):
    """Code aus der Authenticator-App zum Abschließen der Einrichtung."""

    code: str = Field(min_length=6, max_length=16)


class TotpDisableRequest(BaseModel):
    """2FA deaktivieren: Passwort (und bei aktivem 2FA zusätzlich Code)."""

    password: str = Field(min_length=1, max_length=256)
    code: str | None = Field(default=None, max_length=16)


class WebAuthnCredentialPayload(BaseModel):
    """Browser-Antwort (``PublicKeyCredential``-JSON) für eine Zeremonie."""

    challenge_id: str = Field(min_length=1, max_length=128)
    credential: dict = Field(default_factory=dict)


class WebAuthnRegisterBegin(BaseModel):
    """Registrierung starten: Verwendungszweck + Re-Auth mit Passwort/2FA."""

    usage: str = Field(default=USAGE_SECOND_FACTOR, pattern="^(second_factor|passwordless)$")
    password: str | None = Field(default=None, max_length=256)
    totp: str | None = Field(default=None, max_length=16)


class WebAuthnRegisterFinish(WebAuthnCredentialPayload):
    label: str = Field(default="", max_length=80)


class WebAuthnRename(BaseModel):
    label: str = Field(default="", max_length=80)


class PasswordlessBegin(BaseModel):
    """Passwortloser Login: Benutzername ist Pflicht (Konto-Zuordnung)."""

    username: str = Field(default="", max_length=64)


class PasswordlessDisable(BaseModel):
    """Passwortlose Anmeldung beenden und ein (neues) Passwort setzen."""

    new_password: str = Field(min_length=8, max_length=256)
    keep_as_second_factor: bool = True


class DeviceStartRequest(BaseModel):
    """Geräte-Anmeldung starten (RFC 8628): Name der App ist optional."""

    client_name: str = Field(default="", max_length=80)


class DeviceTokenRequest(BaseModel):
    """App fragt den Status der Geräte-Anmeldung ab."""

    device_code: str = Field(min_length=1, max_length=256)


class DeviceApproveRequest(BaseModel):
    """Browser bestätigt (oder lehnt) den kurzen User-Code ab."""

    user_code: str = Field(min_length=1, max_length=32)
    approve: bool = True


def _cookie_secure(request: Request) -> bool:
    """``Secure``-Flag: hinter TLS immer, sonst abhängig vom Schema."""
    settings = context(request).settings
    return settings.cookie_secure_always or request.url.scheme == "https"


# -- Rate-Limit (Login) --------------------------------------------------------
RATE_LIMIT_DETAIL = "Zu viele Fehlversuche – bitte einen Moment warten."

#: Login-Fehler sind absichtlich generisch:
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
    """Minimaler Healthcheck (Docker/CLI). Öffentlich, ohne Geheimnisse."""
    ctx = context(request)
    return {
        "status": "ok",
        "time": utcnow_iso(),
        "version": app_version,
        "engines": {
            kind: {"name": item.name, "available": item.available}
            for kind, item in ctx.engines.statuses().items()
        },
    }


@public_router.get("/auth/status")
async def auth_status(request: Request) -> dict:
    settings = context(request).settings
    return {
        "multi_user": settings.multi_user,
        "public_origin": settings.public_origin_url,
        "https": settings.https_enabled or request.url.scheme == "https",
    }


@public_router.get("/auth/me")
async def auth_me(request: Request) -> dict:
    """Aktueller Anmeldezustand (immer 200; ``authenticated`` entscheidet)."""
    settings = context(request).settings
    if not settings.multi_user:
        # Ohne Benutzerkonten (nur Tests/lokale Entwicklung) ist alles erlaubt.
        return {
            "multi_user": False,
            "authenticated": True,
            "user": {"id": None, "username": "", "role": ROLE_ADMIN},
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
    """Anmeldung mit Benutzername und Passwort (inkl. optionalem TOTP)."""
    ctx = context(request)
    settings = ctx.settings
    if not settings.multi_user:
        return JSONResponse({"ok": True, "multi_user": False})
    # Fehlversuche je Client-IP begrenzen (ergänzt die Kontosperre am Konto).
    _check_auth_limit(request, "login")
    rp_id = webauthn_util.rp_id_from(settings.public_origin_url, request)
    try:
        user, token, csrf = ctx.auth.login(
            payload.username or "",
            payload.password or "",
            totp_code=payload.totp,
        )
    except WebAuthnRequired as exc:
        # Passwort korrekt – nächster Schritt ist der Hardware-Schlüssel
        # (kein Fehlversuch, keine Sperre).
        try:
            started = ctx.auth.begin_webauthn_login(exc.user_id, rp_id)
        except AuthError as inner:
            _log_login(
                request,
                username=payload.username or "",
                success=False,
                method="webauthn",
                reason=str(inner),
            )
            raise HTTPException(
                status.HTTP_401_UNAUTHORIZED, detail=GENERIC_LOGIN_FAILED
            ) from inner
        return JSONResponse(
            {
                "ok": False,
                "next": "webauthn",
                "multi_user": True,
                "challenge_id": started["challenge_id"],
                "options": started["options"],
            }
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
        # Generisch – nur der Hinweis auf das 2FA-Feld bleibt konkret.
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
    return response


def _public_origin(request: Request) -> str:
    """Öffentliche Basis-URL für den Bestätigungslink (Fallback: Request-URL)."""
    origin = str(context(request).settings.public_origin_url or "").strip().rstrip("/")
    return origin or str(request.base_url).rstrip("/")


@public_router.post("/auth/device/start")
async def device_start(request: Request, payload: DeviceStartRequest) -> JSONResponse:
    """Geräte-Anmeldung starten: Die App zeigt den Code, der Browser bestätigt ihn."""
    ctx = context(request)
    if not ctx.settings.multi_user:
        return JSONResponse({"ok": False, "multi_user": False})
    _check_auth_limit(request, "device")
    info = ctx.auth.start_device_authorization(payload.client_name or "")
    origin = _public_origin(request)
    return JSONResponse(
        {
            "device_code": info["device_code"],
            "user_code": info["user_code"],
            "verification_uri": f"{origin}/device",
            "verification_uri_complete": (
                f"{origin}/device?code={quote(info['user_code'])}"
            ),
            "expires_in": info["expires_in"],
            "interval": info["interval"],
        }
    )


@public_router.post("/auth/device/token")
async def device_token(request: Request, payload: DeviceTokenRequest) -> JSONResponse:
    """App fragt den Status ab und erhält bei Bestätigung die Sitzung."""
    ctx = context(request)
    if not ctx.settings.multi_user:
        return JSONResponse(
            {"status": "approved", "token": "", "user": None, "multi_user": False}
        )
    result = ctx.auth.poll_device_authorization(payload.device_code)
    if result.get("status") == "approved":
        _log_login(request, user=result.get("user"), success=True, method="device")
    return JSONResponse(result)


@router.post("/auth/device/approve")
async def device_approve(request: Request, payload: DeviceApproveRequest) -> JSONResponse:
    """Bestätigung aus dem Browser (angemeldet): Code zuordnen oder ablehnen."""
    user = _account_user(request)
    try:
        result = context(request).auth.approve_device_authorization(
            payload.user_code, str(user.get("id")), approve=bool(payload.approve)
        )
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return JSONResponse(result)


@public_router.post("/auth/login/webauthn")
async def login_webauthn(request: Request, payload: WebAuthnCredentialPayload) -> Response:
    """Zweiter Faktor: Hardware-Schlüssel prüfen und Sitzung anlegen."""
    ctx = context(request)
    settings = ctx.settings
    if not settings.multi_user:
        return JSONResponse({"ok": True, "multi_user": False})
    _check_auth_limit(request, "login")
    rp_id = webauthn_util.rp_id_from(settings.public_origin_url, request)
    try:
        user, token, csrf = ctx.auth.finish_webauthn_login(
            payload.challenge_id, payload.credential, rp_id
        )
    except AuthError as exc:
        _register_auth_failure(request, "login")
        _log_login(request, success=False, method="webauthn", reason=str(exc))
        await asyncio.sleep(0.2)
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, detail=GENERIC_LOGIN_FAILED
        ) from exc
    except Exception as exc:  # noqa: BLE001 - keine rohen Serverfehler nach außen
        logger.exception("WebAuthn-Anmeldung fehlgeschlagen (unerwarteter Serverfehler)")
        _register_auth_failure(request, "login")
        _log_login(request, success=False, method="webauthn", reason="Serverfehler")
        await asyncio.sleep(0.2)
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, detail=SERVER_ERROR_LOGIN
        ) from exc
    _reset_auth_limit(request, "login")
    _log_login(request, user=user, success=True, method="webauthn")
    response = JSONResponse(
        {"ok": True, "multi_user": True, "user": user, "csrf_token": csrf}
    )
    _set_auth_cookies(response, request, token, csrf)
    return response


@public_router.post("/auth/webauthn/passwordless/begin")
async def passwordless_begin(request: Request, payload: PasswordlessBegin) -> dict:
    """Passwortlosen Login starten (Benutzername Pflicht)."""
    ctx = context(request)
    if not ctx.settings.multi_user:
        return {"ok": True, "multi_user": False}
    if not (payload.username or "").strip():
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, detail="Bitte den Benutzernamen eingeben."
        )
    _check_auth_limit(request, "login")
    rp_id = webauthn_util.rp_id_from(ctx.settings.public_origin_url, request)
    try:
        started = ctx.auth.begin_passwordless_login(payload.username or "", rp_id)
    except AuthError as exc:
        _log_login(
            request,
            username=payload.username or "",
            success=False,
            method="passkey",
            reason=str(exc),
        )
        await asyncio.sleep(0.2)
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, detail=GENERIC_LOGIN_FAILED
        ) from exc
    return {
        "challenge_id": started["challenge_id"],
        "options": started["options"],
    }


@public_router.post("/auth/webauthn/passwordless/finish")
async def passwordless_finish(
    request: Request, payload: WebAuthnCredentialPayload
) -> Response:
    """Passwortlosen Login abschließen und Sitzung anlegen."""
    ctx = context(request)
    if not ctx.settings.multi_user:
        return JSONResponse({"ok": True, "multi_user": False})
    _check_auth_limit(request, "login")
    rp_id = webauthn_util.rp_id_from(ctx.settings.public_origin_url, request)
    try:
        user, token, csrf = ctx.auth.finish_passwordless_login(
            payload.challenge_id, payload.credential, rp_id
        )
    except AuthError as exc:
        _register_auth_failure(request, "login")
        _log_login(request, success=False, method="passkey", reason=str(exc))
        await asyncio.sleep(0.2)
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, detail=GENERIC_LOGIN_FAILED
        ) from exc
    except Exception as exc:  # noqa: BLE001 - keine rohen Serverfehler nach außen
        logger.exception("Passkey-Anmeldung fehlgeschlagen (unerwarteter Serverfehler)")
        _register_auth_failure(request, "login")
        _log_login(request, success=False, method="passkey", reason="Serverfehler")
        await asyncio.sleep(0.2)
        raise HTTPException(
            status.HTTP_500_INTERNAL_SERVER_ERROR, detail=SERVER_ERROR_LOGIN
        ) from exc
    _reset_auth_limit(request, "login")
    _log_login(request, user=user, success=True, method="passkey")
    response = JSONResponse(
        {"ok": True, "multi_user": True, "user": user, "csrf_token": csrf}
    )
    _set_auth_cookies(response, request, token, csrf)
    return response


@router.post("/auth/passwordless/disable")
async def passwordless_disable(request: Request, payload: PasswordlessDisable) -> dict:
    """Passwortlose Anmeldung beenden und ein (neues) Passwort setzen."""
    user = _account_user(request)
    ctx = context(request)
    try:
        updated = ctx.auth.disable_passwordless(
            str(user["id"]),
            new_password=payload.new_password,
            keep_as_second_factor=bool(payload.keep_as_second_factor),
        )
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    client, ip = activity_client(request)
    repo.record_activity(
        ctx.db,
        user_id=str(user["id"]),
        kind="passwordless_disabled",
        client=client,
        ip=ip,
        details={"keep_as_second_factor": bool(payload.keep_as_second_factor)},
    )
    return {"ok": True, "user": updated}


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
    client, ip = activity_client(request)
    repo.record_activity(
        ctx.db, user_id=str(user["id"]), kind="password_changed", client=client, ip=ip
    )
    return {"ok": True}


@router.patch("/auth/preferences")
async def update_preferences(request: Request, payload: PreferencesUpdate) -> dict:
    """Eigene Einstellungen (u. a. Anzahl der „letzten“ Sessions im Chat-Kontext)."""
    user = _account_user(request)
    repo.update_user(
        context(request).db,
        str(user["id"]),
        context_latest_limit=int(payload.context_latest_limit),
    )
    fresh = repo.get_user(context(request).db, str(user["id"])) or {}
    return {"preferences": {"context_latest_limit": int(fresh.get("context_latest_limit") or 5)}}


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
    ctx = context(request)
    try:
        result = ctx.auth.enable_totp(str(user["id"]), payload.code)
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    client, ip = activity_client(request)
    repo.record_activity(
        ctx.db,
        user_id=str(user["id"]),
        kind="totp_enabled",
        client=client,
        ip=ip,
        details={"type": "authenticator"},
    )
    return {"ok": True, **result}


@router.post("/auth/totp/disable")
async def totp_disable(request: Request, payload: TotpDisableRequest) -> dict:
    """2FA deaktivieren (Passwort, bei aktivem 2FA zusätzlich Code)."""
    user = _account_user(request)
    ctx = context(request)
    try:
        result = ctx.auth.disable_totp(
            str(user["id"]), payload.password, payload.code
        )
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    client, ip = activity_client(request)
    repo.record_activity(
        ctx.db, user_id=str(user["id"]), kind="totp_disabled", client=client, ip=ip
    )
    return {"ok": True, **result}


# -- Hardware-Schlüssel (FIDO2/WebAuthn, eigenes Konto) ----------------------
@router.get("/auth/webauthn")
async def webauthn_status(request: Request) -> dict:
    """Registrierte Hardware-Schlüssel des eigenen Kontos."""
    user = _account_user(request)
    return context(request).auth.list_webauthn(str(user["id"]))


@router.post("/auth/webauthn/register/begin")
async def webauthn_register_begin(
    request: Request, payload: WebAuthnRegisterBegin
) -> dict:
    """Registrierung starten (Options + Challenge für den Browser)."""
    user = _account_user(request)
    ctx = context(request)
    rp_id = webauthn_util.rp_id_from(ctx.settings.public_origin_url, request)
    try:
        return ctx.auth.start_webauthn_registration(
            str(user["id"]),
            str(user.get("username") or ""),
            rp_id,
            usage=payload.usage,
            password=payload.password,
            totp_code=payload.totp,
        )
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/auth/webauthn/register/finish")
async def webauthn_register_finish(
    request: Request, payload: WebAuthnRegisterFinish
) -> dict:
    """Registrierung abschließen (Antwort prüfen und Schlüssel speichern)."""
    user = _account_user(request)
    ctx = context(request)
    rp_id = webauthn_util.rp_id_from(ctx.settings.public_origin_url, request)
    try:
        credential = ctx.auth.finish_webauthn_registration(
            str(user["id"]), payload.challenge_id, payload.credential, payload.label, rp_id
        )
    except (AuthError, webauthn_util.WebAuthnError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    client, ip = activity_client(request)
    label = str(credential.get("label") or "")
    usage = str(credential.get("usage") or USAGE_SECOND_FACTOR)
    repo.record_activity(
        ctx.db,
        user_id=str(user["id"]),
        kind="webauthn_added",
        client=client,
        ip=ip,
        details={"label": label, "usage": usage},
    )
    if usage == USAGE_PASSWORDLESS and credential.get("switched"):
        repo.record_activity(
            ctx.db,
            user_id=str(user["id"]),
            kind="passwordless_activated",
            client=client,
            ip=ip,
            details={"label": label},
        )
    return {"ok": True, "credential": credential}


@router.patch("/auth/webauthn/{identifier}")
async def webauthn_rename(
    request: Request, identifier: str, payload: WebAuthnRename
) -> dict:
    """Hardware-Schlüssel umbenennen."""
    user = _account_user(request)
    ctx = context(request)
    before = str((repo.get_webauthn_credential(ctx.db, identifier) or {}).get("label") or "")
    try:
        credential = ctx.auth.rename_webauthn_credential(
            str(user["id"]), identifier, payload.label
        )
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    client, ip = activity_client(request)
    repo.record_activity(
        ctx.db,
        user_id=str(user["id"]),
        kind="webauthn_renamed",
        entity_kind="webauthn",
        entity_id=str(identifier),
        client=client,
        ip=ip,
        details={"before": before, "after": str(payload.label or "")},
    )
    return {"ok": True, "credential": credential}


@router.delete("/auth/webauthn/{identifier}", status_code=status.HTTP_204_NO_CONTENT)
async def webauthn_delete(request: Request, identifier: str) -> Response:
    """Hardware-Schlüssel entfernen."""
    user = _account_user(request)
    ctx = context(request)
    row = repo.get_webauthn_credential(ctx.db, identifier) or {}
    label = str(row.get("label") or "")
    usage = str(row.get("usage") or USAGE_SECOND_FACTOR)
    try:
        ctx.auth.delete_webauthn_credential(str(user["id"]), identifier)
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    client, ip = activity_client(request)
    repo.record_activity(
        ctx.db,
        user_id=str(user["id"]),
        kind="webauthn_removed",
        entity_kind="webauthn",
        entity_id=str(identifier),
        client=client,
        ip=ip,
        details={"label": label, "usage": usage},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/system/gpu")
async def system_gpu(
    request: Request, _admin: None = Depends(require_admin_in_multi_user)
) -> dict:
    """Live-Werte der NVIDIA-GPU (Auslastung/Speicher) + Transkriptions-Status.

    Gedacht fürs Dashboard, das häufiger als der Gesamtüberblick abfragt.
    """
    ctx = context(request)
    return {
        "gpu": _gpu_stats(),
        "transcription": _transcription_status(ctx, ctx.settings),
    }


@router.get("/system/hardware")
async def system_hardware(
    request: Request, _admin: None = Depends(require_admin_in_multi_user)
) -> dict:
    """Erkannte Hardware + Modellempfehlungen je Stufe (low/medium/high).

    Die STT-Empfehlung berücksichtigt, ob die GPU (CUDA) tatsächlich nutzbar
    ist – sonst bleibt sie CPU-tauglich.
    """
    return _hardware_report(cuda=_stt_cuda_usable())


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
            "multi_user": settings.multi_user,
            "mock_pipeline": settings.mock_pipeline,
            # Arbeits-Thread der Pipeline (Kerne/Priorität) – hilft bei Diagnose
            # „Web-UI reagiert während der Verarbeitung langsam“.
            "pipeline_worker": ctx.worker.describe(),
            "stt_threads": _stt_threads(ctx.engines.stt, settings.whisper_cpu_threads),
            "stt_engine": settings.stt_engine,
            "stt_quality_mode": settings.stt_quality_mode,
            "whisper_model": settings.whisper_model,
            "whisper_device": settings.whisper_device,
            "whisper_compute_type": settings.whisper_compute_type,
            "whisper_condition_on_previous_text": settings.whisper_condition_on_previous_text,
            "whisper_parallel_tracks": settings.whisper_parallel_tracks,
            "whisper_live_model": settings.whisper_live_model,
            "stt_refine": settings.stt_refine,
            "stt_postprocess": settings.stt_postprocess,
            "stt_postprocess_speakers": settings.stt_postprocess_speakers,
            "stt_postprocess_model": settings.stt_postprocess_model,
            "stt_postprocess_provider": settings.stt_postprocess_provider,
            "stt_postprocess_min_confidence": settings.stt_postprocess_min_confidence,
            "stt_postprocess_merge_min_confidence": settings.stt_postprocess_merge_min_confidence,
            "whisper_vad_min_silence_ms": settings.whisper_vad_min_silence_ms,
            "whisper_vad_speech_pad_ms": settings.whisper_vad_speech_pad_ms,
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
            # Nutzbarkeit unterscheidet „Treiber sieht GPU“ (cuda_available) von
            # „cuBLAS/cuDNN vorhanden“ (cuda_usable) – Letzteres braucht Whisper.
            "cuda_usable": _stt_cuda_usable(),
            "cuda_compute_types": list(_stt_cuda_compute_types()),
            # Grund eines Laufzeit-Fallbacks auf CPU (leer = kein Fallback).
            "whisper_fallback_reason": str(
                getattr(ctx.engines.stt, "fallback_reason", "") or ""
            ),
            "whisper_language": settings.whisper_language or "auto",
            "diarization_engine": settings.diarization_engine,
            "speaker_match_threshold": settings.speaker_match_threshold,
            "ollama_url": settings.ollama_base_url,
            "ollama_model": settings.ollama_model,
            # Embedding-Modell für das RAG-Retrieval (Ollama).
            "rag_embedding_model": settings.rag_embedding_model,
            "rag_enabled": settings.rag_enabled,
            "rag_mode": settings.rag_mode,
            # Zeitlimit je LLM-Anfrage – die häufigste Ursache für „Timeout“.
            "ollama_timeout_seconds": settings.ollama_timeout_seconds,
            "allow_remote_llm": settings.allow_remote_llm,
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


class SettingsPatch(BaseModel):
    """Teilweises Aktualisieren von Einstellungen (Admin-only)."""

    # Speech-to-Text Einstellungen
    whisper_model: str | None = Field(None, description="Whisper Modell (tiny|base|small|medium|large-v3)")
    whisper_live_model: str | None = Field(
        None, description="Whisper-Modell nur für die Live-Vorschau (leer = Hauptmodell)"
    )
    whisper_device: str | None = Field(None, description="Gerät: cpu oder cuda")
    whisper_compute_type: str | None = Field(
        None, description="Rechenart: int8|int8_float16|float16|float32"
    )
    stt_quality_mode: str | None = Field(
        None, description="Qualitätsmodus: auto|fast|balanced|accurate"
    )
    whisper_condition_on_previous_text: bool | None = Field(
        None, description="Vorherigen Text berücksichtigen"
    )
    whisper_vad_min_silence_ms: int | None = Field(
        None, description="Minimale Stille in ms für VAD"
    )
    whisper_vad_speech_pad_ms: int | None = Field(
        None, description="Sprach-Padding in ms für VAD"
    )
    whisper_parallel_tracks: bool | None = Field(
        None, description="Getrennte Spuren parallel transkribieren"
    )
    stt_refine: bool | None = Field(None, description="Zweiten Transkriptions-Durchgang aktivieren")
    stt_postprocess: bool | None = Field(None, description="LLM-Nachbearbeitung aktivieren")
    stt_postprocess_speakers: bool | None = Field(
        None, description="Sprecher-Nachbearbeitung (Namen/Rollen) aktivieren"
    )
    stt_postprocess_model: str | None = Field(
        None, description="LLM-Modell für die Nachbearbeitung (leer = Standard)"
    )
    stt_postprocess_provider: str | None = Field(
        None, description="LLM-Provider für die Nachbearbeitung (leer = Standard)"
    )
    stt_postprocess_min_confidence: int | None = Field(
        None, ge=0, le=100, description="Auto-Übernahme ab % Sicherheit"
    )
    stt_postprocess_merge_min_confidence: int | None = Field(
        None, ge=0, le=100, description="Auto-Zusammenführen von Stimmen ab % Sicherheit"
    )
    stt_postprocess_speaker_prompt: str | None = Field(
        None, description="Eigene Anweisung für die Sprecher-Nachbearbeitung"
    )
    whisper_language: str | None = Field(None, description="Sprachcode (z. B. de, en)")

    # Sprechererkennung
    diarization_engine: str | None = Field(
        None, description="Sprechertrennungs-Engine: sherpa_onnx|none|mock"
    )
    speaker_match_threshold: float | None = Field(
        None, description="Schwelle für Sprecher-Zuordnung (0-1)"
    )
    speaker_word_alignment: str | None = Field(
        None, description="Wort-genaue Ausrichtung: auto|always|never"
    )
    speaker_word_alignment_max_minutes: int | None = Field(
        None, description="Max. Minuten für auto-Wortausrichtung"
    )
    language_multilingual_max_minutes: int | None = Field(
        None, description="Max. Minuten für mehrsprachige Erkennung"
    )

    # LLM Einstellungen
    ollama_model: str | None = Field(None, description="Ollama Modell-Name")
    rag_embedding_model: str | None = Field(
        None, description="Ollama Embedding-Modell für das RAG-Retrieval"
    )
    ollama_timeout_seconds: float | None = Field(
        None, description="Timeout je LLM-Anfrage in Sekunden"
    )
    allow_remote_llm: bool | None = Field(None, description="Entfernten LLM-Zugriff erlauben")

    # Allgemein
    pipeline_cpu_cores_reserved: int | None = Field(
        None, description="CPU-Kernel für Server reservieren"
    )
    pipeline_low_priority: bool | None = Field(
        None, description="Arbeits-Thread mit niedriger Priorität betreiben"
    )
    queue_aging_seconds: float | None = Field(
        None, description="Sekunden, nach denen wartende Warteschlangen-Aufträge eine Prioritätsstufe steigen"
    )
    max_upload_mb: int | None = Field(None, description="Max. Upload-Größe in MB")
    max_chunk_mb: int | None = Field(None, description="Max. Chunk-Größe in MB")


def _apply_settings_patch(settings: Settings, patch: SettingsPatch) -> Settings:
    """Wende nur die angegebenen Felder an, sonst unverändert lassen.

    Wichtige Regeln:
    - device/compute_type Änderungen erfordern Engine-Neuladung beim nächsten Transkript
    - bool Werte können per PATCH auf true/false gesetzt werden
    - Pfade und Pfade-ähnliche Werte bleiben unverändert per PATCH (sollen über .env/config.json laufen)
    """
    import copy

    s = copy.deepcopy(settings)
    changed: list[str] = []

    def _set_if_not_none(target, value: Any, name: str) -> None:
        if value is not None:
            setattr(s, name, value)
            changed.append(name)

    # STT-Einstellungen
    _set_if_not_none(s, patch.whisper_model, "whisper_model")
    _set_if_not_none(s, patch.whisper_live_model, "whisper_live_model")
    _set_if_not_none(s, patch.whisper_device, "whisper_device")
    _set_if_not_none(s, patch.whisper_compute_type, "whisper_compute_type")
    _set_if_not_none(s, patch.stt_quality_mode, "stt_quality_mode")
    _set_if_not_none(
        s, patch.whisper_condition_on_previous_text, "whisper_condition_on_previous_text"
    )
    _set_if_not_none(
        s, patch.whisper_vad_min_silence_ms, "whisper_vad_min_silence_ms"
    )
    _set_if_not_none(
        s, patch.whisper_vad_speech_pad_ms, "whisper_vad_speech_pad_ms"
    )
    _set_if_not_none(s, patch.whisper_parallel_tracks, "whisper_parallel_tracks")
    _set_if_not_none(s, patch.stt_refine, "stt_refine")
    _set_if_not_none(s, patch.stt_postprocess, "stt_postprocess")
    _set_if_not_none(s, patch.stt_postprocess_speakers, "stt_postprocess_speakers")
    _set_if_not_none(s, patch.stt_postprocess_model, "stt_postprocess_model")
    _set_if_not_none(s, patch.stt_postprocess_provider, "stt_postprocess_provider")
    _set_if_not_none(
        s, patch.stt_postprocess_min_confidence, "stt_postprocess_min_confidence"
    )
    _set_if_not_none(
        s,
        patch.stt_postprocess_merge_min_confidence,
        "stt_postprocess_merge_min_confidence",
    )
    _set_if_not_none(
        s, patch.stt_postprocess_speaker_prompt, "stt_postprocess_speaker_prompt"
    )
    _set_if_not_none(s, patch.whisper_language, "whisper_language")

    # Sprechererkennung
    _set_if_not_none(s, patch.diarization_engine, "diarization_engine")
    _set_if_not_none(s, patch.speaker_match_threshold, "speaker_match_threshold")
    _set_if_not_none(s, patch.speaker_word_alignment, "speaker_word_alignment")
    _set_if_not_none(
        s, patch.speaker_word_alignment_max_minutes, "speaker_word_alignment_max_minutes"
    )
    _set_if_not_none(
        s, patch.language_multilingual_max_minutes, "language_multilingual_max_minutes"
    )

    # LLM
    _set_if_not_none(s, patch.ollama_model, "ollama_model")
    _set_if_not_none(s, patch.rag_embedding_model, "rag_embedding_model")
    _set_if_not_none(s, patch.ollama_timeout_seconds, "ollama_timeout_seconds")
    _set_if_not_none(s, patch.allow_remote_llm, "allow_remote_llm")

    # Pipeline / Ressourcen
    _set_if_not_none(
        s, patch.pipeline_cpu_cores_reserved, "pipeline_cpu_cores_reserved"
    )
    _set_if_not_none(s, patch.pipeline_low_priority, "pipeline_low_priority")
    _set_if_not_none(s, patch.queue_aging_seconds, "queue_aging_seconds")
    _set_if_not_none(s, patch.max_upload_mb, "max_upload_mb")
    _set_if_not_none(s, patch.max_chunk_mb, "max_chunk_mb")

    return s, changed


@router.patch("/settings")
async def update_settings(
    request: Request,
    patch: SettingsPatch,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict:
    """Einstellungen admin-seitig per PATCH ändern.

    Geänderte Werte werden sofort im Speicher wirksam (für den laufenden Prozess).
    Einstellungen, die ein Neuladen des Engines erfordern (Modell, Gerät), wirken
    erst beim nächsten Transkriptions-Start.

    Rückgabe listet die tatsächlich änderlichen Schlüssel auf.
    """
    ctx = context(request)
    settings = ctx.settings

    new_settings, changed = _apply_settings_patch(settings, patch)

    # Werte in das bereits verdrahtete Objekt übernehmen (statt ``ctx.settings``
    # auszutauschen): ``PipelineRunner``, ``AnalysisService`` & Co. halten eine
    # eigene Referenz auf dasselbe ``Settings``-Objekt. Ein bloßes Austauschen
    # würde dort nicht ankommen – Einstellungen wie die KI-Sprecher-Nachbearbeitung
    # wirkten dann erst nach einem Neustart. In-Place-Mutation erreicht alle.
    for name in changed:
        setattr(settings, name, getattr(new_settings, name))
    ctx.settings = settings

    # Warteschlange: Aging sofort übernehmen (der Scheduler liest die Sekunden live).
    if "queue_aging_seconds" in changed:
        try:
            ctx.scheduler.aging_seconds = max(0.0, float(settings.queue_aging_seconds))
        except (TypeError, ValueError):
            pass

    # Dauerhaft in config.json ablegen, damit die Werte einen Neustart überleben.
    persisted: str | None = None
    if changed:
        values = {name: getattr(settings, name) for name in changed}
        target = persist_config_values(values)
        persisted = str(target) if target is not None else None

    # Wenn sich device/compute_type geändert haben, merken wir uns das, damit
    # die nächste Transkription das neue Modell/lädt. Das globale Cache in
    # FasterWhisperStT wird beim nächsten Laden neu aufgebaut.
    # Wir müssen den Engine-Cache nicht jetzt schon leeren – das passiert
    # automatisch beim ersten Transkriptions-Aufruf nach der Änderung.

    # Änderung protokollieren (kein Session-Kontext – als Aktivität des Kontos).
    logger.info("Einstellungen geändert: %s", ", ".join(changed) or "keine")
    record_activity(
        request,
        kind="settings_changed",
        entity_kind="settings",
        details={"changed": changed, "persisted": persisted or ""},
    )

    return {
        "ok": True,
        "changed": changed,
        "persisted": persisted,
        "message": "Einstellungen wurden aktualisiert. Einige Änderungen (Modell, Gerät) wirken beim nächsten Transkriptions-Start.",
    }


@router.get("/exports/formats")
async def export_formats() -> dict:
    return {
        "formats": [
            {"key": item.key, "label": item.label, "extension": item.extension}
            for item in FORMATS.values()
        ]
    }


@router.get("/stt/options")
async def stt_options(
    request: Request, _admin: None = Depends(require_admin_in_multi_user)
) -> dict:
    """Auswahllisten + Vorgaben für die STT-Einstellung (Debug/Test, nur Admins).

    Liefert die erlaubten Modelle, Geräte, Rechenarten und Qualitätsmodi sowie
    die aktuell wirksame ``auto``-Vorgabe und die erkannte Hardware.
    """
    return stt_catalog(context(request).settings)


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
    # Aufgaben je Modell (welches Modell übernimmt welche Aufgabe).
    task_config = TaskConfig(settings)
    task_models: dict[str, list[str]] = {}
    for task, entry in task_config.map.items():
        model = str(entry.get("model") or "")
        if model:
            task_models.setdefault(model, []).append(task)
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
        # Welches Modell übernimmt welche Aufgabe (task -> model).
        "task_models": task_models,
        # Hardware + Modellempfehlungen für die aktuelle Maschine.
        "hardware": _hardware_report(),
        # Hardware/GPU live fürs Dashboard (Auslastung, Speicher, CUDA-Status).
        "gpu": _gpu_stats(),
        "transcription": _transcription_status(ctx, settings),
        "model_pull": {
            "status": pull.get("status"),
            "model": pull.get("model"),
            "detail": pull.get("detail"),
        },
        "events": repo.recent_events(db, limit=15),
        "multi_user": settings.multi_user,
    }


# --- Warteschlange (Admin): laufende Aufträge abbrechen/löschen -------------
#: Status, in denen ein Auftrag in der Warteschlange erscheint.
QUEUE_STATUSES = (
    "uploaded",
    "queued",
    "preparing",
    "transcribing",
    "diarizing",
    "analyzing",
    "capturing",
)
#: Ab wann ein Auftrag ohne Fortschrittsänderung als „hängt“ gilt (Sekunden).
QUEUE_STUCK_SECONDS = 900


def _seconds_since(value: object, now: datetime) -> int:
    """Vergangene Sekunden seit einem ISO-Zeitstempel (0 bei fehlendem Wert)."""
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except (ValueError, TypeError):
        return 0
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=timezone.utc)
    return max(0, int((now - stamp).total_seconds()))


def _queue_item(
    request: Request, ctx: AppContext, row: dict, now: datetime
) -> dict:
    """Ein Warteschlangen-Eintrag – ohne fremde Titel/Inhalte zu entschlüsseln."""
    idle = _seconds_since(row.get("updated_at"), now)
    status_value = str(row.get("status") or "")
    # Laufzeit: ab Verarbeitungsstart; Live-Aufnahmen „laufen“ seit ihrer Erstellung,
    # wartende Aufträge zählen ab dem Einreihen.
    started_at = str(row.get("started_at") or "")
    if started_at:
        elapsed = _seconds_since(started_at, now)
        elapsed_kind = "running"
    elif status_value == "capturing":
        elapsed = _seconds_since(row.get("created_at"), now)
        elapsed_kind = "running"
    else:
        elapsed = _seconds_since(row.get("created_at"), now)
        elapsed_kind = "waiting"
    item = {
        "id": row["id"],
        "kind": "session",
        "status": status_value,
        "stage_message": row.get("stage_message") or "",
        "progress": max(0, min(100, int(row.get("progress") or 0))),
        "duration_ms": int(row.get("duration_ms") or 0),
        "source": row.get("source") or "",
        "owner": row.get("owner_name") or "",
        "owner_id": row.get("user_id") or "",
        "priority": int(row.get("priority") or 2),
        "effective_priority": int(row.get("priority") or 2),
        "queue_position": None,
        "waiting": elapsed_kind == "waiting",
        "running": elapsed_kind == "running",
        "created_at": row.get("created_at") or "",
        "updated_at": row.get("updated_at") or "",
        "started_at": started_at,
        "age_seconds": _seconds_since(row.get("created_at"), now),
        "idle_seconds": idle,
        "elapsed_seconds": elapsed,
        "elapsed_kind": elapsed_kind,
        "stuck": idle >= QUEUE_STUCK_SECONDS,
        "title": "",
        "mine": False,
    }
    # Eigene (bzw. im Einzelbetrieb alle) Aufträge dürfen den Titel zeigen.
    if can_access_session(request, {"user_id": row.get("user_id")}):
        item["mine"] = True
        item["title"] = str((repo.get_session(ctx.db, row["id"]) or {}).get("title") or "")
    return item


class QueuePriorityUpdate(BaseModel):
    priority: int = Field(ge=1, le=3, description="1 hoch … 3 niedrig")


class QueueMove(BaseModel):
    delta: int = Field(ge=-10, le=10, description="negativ = nach oben")


def _scheduler_job(ctx: AppContext, kind: str, job_id: str):
    """Passenden Auftrag in der zentralen Warteschlange finden."""
    scheduler = ctx.scheduler
    if kind == "session":
        candidates = (f"transcription:{job_id}", f"speakers:{job_id}")
    elif kind == "analysis":
        candidates = (f"analysis:{job_id}",)
    else:
        candidates = ()
    for candidate in candidates:
        job = scheduler.find(candidate)
        if job is not None:
            return job
    return None


def _analysis_queue_item(
    request: Request, ctx: AppContext, row: dict, now: datetime
) -> dict:
    """Ein Warteschlangen-Eintrag für eine KI-Auswertung (nur Metadaten)."""
    session_id = str(row.get("session_id") or "")
    status_value = str(row.get("status") or "queued")
    started_at = str(row.get("started_at") or "")
    if started_at:
        elapsed = _seconds_since(started_at, now)
        elapsed_kind = "running"
    else:
        elapsed = _seconds_since(row.get("created_at"), now)
        elapsed_kind = "waiting"
    item = {
        "id": row["id"],
        "kind": "analysis",
        "status": status_value,
        "stage_message": "KI-Auswertung",
        "progress": 0,
        "duration_ms": int(row.get("duration_ms") or 0),
        "source": "",
        "owner": row.get("owner_name") or "",
        "owner_id": row.get("owner_id") or "",
        "priority": int(row.get("priority") or 2),
        "effective_priority": int(row.get("priority") or 2),
        "queue_position": None,
        "waiting": elapsed_kind == "waiting",
        "running": elapsed_kind == "running",
        "created_at": row.get("created_at") or "",
        "updated_at": row.get("created_at") or "",
        "started_at": started_at,
        "age_seconds": _seconds_since(row.get("created_at"), now),
        "idle_seconds": _seconds_since(row.get("created_at"), now),
        "elapsed_seconds": elapsed,
        "elapsed_kind": elapsed_kind,
        "stuck": False,
        "title": "",
        "mine": False,
        "session_id": session_id,
        "template_key": row.get("template_key") or "",
    }
    # Titel nur bei eigenen (bzw. im Einzelbetrieb allen) Aufträgen entschlüsseln.
    if can_access_session(request, {"user_id": row.get("owner_id")}):
        item["mine"] = True
        item["title"] = str((repo.get_session(ctx.db, session_id) or {}).get("title") or "")
    return item


def _apply_scheduler_state(item: dict, jobs: dict[str, dict], candidates: tuple[str, ...]) -> None:
    """Laufende/wartende Positionen aus der zentralen Warteschlange übernehmen."""
    for candidate in candidates:
        info = jobs.get(candidate)
        if info is None:
            continue
        item["queue_position"] = info.get("position")
        item["effective_priority"] = int(info.get("effective_priority") or item["priority"])
        item["priority"] = int(info.get("priority") or item["priority"])
        item["waiting"] = bool(info.get("waiting"))
        item["running"] = bool(info.get("running"))
        item["lane"] = info.get("lane") or ""
        item["paused"] = bool(info.get("paused"))
        return


def _queue_sort_key(item: dict) -> tuple:
    return (
        0 if item.get("running") else 1,
        int(item.get("effective_priority") or 2),
        int(item.get("queue_position") if item.get("queue_position") is not None else 999),
        str(item.get("created_at") or ""),
    )


@router.get("/system/queue")
async def system_queue(
    request: Request, _admin: None = Depends(require_admin_in_multi_user)
) -> dict:
    """Warteschlange: serverweit alle laufenden/wartenden Aufträge (nur Admins).

    Zeigt Transkriptionen **und** KI-Auswertungen (inkl. Chat) mit Priorität,
    Position und Drosselungszustand. Bewusst nur Metadaten (Status, Fortschritt,
    Besitzer, Alter): fremde Titel und Inhalte werden nicht entschlüsselt.
    """
    ctx = context(request)
    placeholders = ",".join("?" for _ in QUEUE_STATUSES)
    rows = ctx.db.query(
        f"""
        SELECT s.id, s.status, s.stage_message, s.progress, s.duration_ms, s.source,
               s.created_at, s.updated_at, s.started_at, s.user_id, s.priority,
               u.username AS owner_name
        FROM sessions s
        LEFT JOIN users u ON u.id = s.user_id
        WHERE s.status IN ({placeholders})
        ORDER BY s.created_at ASC, s.id ASC
        """,
        tuple(QUEUE_STATUSES),
    )
    now = utcnow()
    jobs = {entry["id"]: entry for entry in ctx.scheduler.snapshot()}
    items = [_queue_item(request, ctx, row, now) for row in rows]
    for item in items:
        _apply_scheduler_state(
            item,
            jobs,
            (f"transcription:{item['id']}", f"speakers:{item['id']}"),
        )
    for row in repo.list_active_analyses(ctx.db):
        analysis_item = _analysis_queue_item(request, ctx, row, now)
        _apply_scheduler_state(analysis_item, jobs, (f"analysis:{row['id']}",))
        items.append(analysis_item)
    items.sort(key=_queue_sort_key)
    return {
        "queue": items,
        "count": len(items),
        "stuck": sum(1 for item in items if item.get("stuck")),
        "stuck_after_seconds": QUEUE_STUCK_SECONDS,
        "scheduler": ctx.scheduler.describe(),
        "worker": ctx.worker.describe(),
    }


@router.post("/system/queue/pause", status_code=status.HTTP_202_ACCEPTED)
async def system_queue_pause(
    request: Request, _admin: None = Depends(require_admin_in_multi_user)
) -> dict:
    """Warteschlange anhalten: keine neuen Aufträge starten (laufende laufen weiter)."""
    context(request).scheduler.pause()
    return {"paused": True}


@router.post("/system/queue/resume", status_code=status.HTTP_202_ACCEPTED)
async def system_queue_resume(
    request: Request, _admin: None = Depends(require_admin_in_multi_user)
) -> dict:
    """Angehaltene Warteschlange wieder starten."""
    context(request).scheduler.resume()
    return {"paused": False}


@router.post("/system/queue/{kind}/{job_id}/priority")
async def system_queue_priority(
    request: Request,
    kind: str,
    job_id: str,
    payload: QueuePriorityUpdate,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict:
    """Priorität eines wartenden/laufenden Auftrags ändern (1 hoch … 3 niedrig)."""
    ctx = context(request)
    priority = int(payload.priority)
    if kind == "session":
        if repo.get_session(ctx.db, job_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Aufnahme nicht gefunden.")
        repo.update_session(ctx.db, job_id, priority=priority)
    elif kind == "analysis":
        if repo.get_analysis(ctx.db, job_id) is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Auswertung nicht gefunden.")
        repo.set_analysis_priority(ctx.db, job_id, priority)
    else:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Unbekannte Auftragsart.")
    job = _scheduler_job(ctx, kind, job_id)
    if job is not None:
        ctx.scheduler.set_priority(job, priority)
    return {"ok": True, "kind": kind, "id": job_id, "priority": priority}


@router.post("/system/queue/{kind}/{job_id}/move")
async def system_queue_move(
    request: Request,
    kind: str,
    job_id: str,
    payload: QueueMove,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict:
    """Wartenden Auftrag innerhalb seiner Prioritätsstufe nach oben/unten schieben."""
    ctx = context(request)
    if kind not in {"session", "analysis"}:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Unbekannte Auftragsart.")
    if ctx.scheduler.paused:
        raise HTTPException(
            status.HTTP_409_CONFLICT, detail="Die Warteschlange ist angehalten."
        )
    job = _scheduler_job(ctx, kind, job_id)
    if job is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="Auftrag wartet nicht (mehr) in der Warteschlange.",
        )
    moved = ctx.scheduler.move(job, int(payload.delta))
    return {"ok": moved, "kind": kind, "id": job_id}


@router.post(
    "/system/queue/analysis/{analysis_id}/cancel", status_code=status.HTTP_202_ACCEPTED
)
async def system_queue_analysis_cancel(
    request: Request, analysis_id: str, _admin: None = Depends(require_admin_in_multi_user)
) -> dict:
    """Laufende/wartende KI-Auswertung abbrechen (Status -> Fehler)."""
    ctx = context(request)
    analysis = repo.get_analysis(ctx.db, analysis_id)
    if analysis is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Auswertung nicht gefunden.")
    if analysis.get("status") not in {"queued", "running"}:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="Diese Auswertung läuft nicht (mehr) in der Warteschlange.",
        )
    await ctx.analysis.cancel(analysis_id)
    record_activity(
        request,
        kind="analysis_cancelled",
        entity_kind="session",
        entity_id=str(analysis.get("session_id") or ""),
        details={"analysis": analysis_id},
    )
    return {"cancelled": analysis_id}


@router.delete(
    "/system/queue/analysis/{analysis_id}", status_code=status.HTTP_204_NO_CONTENT
)
async def system_queue_analysis_delete(
    request: Request, analysis_id: str, _admin: None = Depends(require_admin_in_multi_user)
) -> Response:
    """Wartende/laufende KI-Auswertung abbrechen und endgültig löschen."""
    ctx = context(request)
    analysis = repo.get_analysis(ctx.db, analysis_id)
    if analysis is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Auswertung nicht gefunden.")
    if analysis.get("status") in {"queued", "running"}:
        await ctx.analysis.cancel(analysis_id)
    repo.delete_analysis(ctx.db, analysis_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/system/queue/{session_id}/cancel", status_code=status.HTTP_202_ACCEPTED)
async def system_queue_cancel(
    request: Request, session_id: str, _admin: None = Depends(require_admin_in_multi_user)
) -> dict:
    """Laufenden Auftrag abbrechen (Aufnahme bleibt erhalten, Status -> Fehler)."""
    ctx = context(request)
    session = repo.get_session(ctx.db, session_id)
    if session is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Aufnahme nicht gefunden.")
    if str(session.get("status")) not in QUEUE_STATUSES:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="Diese Aufnahme wartet nicht in der Warteschlange.",
        )
    await ctx.runner.cancel(session_id)
    record_activity(
        request,
        kind="pipeline_cancelled",
        entity_kind="session",
        entity_id=session_id,
        details={"owner": str(session.get("user_id") or "")},
    )
    return {"cancelled": session_id}


@router.delete("/system/queue/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def system_queue_delete(
    request: Request, session_id: str, _admin: None = Depends(require_admin_in_multi_user)
) -> Response:
    """Wartenden/laufenden Auftrag abbrechen und samt Aufnahme löschen."""
    ctx = context(request)
    session = repo.get_session(ctx.db, session_id)
    if session is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Aufnahme nicht gefunden.")
    if str(session.get("status")) not in QUEUE_STATUSES:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="Nur laufende Aufträge können aus der Warteschlange gelöscht werden.",
        )
    # Erst sauber abbrechen (kein Schreiben mehr), dann die Aufnahme entfernen.
    await ctx.runner.cancel(session_id)
    repo.delete_session(ctx.db, session_id)
    ctx.storage.delete_session(session_id)
    record_activity(
        request,
        kind="pipeline_deleted",
        entity_kind="session",
        entity_id=session_id,
        details={"owner": str(session.get("user_id") or "")},
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Control Panel (Plan 10) ------------------------------------------------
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
