"""LLM-Auswertungen, Prompt-Templates und Ollama-Diagnose."""

from __future__ import annotations

import asyncio
import re
from urllib.parse import quote

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field

from .. import repository as repo
from ..exporters import DOCUMENT_FORMATS, build_analysis_export
from ..llm import LLMError, is_local_llm_url
from ..prompts import load_prompts, parse_categories
from ..utils import utcnow_iso
from .deps import can_access_session, context, require_admin_in_multi_user
from .routes_sessions import _require_session

router = APIRouter(prefix="/api", tags=["analysis"])


class AnalysisCreate(BaseModel):
    template_key: str = Field(min_length=1, max_length=64)
    model: str | None = Field(default=None, max_length=120)
    provider: str | None = Field(default=None, max_length=40)
    language: str | None = Field(default=None, max_length=16)


class PromptCreate(BaseModel):
    key: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,39}$")
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=300)
    body: str = Field(min_length=10, max_length=20_000)
    provider: str = Field(default="", max_length=40)
    model: str = Field(default="", max_length=120)
    categories: str = Field(default="", max_length=1000)


@router.post("/sessions/{session_id}/analyses", status_code=status.HTTP_202_ACCEPTED)
async def create_analysis(request: Request, session_id: str, payload: AnalysisCreate) -> dict:
    _require_session(request, session_id)
    ctx = context(request)
    try:
        return await ctx.analysis.create(
            session_id,
            payload.template_key,
            model=payload.model or None,
            provider=payload.provider or None,
            language=payload.language or None,
        )
    except KeyError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except LLMError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get("/sessions/{session_id}/analyses")
async def list_analyses(request: Request, session_id: str) -> dict:
    _require_session(request, session_id)
    return {"analyses": repo.list_analyses(context(request).db, session_id)}


def _require_analysis(request: Request, analysis_id: str) -> dict:
    """Auswertung inkl. Besitzprüfung (Mandantentrennung)."""
    ctx = context(request)
    analysis = repo.get_analysis(ctx.db, analysis_id)
    if analysis is not None:
        session = repo.get_session(ctx.db, str(analysis.get("session_id")))
        if session is not None and can_access_session(request, session):
            return analysis
    raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Auswertung nicht gefunden.")


@router.get("/analyses/{analysis_id}")
async def get_analysis(request: Request, analysis_id: str) -> dict:
    return _require_analysis(request, analysis_id)


@router.post("/analyses/{analysis_id}/cancel", status_code=status.HTTP_202_ACCEPTED)
async def cancel_analysis(request: Request, analysis_id: str) -> dict:
    """Laufende KI-Auswertung abbrechen (Status wird zu ``failed``)."""
    analysis = _require_analysis(request, analysis_id)
    if analysis.get("status") != "running":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="Auswertung läuft nicht (mehr) und kann nicht abgebrochen werden.",
        )
    try:
        updated = await context(request).analysis.cancel(analysis_id)
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return {"ok": True, "analysis": updated}


@router.get("/sessions/{session_id}/analyses/{analysis_id}/export")
async def export_analysis(
    request: Request,
    session_id: str,
    analysis_id: str,
    format: str = Query("pdf"),
) -> Response:
    """Auswertung als Dokument herunterladen (PDF, Word/DOCX, Markdown, TXT)."""
    session = _require_session(request, session_id)
    analysis = repo.get_analysis(context(request).db, analysis_id)
    if analysis is None or str(analysis.get("session_id")) != session_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Auswertung nicht gefunden.")
    if format not in DOCUMENT_FORMATS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Unbekanntes Format. Erlaubt: " + ", ".join(sorted(DOCUMENT_FORMATS)),
        )
    if not str(analysis.get("content") or "").strip():
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Auswertung ist noch nicht fertig (kein Inhalt).",
        )
    payload, doc_format = build_analysis_export(format, session, analysis)
    title = str(analysis.get("title") or analysis.get("template_key") or "Auswertung")
    base = f"{session.get('title') or 'smemo'}_{title}"
    safe = re.sub(r"[^A-Za-z0-9._-]+", "_", base)[:80].strip("_") or "auswertung"
    filename = f"{safe}.{doc_format.extension}"
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"}
    return Response(content=payload, media_type=doc_format.media_type, headers=headers)


