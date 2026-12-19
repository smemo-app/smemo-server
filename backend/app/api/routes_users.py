"""Benutzerverwaltung (nur Admin): anlegen, ändern, Passwort zurücksetzen, löschen."""

from __future__ import annotations

import json
from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field

from .. import repository as repo
from ..auth import (
    ACTIVITY_DEFAULT_LIMIT,
    ACTIVITY_MAX_LIMIT,
    ACTIVITY_WINDOW_DAYS,
    AUTH_MODE_PASSWORDLESS,
    ROLE_ADMIN,
    ROLE_USER,
    AuthError,
)
from ..clientinfo import describe_client, ip_scope
from ..crypto.context import current_actor
from ..utils import utcnow
from .deps import (
    admin_reason,
    context,
    current_user,
    is_admin,
    record_activity,
    require_admin,
)

#: Standard-Text, wenn eine Admin-Aktion ohne Begründung ausgelöst wird.
REASON_REQUIRED = (
    "Für diese Aktion ist eine Begründung erforderlich (mindestens 3 Zeichen)."
)


def _require_reason(request: Request) -> str:
    reason = admin_reason(request).strip()
    if len(reason) < 3:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=REASON_REQUIRED)
    return reason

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


class ResetAnswer(BaseModel):
    """Antwort auf eine Prüf-Frage beim Kontoreset (Aktivitätsprüfung)."""

    id: str = Field(default="", max_length=64)
    question: str = Field(default="", max_length=300)
    answer: str = Field(default="", max_length=500)


