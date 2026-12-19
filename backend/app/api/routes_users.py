"""Benutzerverwaltung (nur Admin): anlegen, ändern, Passwort zurücksetzen, löschen."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from .. import repository as repo
from ..auth import ROLE_ADMIN, ROLE_USER, AuthError, public_user
from ..clientinfo import describe_client, ip_scope
from .deps import context, current_user, is_admin, require_admin

router = APIRouter(prefix="/api/users", tags=["users"])


class UserCreate(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=8, max_length=256)
    role: str = Field(default=ROLE_USER, pattern="^(admin|user)$")


class UserUpdate(BaseModel):
    role: str | None = Field(default=None, pattern="^(admin|user)$")
    is_active: bool | None = None
    password: str | None = Field(default=None, min_length=8, max_length=256)


class PasswordlessDisableAdmin(BaseModel):
    """Passwortlose Anmeldung eines Kontos deaktivieren (Admin)."""

    new_password: str = Field(min_length=8, max_length=256)
    keep_as_second_factor: bool = True


def _require_enabled(request: Request) -> None:
    if not context(request).settings.multi_user:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Benutzerverwaltung ist deaktiviert (SMEMO_MULTI_USER=false).",
        )


def _log_admin_change(request: Request, target: dict, *, method: str, reason: str) -> None:
    """Admin-Änderung an Konten im Login-Protokoll des Zielkontos festhalten."""
    ctx = context(request)
    actor = current_user(request) or {}
    host = (request.client.host if request.client and request.client.host else "") or "unbekannt"
    agent = request.headers.get("user-agent", "")
    try:
        repo.add_login_event(
            ctx.db,
            user_id=str(target.get("id") or "") or None,
            username=str(target.get("username") or ""),
            success=True,
            method=method,
            reason=f"{reason} (durch {actor.get('username') or 'Admin'})",
            ip=host,
            scope=ip_scope(host),
            client=describe_client(agent),
            user_agent=agent,
            request_id=request.headers.get("x-request-id", ""),
        )
    except Exception:  # noqa: BLE001 - Protokollierung darf die Aktion nicht blockieren
        pass


@router.get("")
async def list_users(request: Request, _admin: None = Depends(require_admin)) -> dict:
    ctx = context(request)
    _require_enabled(request)
    return {"users": ctx.auth.list_users()}


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_user(
    request: Request,
    payload: UserCreate,
    _admin: None = Depends(require_admin),
) -> dict:
    ctx = context(request)
    _require_enabled(request)
    try:
        return ctx.auth.create_user(
            username=payload.username, password=payload.password, role=payload.role
        )
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.patch("/{user_id}")
async def update_user(
    request: Request,
    user_id: str,
    payload: UserUpdate,
    _admin: None = Depends(require_admin),
) -> dict:
    ctx = context(request)
    _require_enabled(request)
    try:
        updated = ctx.auth.update_user(
            user_id,
            role=payload.role,
            is_active=payload.is_active,
            password=payload.password,
        )
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    if payload.password is not None:
        _log_admin_change(
            request, updated, method="admin-password-reset", reason="Passwort durch Admin gesetzt"
        )
    return updated


@router.delete("/{user_id}/totp")
async def reset_user_totp(
    request: Request,
    user_id: str,
    _admin: None = Depends(require_admin),
) -> dict:
    """Admin-Reset der Zwei-Faktor-Authentifizierung (Gerät verloren)."""
    ctx = context(request)
    _require_enabled(request)
    try:
        user = ctx.auth.reset_totp(user_id)
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    reason = (request.headers.get("X-Smemo-Reason") or "").strip() or "2FA zurückgesetzt"
    _log_admin_change(request, user, method="admin-totp-reset", reason=reason)
    return {"ok": True, "user": user}


@router.delete("/{user_id}/webauthn")
async def reset_user_webauthn(
    request: Request,
    user_id: str,
    _admin: None = Depends(require_admin),
) -> dict:
    """Admin-Reset der Hardware-Schlüssel (Gerät verloren)."""
    ctx = context(request)
    _require_enabled(request)
    try:
        user = ctx.auth.reset_webauthn(user_id)
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    reason = (request.headers.get("X-Smemo-Reason") or "").strip() or "Hardware-Schlüssel zurückgesetzt"
    _log_admin_change(request, user, method="admin-webauthn-reset", reason=reason)
    return {"ok": True, "user": user}


@router.post("/{user_id}/passwordless/disable")
async def disable_user_passwordless(
    request: Request,
    user_id: str,
    payload: PasswordlessDisableAdmin,
    _admin: None = Depends(require_admin),
) -> dict:
    """Passwortlose Anmeldung eines Kontos beenden (Admin) und Passwort setzen.

    Die vorhandenen Passkeys können dabei als 2FA-Schlüssel behalten oder
    gelöscht werden. Danach ist wieder der Passwort-Login aktiv.
    """
    ctx = context(request)
    _require_enabled(request)
    try:
        user = ctx.auth.disable_passwordless(
            user_id,
            new_password=payload.new_password,
            keep_as_second_factor=bool(payload.keep_as_second_factor),
            revoke_sessions=True,
        )
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    reason = (request.headers.get("X-Smemo-Reason") or "").strip() or "Passwortlose Anmeldung deaktiviert"
    _log_admin_change(request, user, method="admin-passwordless-disable", reason=reason)
    return {"ok": True, "user": user}


@router.delete("/{user_id}/recovery")
async def reset_user_recovery(
    request: Request,
    user_id: str,
    _admin: None = Depends(require_admin),
) -> dict:
    """Admin-Reset: Wiederherstellungscodes eines Kontos verwerfen."""
    ctx = context(request)
    _require_enabled(request)
    removed = ctx.auth.delete_recovery_codes(user_id)
    user = public_user(repo.get_user(ctx.db, user_id) or {})
    reason = (request.headers.get("X-Smemo-Reason") or "").strip() or "Wiederherstellungscodes verworfen"
    _log_admin_change(request, user, method="admin-recovery-reset", reason=reason)
    return {"ok": True, "removed": removed, "user": user}


@router.delete("/{user_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_user(
    request: Request,
    user_id: str,
    _admin: None = Depends(require_admin),
) -> Response:
    ctx = context(request)
    _require_enabled(request)
    actor = current_user(request) or {}
    try:
        ctx.auth.delete_user(user_id, acting_user_id=str(actor.get("id") or "") or None)
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/me")
async def me(request: Request) -> dict:
    """Eigene Rolle/Rechte (für die UI)."""
    user = current_user(request)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Nicht angemeldet.")
    return {"user": {k: v for k, v in user.items() if k != "csrf_token"}, "admin": is_admin(user)}


__all__ = ["router"]
