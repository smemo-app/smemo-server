"""Task-Modell-Konfiguration und Transparenz-Log (Admin-only).

Endpunkte:
- GET    /api/llm/tasks            -> aktuelle Map, Defaults, Standort
- PATCH  /api/llm/tasks            -> Aufgabe auf Modell setzen (on the fly)
- POST   /api/llm/tasks/location   -> aktiven Standort setzen
- GET    /api/llm/task-log         -> Protokoll, welches Modell was gemacht hat
- DELETE /api/llm/task-log         -> Log leeren
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from pydantic import BaseModel, Field

from .deps import AppContext, context, require_admin_in_multi_user
from ..config import persist_config_values
from ..hardware import TIERS, detect as detect_hardware, recommendations_for
from ..llm import TaskConfig, TaskModelError, TASKS
from ..pipeline import TaskDispatcher

router = APIRouter(prefix="/api", tags=["llm-tasks"])


def _task_config(ctx: AppContext) -> TaskConfig:
    return TaskConfig(ctx.settings)


def _dispatcher(ctx: AppContext) -> TaskDispatcher:
    # Denselben Dispatcher wie der Chat nutzen – nur so enthält der Task-Log
    # die tatsächlich ausgeführten Aufrufe.
    return ctx.task_dispatcher


# --- Pydantic-Modelle -----------------------------------------------------
class TaskEntry(BaseModel):
    provider: str = Field(default="local", max_length=40)
    model: str = Field(max_length=120)


class TaskMapPatch(BaseModel):
    """Einzelne Aufgabe auf Modell/Provider setzen."""

    task: str = Field(pattern=r"^(router_eval|tagging|translate|protocol|reg|chat)$")
    provider: str | None = Field(default=None, max_length=40)
    model: str | None = Field(default=None, max_length=120)


class ModelTasksPatch(BaseModel):
    """Einem Modell Aufgaben zuweisen (ein Modell, mehrere Aufgaben)."""

    model: str = Field(min_length=1, max_length=120)
    provider: str = Field(default="local", max_length=40)
    tasks: list[str] = Field(default_factory=list)


class ChatModelsPatch(BaseModel):
    """Modelle, die im Chat auswählbar sind (mehrere möglich)."""

    models: list[str] = Field(default_factory=list, max_length=64)


class ApplyRecommendation(BaseModel):
    """Empfohlene Modelle für die aktuelle (oder gewählte) Hardware übernehmen."""

    tier: str | None = Field(default=None, pattern="^(low|medium|high)$")
    provider: str = Field(default="local", max_length=40)
    set_embedding: bool = True


class LocationSet(BaseModel):
    location: str = Field(min_length=1, max_length=80)


class DefaultSet(BaseModel):
    location: str = Field(min_length=1, max_length=80)
    task: str = Field(pattern=r"^(router_eval|tagging|translate|protocol|reg|chat)$")
    provider: str | None = Field(default=None, max_length=40)
    model: str | None = Field(default=None, max_length=120)


# --- Endpunkte ------------------------------------------------------------
@router.get("/llm/tasks")
async def get_tasks(
    request: Request,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict[str, Any]:
    """Aktuelle Task-Modell-Karte, Standort-Defaults und aktiver Standort."""
    ctx = context(request)
    tc = _task_config(ctx)
    location = request.query_params.get("location") or ctx.settings.task_location or ""
    return {
        "task_model_map": tc.map,
        "task_defaults": tc.all_defaults(),
        "task_location": ctx.settings.task_location,
        "effective_for_location": tc.all_for_location(location=location or None),
        "chat_models": tc.chat_models,
        "tasks": list(TASKS),
    }


@router.patch("/llm/tasks")
async def set_task(
    request: Request,
    patch: TaskMapPatch,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict[str, Any]:
    """Setzt eine Aufgabe auf ein Modell/Provider (on the fly, ohne Neustart)."""
    ctx = context(request)
    tc = _task_config(ctx)
    try:
        # Leeres Modell = Zuordnung entfernen (Standard/Fallback greift).
        if patch.model is not None and not patch.model.strip():
            tc.remove(patch.task, persist=True)
            return {
                "ok": True,
                "task": patch.task,
                "entry": None,
                "message": f"Aufgabe '{patch.task}' nutzt wieder den Standard.",
            }
        entry = tc.set(
            patch.task,
            provider=patch.provider,
            model=patch.model,
            persist=True,
        )
    except TaskModelError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {
        "ok": True,
        "task": patch.task,
        "entry": entry,
        "message": f"Aufgabe '{patch.task}' nutzt nun {entry['provider']}:{entry['model']}.",
    }


@router.patch("/llm/tasks/chat-models")
async def set_chat_models(
    request: Request,
    patch: ChatModelsPatch,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict[str, Any]:
    """Setzt die im Chat auswählbaren Modelle (mehrere möglich)."""
    ctx = context(request)
    tc = _task_config(ctx)
    models = tc.set_chat_models(patch.models, persist=True)
    return {
        "ok": True,
        "chat_models": models,
        "message": "Chat-Modelle aktualisiert.",
    }


@router.patch("/llm/tasks/model")
async def set_model_tasks(
    request: Request,
    patch: ModelTasksPatch,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict[str, Any]:
    """Weist einem Modell die angegebenen Aufgaben zu (mehrere möglich)."""
    ctx = context(request)
    tc = _task_config(ctx)
    try:
        result = tc.set_model_tasks(
            patch.model, patch.tasks, provider=patch.provider, persist=True
        )
    except TaskModelError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"ok": True, **result}


@router.get("/llm/tasks/by-model")
async def tasks_by_model(
    request: Request,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict[str, Any]:
    """Aufgaben je Modell (für die Anzeige in der Modellliste)."""
    ctx = context(request)
    tc = _task_config(ctx)
    result: dict[str, list[str]] = {}
    for task, entry in tc.map.items():
        model = str(entry.get("model") or "")
        if model:
            result.setdefault(model, []).append(task)
    return {"by_model": result, "tasks": list(TASKS)}


@router.post("/llm/tasks/apply-recommendation")
async def apply_recommendation(
    request: Request,
    payload: ApplyRecommendation,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict[str, Any]:
    """Setzt die Aufgaben-Modelle auf die zur Hardware passende Empfehlung.

    Ohne ``tier`` wird die erkannte Stufe der aktuellen Maschine verwendet.
    """
    ctx = context(request)
    tc = _task_config(ctx)
    tier = payload.tier or detect_hardware().tier
    if tier not in TIERS:
        tier = "low"
    rec = recommendations_for(tier)
    changed: dict[str, str] = {}
    for task, model in rec["tasks"].items():
        try:
            tc.set(task, provider=payload.provider, model=model, persist=False)
            changed[task] = model
        except TaskModelError:
            continue
    # Alle Änderungen einmal persistieren.
    persist_config_values({"task_model_map": tc.task_model_map_json})
    if payload.set_embedding and rec.get("embedding"):
        ctx.settings.rag_embedding_model = str(rec["embedding"])
        persist_config_values({"rag_embedding_model": ctx.settings.rag_embedding_model})
    return {
        "ok": True,
        "tier": tier,
        "label": rec.get("label", tier),
        "applied": changed,
        "embedding": rec.get("embedding") if payload.set_embedding else None,
        "message": f"Empfehlung für '{tier}' übernommen.",
    }


@router.post("/llm/tasks/location")
async def set_location(
    request: Request,
    payload: LocationSet,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict[str, Any]:
    """Setzt den aktiven Standort (seine task_defaults gelten als Basis)."""
    ctx = context(request)
    tc = _task_config(ctx)
    tc.set_location(payload.location, persist=True)
    return {
        "ok": True,
        "location": payload.location,
        "defaults": tc.defaults_for_location(payload.location),
    }


@router.patch("/llm/tasks/defaults")
async def set_default(
    request: Request,
    payload: DefaultSet,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict[str, Any]:
    """Setzt einen Standort-Default für eine Aufgabe."""
    ctx = context(request)
    tc = _task_config(ctx)
    try:
        entry = tc.set_default(
            location=payload.location,
            task=payload.task,
            provider=payload.provider,
            model=payload.model,
            persist=True,
        )
    except TaskModelError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {
        "ok": True,
        "location": payload.location,
        "task": payload.task,
        "entry": entry,
    }


@router.get("/llm/task-log")
async def get_task_log(
    request: Request,
    task: str | None = Query(default=None),
    model: str | None = Query(default=None),
    location: str | None = Query(default=None),
    limit: int = Query(default=100, ge=1, le=500),
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict[str, Any]:
    """Protokoll: welches Modell hat welche Aufgabe wann erledigt."""
    ctx = context(request)
    dispatcher = _dispatcher(ctx)
    entries = dispatcher.get_log(task=task, model=model, location=location, limit=limit)
    return {"count": len(entries), "entries": entries}


@router.delete("/llm/task-log")
async def clear_task_log(
    request: Request,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict[str, Any]:
    ctx = context(request)
    dispatcher = _dispatcher(ctx)
    count = dispatcher.clear_log()
    return {"ok": True, "cleared": count}