class AccountResetRequest(BaseModel):
    """Admin-Kontoreset: neues Startpasswort + Begründung + Prüf-Antworten."""

    new_password: str = Field(min_length=8, max_length=256)
    reason: str = Field(default="", max_length=300)
    answers: list[ResetAnswer] = Field(default_factory=list, max_length=20)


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
    before_user = repo.get_user(ctx.db, user_id) or {}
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
        was_passwordless = (
            str(before_user.get("auth_mode") or "") == AUTH_MODE_PASSWORDLESS
        )
        record_activity(
            request,
            kind="password_set_admin",
            entity_kind="user",
            entity_id=user_id,
            user_id=user_id,
            details={
                "by_admin": True,
                # Vorher/Nachher-Zustand (nie das Passwort selbst).
                "before": "users.state_passwordless" if was_passwordless else "users.state_password_old",
                "after": "users.state_password_new",
            },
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
    before_user = repo.get_user(ctx.db, user_id) or {}
    totp_before = bool(before_user.get("totp_enabled"))
    try:
        user = ctx.auth.reset_totp(user_id)
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    reason = (request.headers.get("X-Smemo-Reason") or "").strip() or "2FA zurückgesetzt"
    _log_admin_change(request, user, method="admin-totp-reset", reason=reason)
    record_activity(
        request,
        kind="totp_reset_admin",
        entity_kind="user",
        entity_id=user_id,
        user_id=user_id,
        details={
            "by_admin": True,
            "before": "users.state_2fa_on" if totp_before else "users.state_2fa_off",
            "after": "users.state_2fa_off",
        },
    )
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
    removed_count = repo.count_webauthn_credentials(ctx.db, user_id)
    try:
        user = ctx.auth.reset_webauthn(user_id)
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    reason = (request.headers.get("X-Smemo-Reason") or "").strip() or "Hardware-Schlüssel zurückgesetzt"
    _log_admin_change(request, user, method="admin-webauthn-reset", reason=reason)
    record_activity(
        request,
        kind="webauthn_reset_admin",
        entity_kind="user",
        entity_id=user_id,
        user_id=user_id,
        details={
            "count": int(removed_count),
            "by_admin": True,
            "before": "users.state_keys_present",
            "after": "users.state_keys_removed",
        },
    )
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
    record_activity(
        request,
        kind="passwordless_disabled",
        entity_kind="user",
        entity_id=user_id,
        user_id=user_id,
        details={
            "keep_as_second_factor": bool(payload.keep_as_second_factor),
            "by_admin": True,
        },
    )
    return {"ok": True, "user": user}


def _activity_entry(row: dict, source: str) -> dict:
    """Aktivitätszeile in die API-Form bringen (Details nur, wenn vorhanden)."""
    details = row.get("details") if isinstance(row.get("details"), dict) else {}
    entry: dict = {
        "at": row.get("created_at") or row.get("at") or "",
        "kind": str(row.get("kind") or ""),
        "client": str(row.get("client") or ""),
        "ip": str(row.get("ip") or ""),
        "source": source,
    }
    for key in ("before", "after"):
        if details.get(key) is not None:
            entry[key] = str(details.get(key))
    name = details.get("name") or details.get("label")
    if name:
        entry["name"] = str(name)
    if details.get("usage"):
        entry["usage"] = str(details["usage"])
    return entry


def _login_entry(row: dict) -> dict:
    return {
        "at": str(row.get("at") or ""),
        "kind": "login",
        "method": str(row.get("method") or ""),
        "success": bool(row.get("success")),
        "client": str(row.get("client") or ""),
        "ip": str(row.get("ip") or ""),
        "source": "login",
    }


@router.get("/{user_id}/activity")
async def user_activity(
    request: Request,
    user_id: str,
    limit: int = Query(default=ACTIVITY_DEFAULT_LIMIT, ge=1, le=ACTIVITY_MAX_LIMIT),
    _admin: None = Depends(require_admin),
) -> dict:
    """Konto-Aktivitäten eines Nutzers (Admin) – nur mit Begründung.

    Führt das Aktivitätsprotokoll mit dem Anmeldeverlauf zusammen (chronologisch)
    und beschränkt sich auf die letzten :data:`ACTIVITY_WINDOW_DAYS` Tage. Der
    Zugriff selbst wird im manipulationssicheren Audit-Log festgehalten.
    """
    ctx = context(request)
    _require_enabled(request)
    reason = _require_reason(request)
    target = repo.get_user(ctx.db, user_id)
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Benutzer nicht gefunden.")
    cutoff = (utcnow() - timedelta(days=ACTIVITY_WINDOW_DAYS)).isoformat(
        timespec="seconds"
    )
    activity_rows = repo.list_user_activity(ctx.db, user_id, cutoff, limit)
    login_rows = [
        row
        for row in repo.list_login_events(ctx.db, user_id=user_id, limit=limit)
        if str(row.get("at") or "") >= cutoff
    ]
    merged = [_activity_entry(row, "activity") for row in activity_rows]
    merged += [_login_entry(row) for row in login_rows]
    merged.sort(key=lambda item: str(item.get("at") or ""), reverse=True)
    merged = merged[:limit]
    merged.reverse()
    ctx.audit.record(
        actor=current_actor(),
        action="activity.read",
        target_owner=user_id,
        target_kind="user",
        target_id=user_id,
        reason=reason,
    )
    return {
        "activity": merged,
        "window_days": ACTIVITY_WINDOW_DAYS,
        "limit": limit,
    }


@router.post("/{user_id}/reset")
async def reset_account(
    request: Request,
    user_id: str,
    payload: AccountResetRequest,
    _admin: None = Depends(require_admin),
) -> dict:
    """Kontoreset (Admin): Schlüssel/2FA entfernen, neues Startpasswort setzen.

    Ersetzt den früheren Selbst-Notfallzugang über Wiederherstellungscodes. Die
    vom Admin geprüften Fragen/Antworten werden zusammen mit der Begründung im
    manipulationssicheren Audit-Log festgehalten.
    """
    ctx = context(request)
    _require_enabled(request)
    reason = (payload.reason or "").strip()
    if len(reason) < 3 and len(admin_reason(request)) >= 3:
        reason = admin_reason(request).strip()
    if len(reason) < 3:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=REASON_REQUIRED)
    try:
        result = ctx.auth.reset_account(user_id, payload.new_password)
    except AuthError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    questions = [item.question for item in payload.answers if item.question]
    answers = [item.answer for item in payload.answers if item.answer]
    ctx.audit.record(
        actor=current_actor(),
        action="account.full_reset",
        target_owner=user_id,
        target_kind="user",
        target_id=user_id,
        reason=reason,
        details=json.dumps(
            {
                "questions": questions,
                "answers": answers,
                "activity_window": {"limit": ACTIVITY_DEFAULT_LIMIT, "days": ACTIVITY_WINDOW_DAYS},
                "revoked_sessions": int(result.get("sessions_revoked") or 0),
            },
            ensure_ascii=False,
        ),
    )
    _log_admin_change(
        request, result.get("user") or {}, method="admin-full-reset", reason=reason
    )
    return {
        "ok": True,
        "user": result.get("user"),
        "webauthn_removed": int(result.get("webauthn_removed") or 0),
        "sessions_revoked": int(result.get("sessions_revoked") or 0),
    }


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
