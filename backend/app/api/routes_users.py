"""Benutzerverwaltung (nur Admin): anlegen, ändern, Passwort zurücksetzen, löschen."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from ..auth import ROLE_ADMIN, ROLE_USER, AuthError
from ..crypto import CryptoError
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


def _require_enabled(request: Request) -> None:
    if not context(request).settings.multi_user:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Benutzerverwaltung ist deaktiviert (SMEMO_MULTI_USER=false).",
        )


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
        return ctx.auth.update_user(
            user_id,
            role=payload.role,
            is_active=payload.is_active,
            password=payload.password,
        )
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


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


@router.post("/{user_id}/key-access")
async def user_key_access(
    request: Request,
    user_id: str,
    _admin: None = Depends(require_admin),
) -> dict:
    """Admin-Recovery: User-KEK über den Admin-KEK öffnen (nur Metadaten + Audit)."""
    ctx = context(request)
    _require_enabled(request)
    reason = (request.headers.get("X-Smemo-Reason") or "").strip()
    try:
        return ctx.keys.admin_key_access(user_id, reason=reason)
    except PermissionError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except (CryptoError, ValueError) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/me")
async def me(request: Request) -> dict:
    """Eigene Rolle/Rechte (für die UI)."""
    user = current_user(request)
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, detail="Nicht angemeldet.")
    return {"user": {k: v for k, v in user.items() if k != "csrf_token"}, "admin": is_admin(user)}


__all__ = ["router"]
