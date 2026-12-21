"""FastAPI-Wiring: ein Ort für App-Zustand und Dependency-Zugriff."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException, Request, status

from .. import repository as repo
from ..auth import ROLE_ADMIN, AuthService
from ..clientinfo import describe_client
from ..config import Settings
from ..crypto import Keyring
from ..crypto.audit import AuditLog
from ..crypto.owners import KeyService
from ..db import Database
from ..engines import Engines
from ..llm import LLMRouter
from ..pipeline import (
    AnalysisService,
    ChatJobManager,
    ChatService,
    JobScheduler,
    LiveTranscriber,
    PipelineRunner,
    PipelineWorker,
    RAGService,
    TaskDispatcher,
)
from ..storage import Storage


@dataclass(slots=True)
class AppContext:
    settings: Settings
    storage: Storage
    db: Database
    engines: Engines
    llm: LLMRouter
    analysis: AnalysisService
    chat: ChatService
    chat_jobs: ChatJobManager
    rag: RAGService
    runner: PipelineRunner
    live: LiveTranscriber
    worker: PipelineWorker
    scheduler: JobScheduler
    task_dispatcher: TaskDispatcher
    keyring: Keyring
    keys: KeyService
    audit: AuditLog
    auth: AuthService


def context(request: Request) -> AppContext:
    return request.app.state.context


def current_user(request: Request) -> dict[str, Any] | None:
    """Angemeldeter Benutzer (von ``require_token`` gesetzt) oder ``None``."""
    return getattr(request.state, "user", None)


def is_admin(user: dict[str, Any] | None) -> bool:
    return bool(user) and str(user.get("role")) == ROLE_ADMIN


def stt_overrides_allowed(request: Request) -> bool:
    """Erweiterte STT-Vorgaben (Debug/Test) nur für Administratoren.

    Modell/Gerät/Rechenart je Aufnahme sind Diagnose-/Testfunktionen und werden
    nur Admins angeboten. Im Altbetrieb ohne Konten (``multi_user=false``) gibt es
    keine Rollen – dort bleibt die Vorgabe wie bisher möglich.
    """
    return not context(request).settings.multi_user or is_admin(current_user(request))


def can_access_session(request: Request, session: dict[str, Any]) -> bool:
    """Mandantentrennung: jeder sieht nur eigene Sessions – auch Admins.

    Admins verwalten Konten (Benutzer anlegen, Passwort/2FA zurücksetzen),
    erhalten aber **keinen** Zugriff auf fremde Aufnahmen, Transkripte, Chats
    oder Dateien. Im Altbetrieb ohne Konten (``user is None``) gilt weiter alles.
    """
    user = current_user(request)
    if user is None:
        return True
    return str(session.get("user_id") or "") == str(user.get("id") or "")


def can_access_chat(request: Request, chat: dict[str, Any]) -> bool:
    """Mandantentrennung für Chats (gilt für alle Rollen, auch Admins)."""
    user = current_user(request)
    if user is None:
        return True
    return str(chat.get("user_id") or "") == str(user.get("id") or "")


def session_owner_id(request: Request) -> str | None:
    """Benutzer-ID für neue Sessions (``None`` = Altbetrieb ohne Konten)."""
    user = current_user(request)
    if user is None:
        return None
    return str(user.get("id")) if user.get("id") else None


async def require_admin(request: Request) -> None:
    """Dependency für Admin-Endpunkte (läuft nach ``require_token``)."""
    if not is_admin(current_user(request)):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail="Nur für Administratoren.",
        )


async def require_admin_in_multi_user(request: Request) -> None:
    """Admin-Pflicht nur im Mehrbenutzer-Betrieb.

    Im Altbetrieb (``multi_user=false``) gibt es keine Rollen – dort bleibt der
    Zugang wie bisher über den API-Token geschützt (z. B. für Tests/CLI).
    """
    settings = context(request).settings
    if settings.multi_user and not is_admin(current_user(request)):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail="Nur für Administratoren.",
        )


REASON_HEADER = "X-Smemo-Reason"


def activity_client(request: Request) -> tuple[str, str]:
    """(Client-Kurzname, IP) aus dem Request – für das Aktivitätsprotokoll."""
    host = ""
    if request.client and request.client.host:
        host = request.client.host
    agent = request.headers.get("user-agent", "")
    return describe_client(agent), (host or "unbekannt")


def record_activity(
    request: Request,
    *,
    kind: str,
    entity_kind: str = "",
    entity_id: str = "",
    details: dict[str, Any] | None = None,
    user_id: str | None = None,
) -> None:
    """Aktivität dem Konto zuordnen (No-op im Betrieb ohne Benutzerkonten)."""
    user = current_user(request)
    uid = user_id or (str(user.get("id") or "") if user else "")
    if not uid:
        return
    client, ip = activity_client(request)
    repo.record_activity(
        context(request).db,
        user_id=uid,
        kind=kind,
        entity_kind=entity_kind,
        entity_id=entity_id,
        client=client,
        ip=ip,
        details=details,
    )


def admin_reason(request: Request) -> str:
    """Begründung eines Admin-Zugriffs (Header, UI-Cookie oder Query)."""
    for value in (
        request.headers.get(REASON_HEADER),
        request.cookies.get("smemo_reason"),
        request.query_params.get("reason"),
    ):
        text = str(value or "").strip()
        if text:
            return text
    return ""


def is_cross_user_access(request: Request, session: dict[str, Any]) -> bool:
    """Es gibt keinen rollenübergreifenden Zugriff mehr.

    Admins sehen ausschließlich eigene Daten (siehe ``can_access_session``).
    Damit entfällt der frühere „Admin-Zugriff auf fremde Daten“-Pfad samt
    Begründungs-/Auditpflicht.
    """
    return False


def require_admin_reason(request: Request, session: dict[str, Any]) -> None:
    """Admin-Zugriff auf fremde (entschlüsselte) Daten nur mit Begründung."""
    if not is_cross_user_access(request, session):
        return
    if len(admin_reason(request)) < 3:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=(
                "Admin-Zugriff auf fremde Daten benötigt eine Begründung im "
                f"Header {REASON_HEADER} (mindestens 3 Zeichen); sie wird "
                "audit-protokolliert."
            ),
        )