@router.delete("/analyses/{analysis_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_analysis(request: Request, analysis_id: str) -> Response:
    """Einzelne Auswertung löschen (laufende vorher abbrechen)."""
    analysis = _require_analysis(request, analysis_id)
    ctx = context(request)
    if analysis.get("status") in {"queued", "running"}:
        try:
            await ctx.analysis.cancel(analysis_id)
        except KeyError:
            pass
    repo.delete_analysis(ctx.db, analysis_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/prompts")
async def list_prompts(request: Request) -> dict:
    templates = load_prompts(context(request).db)
    return {
        "prompts": [
            {
                "key": template.key,
                "title": template.title,
                "description": template.description,
                "source": template.source,
                "provider": template.provider,
                "model": template.model,
                "categories": list(template.categories),
            }
            for template in templates.values()
        ]
    }


@router.post("/prompts", status_code=status.HTTP_201_CREATED)
async def create_prompt(request: Request, payload: PromptCreate) -> dict:
    ctx = context(request)
    if "{{transcript}}" not in payload.body:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Der Prompt muss den Platzhalter {{transcript}} enthalten.",
        )
    provider = payload.provider.strip()
    if provider and provider not in ctx.llm.provider_names():
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"Unbekannter Provider '{provider}'. Verfügbar: {', '.join(ctx.llm.provider_names())}",
        )
    repo.create_custom_prompt(
        ctx.db,
        key=payload.key,
        title=payload.title,
        description=payload.description,
        body=payload.body,
        provider=provider,
        model=payload.model.strip(),
        categories=",".join(parse_categories(payload.categories)),
    )
    return {
        "key": payload.key,
        "title": payload.title,
        "source": "custom",
        "provider": provider,
        "model": payload.model,
        "categories": list(parse_categories(payload.categories)),
    }


@router.delete("/prompts/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_prompt(request: Request, key: str) -> Response:
    ctx = context(request)
    custom = {item["key"] for item in repo.list_custom_prompts(ctx.db)}
    if key not in custom:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Nur benutzerdefinierte Prompts können gelöscht werden.",
        )
    repo.delete_custom_prompt(ctx.db, key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- LLM-Provider und Modelle -----------------------------------------------
@router.get("/llm/providers")
async def llm_providers(request: Request) -> dict:
    """Verfügbare Provider inkl. Modellen und Stärke-Einordnung."""
    ctx = context(request)
    health = await ctx.llm.health_all()
    providers = []
    for name in ctx.llm.provider_names():
        info = ctx.llm.info(name)
        status = health.get(name)
        models = await ctx.llm.models(name)
        providers.append(
            {
                **info.as_dict(),
                "available": bool(status.available) if status else False,
                "detail": status.detail if status else "",
                "models": models,
            }
        )
    return {"default_provider": ctx.llm.default_provider, "providers": providers}


@router.get("/llm/models")
async def llm_models(request: Request, provider: str | None = None) -> dict:
    ctx = context(request)
    try:
        models = await ctx.llm.models(provider)
        info = ctx.llm.info(provider)
    except LLMError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"provider": info.name, "type": info.type, "models": models}


@router.get("/ollama/models")
async def ollama_models(request: Request) -> dict:
    """Kompatibilitäts-Endpunkt: Status des Standard-Providers."""
    ctx = context(request)
    health = await ctx.llm.health(None)
    info = ctx.llm.info(None)
    return {
        "backend": health.name,
        "provider": info.name,
        "available": health.available,
        "detail": health.detail,
        "models": health.models,
        "active_model": health.active_model or info.default_model,
    }


# --- Ollama-Modell herunterladen (Admin-UI) ---------------------------------
#: Modellnamen: ``name``, ``name:tag`` oder ``registry/name:tag``.
_MODEL_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,127}$")


