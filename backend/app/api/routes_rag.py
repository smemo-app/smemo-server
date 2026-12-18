"""RAG (Plan 03): Transkripte einbetten und als Chat-Kontext nutzen."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from .. import repository as repo
from ..llm import LLMError
from .deps import can_access_session, context, current_user
from .routes_sessions import _require_session

router = APIRouter(prefix="/api", tags=["rag"])


class IndexRequest(BaseModel):
    session_ids: list[str] = Field(default_factory=list, max_length=50)


def _rag(request: Request):
    return context(request).rag


@router.get("/rag/status")
async def rag_status(request: Request) -> dict:
    rag = _rag(request)
    return {
        "retrieval": rag.enabled,
        "mode": context(request).settings.rag_mode,
        "model": rag.model,
    }


@router.get("/rag/sources")
async def rag_sources(request: Request) -> dict:
    """Eigene Aufnahmen für die Kontextauswahl im Chat (id, Titel, indexiert?)."""
    ctx = context(request)
    user = current_user(request)
    user_id = None if user is None else str(user.get("id") or "")
    sessions = repo.list_sessions(ctx.db, user_id=user_id, limit=500)
    indexed = repo.indexed_session_ids(ctx.db, _rag(request).model)
    return {
        "retrieval": _rag(request).enabled,
        "mode": ctx.settings.rag_mode,
        "sources": [
            {
                "id": session["id"],
                "title": session.get("title") or "",
                "created_at": session.get("created_at") or "",
                "folder_id": session.get("folder_id") or None,
                "indexed": str(session["id"]) in indexed,
            }
            for session in sessions
        ],
    }


@router.post("/sessions/{session_id}/embed")
async def embed_session(request: Request, session_id: str) -> dict:
    _require_session(request, session_id)
    rag = _rag(request)
    if not rag.enabled:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, detail="RAG ist deaktiviert (rag_enabled=false)."
        )
    try:
        return await rag.index_session(session_id)
    except LLMError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/rag/index")
async def index_many(request: Request, payload: IndexRequest) -> dict:
    ctx = context(request)
    rag = _rag(request)
    if not rag.enabled:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, detail="RAG ist deaktiviert (rag_enabled=false)."
        )
    results: list[dict] = []
    for session_id in payload.session_ids:
        session = repo.get_session(ctx.db, session_id)
        if session is None or not can_access_session(request, session):
            continue
        try:
            result = await rag.index_session(session_id)
        except LLMError as exc:
            results.append({"session_id": session_id, "error": str(exc)})
            continue
        results.append({"session_id": session_id, **result})
    return {"results": results}