def validate_model_name(value: str) -> str:
    """Modellnamen prüfen (keine Leerzeichen/Sonderzeichen, max. 128 Zeichen)."""
    name = (value or "").strip()
    if not _MODEL_NAME_RE.match(name):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Ungültiger Modellname – z. B. llama3.2:1b (max. 128 Zeichen).",
        )
    return name


class ModelPullRequest(BaseModel):
    """Modell-Download starten: Name wie ``llama3.2:1b``."""

    model: str = Field(min_length=1, max_length=128)
    provider: str | None = Field(default=None, max_length=40)


def _pull_state(request: Request) -> dict:
    """Zustand des Downloads (im App-State, damit Polling ihn sieht)."""
    state = getattr(request.app.state, "model_pull", None)
    if not isinstance(state, dict):
        state = {
            "model": "",
            "provider": "",
            "status": "idle",
            "step": "",
            "detail": "",
            "completed": 0,
            "total": 0,
            "started_at": "",
            "finished_at": "",
        }
        request.app.state.model_pull = state
    return state


async def _pull_job(llm, state: dict, model: str, provider: str) -> None:
    """Hintergrund-Job: Ollama-Pull inkl. Fortschritt; Fehler landen im Zustand."""

    def progress(data: dict) -> None:
        state["step"] = str(data.get("status") or state.get("step") or "")
        state["completed"] = int(data.get("completed") or 0)
        state["total"] = int(data.get("total") or 0)

    try:
        await llm.pull_model(model, provider=provider, progress=progress)
    except Exception as exc:  # noqa: BLE001 - Job-Zustand statt Serverfehler
        state.update(status="error", detail=str(exc), finished_at=utcnow_iso())
    else:
        state.update(
            status="done",
            step="success",
            detail=f"Modell '{model}' ist verfügbar.",
            completed=int(state.get("total") or state.get("completed") or 0),
            finished_at=utcnow_iso(),
        )


@router.post("/llm/models/pull", status_code=status.HTTP_202_ACCEPTED)
async def llm_pull_model(
    request: Request,
    payload: ModelPullRequest,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict:
    """Ollama-Modell im Hintergrund laden (nur Admins), z. B. ``llama3.2:1b``."""
    ctx = context(request)
    model = validate_model_name(payload.model)
    provider = ctx.llm.resolve_name(payload.provider)
    if ctx.llm.provider_type(provider) != "ollama":
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Modell-Download ist nur für den lokalen Ollama-Provider möglich.",
        )
    state = _pull_state(request)
    if state.get("status") == "running":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=f"Es läuft bereits ein Download: {state.get('model')}.",
        )
    state.update(
        model=model,
        provider=provider,
        status="running",
        step="Start",
        detail="",
        completed=0,
        total=0,
        started_at=utcnow_iso(),
        finished_at="",
    )
    task = asyncio.create_task(_pull_job(ctx.llm, state, model, provider))
    request.app.state.model_pull_task = task
    return {"ok": True, "job": dict(state)}


@router.get("/llm/models/pull")
async def llm_pull_status(
    request: Request,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict:
    """Status des letzten/aktuellen Modell-Downloads (nur Admins)."""
    return {"job": dict(_pull_state(request))}


class ModelDeleteRequest(BaseModel):
    """Modell löschen: Name wie ``llama3.2:1b``."""

    model: str = Field(min_length=1, max_length=128)
    provider: str | None = Field(default=None, max_length=40)


@router.post("/llm/models/delete")
async def llm_delete_model(
    request: Request,
    payload: ModelDeleteRequest,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict:
    """Lokales Ollama-Modell löschen (nur Admins)."""
    ctx = context(request)
    model = validate_model_name(payload.model)
    provider = ctx.llm.resolve_name(payload.provider)
    if ctx.llm.provider_type(provider) != "ollama":
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Modell-Löschen ist nur für den lokalen Ollama-Provider möglich.",
        )
    try:
        await ctx.llm.delete_model(model, provider=provider)
    except LLMError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {"ok": True, "model": model}
