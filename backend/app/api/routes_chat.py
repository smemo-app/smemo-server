"""Chats: freie Unterhaltungen mit dem Modell (verschlüsselt gespeichert).

Getrennt von den Auswertungen einer Aufnahme. Enthält zusätzlich die
Modell-/Fähigkeitsliste für die Chat-Auswahl und die (umschaltbaren) Chat-Skills.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import quote

from fastapi import APIRouter, File, HTTPException, Request, Response, UploadFile, status
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from .. import repository as repo
from ..chat_skills import load_builtin_chat_skills
from ..llm import CAPABILITY_LABELS, LLMError, TaskConfig, model_capabilities
from ..pipeline.chat import (
    DEFAULT_TITLE,
    attachment_extension,
    dump_skills,
    kind_for_mime,
    parse_skills,
)
from ..pipeline.chat_jobs import ChatBusyError, ChatStream
from .deps import (
    can_access_chat,
    context,
    current_user,
    is_admin,
    session_owner_id,
)

router = APIRouter(prefix="/api", tags=["chat"])


# --- Pydantic-Modelle -------------------------------------------------------
class ChatCreate(BaseModel):
    title: str = Field(default="", max_length=200)
    provider: str | None = Field(default=None, max_length=40)
    model: str | None = Field(default=None, max_length=120)
    skills: list[str] = Field(default_factory=list)
    context_session_ids: list[str] = Field(default_factory=list)


class ChatUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=200)
    provider: str | None = Field(default=None, max_length=40)
    model: str | None = Field(default=None, max_length=120)
    skills: list[str] | None = None
    context_session_ids: list[str] | None = None
    favorite: bool | None = None
    notes: str | None = Field(default=None, max_length=20_000)


class MessageCreate(BaseModel):
    content: str = Field(default="", max_length=20_000)
    provider: str | None = Field(default=None, max_length=40)
    model: str | None = Field(default=None, max_length=120)
    attachments: list[str] = Field(default_factory=list)


class SkillCreate(BaseModel):
    key: str = Field(pattern=r"^[a-z0-9][a-z0-9_-]{1,39}$")
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=300)
    instruction: str = Field(min_length=3, max_length=20_000)
    is_global: bool = False


class SkillUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    description: str = Field(default="", max_length=300)
    instruction: str = Field(min_length=3, max_length=20_000)
    is_global: bool = False


# --- Zugriffs-Helfer --------------------------------------------------------
def _require_chat(request: Request, chat_id: str) -> dict[str, Any]:
    chat = repo.get_chat(context(request).db, chat_id)
    if chat is not None and can_access_chat(request, chat):
        return chat
    raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Chat nicht gefunden.")


def _validate_provider(request: Request, provider: str | None) -> str:
    value = (provider or "").strip()
    if not value:
        return ""
    if value not in context(request).llm.provider_names():
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"Unbekannter Provider '{value}'. Verfügbar: "
            + ", ".join(context(request).llm.provider_names()),
        )
    return value


def _chat_dict(row: dict[str, Any]) -> dict[str, Any]:
    context = parse_skills(row.get("context_session_ids"))
    return {
        "id": str(row.get("id")),
        "title": str(row.get("title") or DEFAULT_TITLE),
        "provider": str(row.get("provider") or ""),
        "model": str(row.get("model") or ""),
        "skills": parse_skills(row.get("skills")),
        "context_session_ids": context,
        "favorite": bool(row.get("favorite")),
        "notes": str(row.get("notes") or ""),
        "message_count": int(row.get("message_count") or 0),
        "preview": str(row.get("preview") or ""),
        "tags": row.get("tags") or [],
        "created_at": str(row.get("created_at") or ""),
        "updated_at": str(row.get("updated_at") or ""),
    }


def _parse_records(value: object) -> list[dict[str, Any]]:
    if isinstance(value, list):
        return value
    text = str(value or "").strip()
    if not text.startswith("["):
        return []
    try:
        data = json.loads(text)
    except ValueError:
        return []
    return [item for item in data if isinstance(item, dict)] if isinstance(data, list) else []


def _parse_sources(value: object) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Spalte ``sources`` in (RAG-Quellen, verwendete Modelle) zerlegen.

    Neuere Antworten speichern ein Objekt ``{"sources": [...], "models_used": [...]}``;
    ältere nur eine Liste von Quellen. Beides wird unterstützt.
    """
    if isinstance(value, dict):
        return (
            [item for item in (value.get("sources") or []) if isinstance(item, dict)],
            [item for item in (value.get("models_used") or []) if isinstance(item, dict)],
        )
    text = str(value or "").strip()
    if text.startswith("{"):
        try:
            data = json.loads(text)
        except ValueError:
            data = None
        if isinstance(data, dict):
            return (
                [item for item in (data.get("sources") or []) if isinstance(item, dict)],
                [item for item in (data.get("models_used") or []) if isinstance(item, dict)],
            )
    return _parse_records(value), []


def _source_ids(request: Request, chat_id: str) -> set[str]:
    # Der Chat wurde bereits autorisiert. Quellen können seit der Antwort
    # gelöscht oder einem anderen Benutzer zugeordnet worden sein.
    rows = context(request).db.query(
        """SELECT s.id FROM sessions s JOIN chats c
           ON COALESCE(s.user_id, '') = COALESCE(c.user_id, '')
           WHERE c.id = ?""",
        (chat_id,),
    )
    return {str(row["id"]) for row in rows}


def _message_dict(
    chat_id: str, row: dict[str, Any], source_ids: set[str] | None = None
) -> dict[str, Any]:
    attachments = _parse_records(row.get("attachments"))
    for item in attachments:
        item["url"] = f"/api/chats/{chat_id}/attachments/{item.get('id')}"
    parsed_sources, models_used = _parse_sources(row.get("sources"))
    return {
        "id": str(row.get("id")),
        "role": str(row.get("role") or "user"),
        "content": str(row.get("content") or ""),
        "reasoning": str(row.get("reasoning") or ""),
        "provider": str(row.get("provider") or ""),
        "model": str(row.get("model") or ""),
        "status": str(row.get("status") or "complete"),
        "error": str(row.get("error") or ""),
        "attachments": attachments,
        "sources": [
            item for item in parsed_sources
            if source_ids and str(item.get("session_id")) in source_ids
        ],
        "models_used": models_used,
        "created_at": str(row.get("created_at") or ""),
    }


def _streaming_message(chat_id: str, job: ChatStream) -> dict[str, Any]:
    """Noch nicht gespeicherte Assistenten-Nachricht eines laufenden Auftrags."""
    return {
        "id": job.message_id,
        "role": "assistant",
        "content": job.content,
        "reasoning": job.reasoning,
        "provider": job.provider,
        "model": job.model,
        "status": "streaming",
        "error": "",
        "attachments": [],
        "sources": [],
        "models_used": [],
        "created_at": "",
    }


def _chat_messages(request: Request, chat_id: str) -> list[dict[str, Any]]:
    """Nachrichten eines Chats inkl. laufender Hintergrund-Antwort.

    Hängende ``streaming``-Nachrichten ohne laufenden Auftrag (z. B. nach einem
    Serverneustart) werden als unterbrochen markiert; ein aktiver Auftrag wird als
    noch nicht gespeicherte Assistenten-Nachricht angehängt.
    """
    ctx = context(request)
    source_ids = _source_ids(request, chat_id)
    job = ctx.chat_jobs.active(chat_id)
    messages: list[dict[str, Any]] = []
    for row in repo.list_chat_messages(ctx.db, chat_id):
        if str(row.get("status") or "") == "streaming" and (
            job is None or str(row.get("id")) != job.message_id
        ):
            repo.finish_chat_message(
                ctx.db,
                str(row.get("id")),
                status="failed",
                error="Durch Serverneustart unterbrochen – bitte erneut senden.",
            )
            row = repo.get_chat_message(ctx.db, str(row.get("id"))) or row
        messages.append(_message_dict(chat_id, row, source_ids))
    if job is not None and not any(item["id"] == job.message_id for item in messages):
        messages.append(_streaming_message(chat_id, job))
    return messages


def _attachment_dict(row: dict[str, Any]) -> dict[str, Any]:
    chat_id = str(row.get("chat_id"))
    attachment_id = str(row.get("id"))
    return {
        "id": attachment_id,
        "chat_id": chat_id,
        "kind": str(row.get("kind") or "file"),
        "mime_type": str(row.get("mime_type") or ""),
        "filename": str(row.get("filename") or ""),
        "size_bytes": int(row.get("size_bytes") or 0),
        "created_at": str(row.get("created_at") or ""),
        "url": f"/api/chats/{chat_id}/attachments/{attachment_id}",
    }


def _sse(payload: dict[str, Any]) -> str:
    """Ein Ereignis als Server-Sent-Event formatieren."""
    return "data: " + json.dumps(payload, ensure_ascii=False) + "\n\n"


def _serialize_event(request: Request, chat_id: str, event: dict[str, Any]) -> dict[str, Any]:
    """Service-Ereignis in die Client-Repräsentation übersetzen."""
    kind = str(event.get("type") or "")
    if kind == "thinking":
        return {"type": "thinking", "delta": str(event.get("delta") or "")}
    if kind == "content":
        return {"type": "content", "delta": str(event.get("delta") or "")}
    if kind == "done":
        message = _message_dict(chat_id, event.get("message") or {}, _source_ids(request, chat_id))
        return {
            "type": "done",
            "chat": _chat_dict(event.get("chat") or {}),
            "message": message,
            "sources": message["sources"],
        }
    if kind == "error":
        message = event.get("message")
        return {
            "type": "error",
            "error": str(event.get("error") or ""),
            "message": _message_dict(chat_id, message) if message else None,
        }
    return {"type": "user", "message": _message_dict(chat_id, event.get("message") or {})}


# --- Modelle und Skills -----------------------------------------------------
def _resolve_provider(llm: Any, provider: str) -> str:
    """Provider-Name auflösen (wie im Task-Dispatcher)."""
    name = (provider or "").strip()
    names = llm.provider_names()
    if name and name in names:
        return name
    if "local" in names:
        return "local"
    return llm.default_provider


def _chat_allowed_models(ctx: Any) -> list[tuple[str, str]]:
    """(Provider, Modell)-Paare, die im Chat wählbar sind (Reihenfolge = Anzeige).

    Zuerst die explizit für den Chat aktivierten Modelle (Checkbox „Im Chat").
    Ist keines aktiviert, wird das effektive Modell der Aufgabe ``chat``
    angeboten.
    """
    task_config = TaskConfig(ctx.settings)
    configured = task_config.chat_models
    if configured:
        provider = _resolve_provider(ctx.llm, "")
        return [(provider, model) for model in configured]
    entry = task_config.get("chat")
    provider = _resolve_provider(ctx.llm, str(entry.get("provider") or ""))
    model = str(entry.get("model") or "")
    if not model:
        return []
    return [(provider, model)]


def _synthetic_model(provider_type: str, model_id: str, provider: str) -> dict:
    """Platzhalter für ein konfiguriertes Modell, das (noch) nicht gelistet ist."""
    return {
        "id": model_id,
        "provider": provider,
        "strength": "unbekannt",
        "note": "",
        "installed": False,
        "capabilities": model_capabilities(provider_type, model_id),
    }


@router.get("/chat/models")
async def chat_models(request: Request) -> dict:
    """Provider inkl. Modelle für die Chat-Auswahl.

    Im Chat sind nur Modelle wählbar, die für den Chat aktiviert wurden
    (Checkbox „Im Chat"). Ist keines aktiviert, wird das effektive Modell der
    Aufgabe ``chat`` angeboten.
    """
    ctx = context(request)
    health = await ctx.llm.health_all()
    allowed = _chat_allowed_models(ctx)
    allowed_set = set(allowed)
    providers = []
    for name in ctx.llm.provider_names():
        info = ctx.llm.info(name)
        status = health.get(name)
        models = await ctx.llm.models(name)
        for model in models:
            model["provider"] = name
        selected = [
            model
            for model in models
            if (name, str(model.get("id") or "")) in allowed_set
        ]
        # Konfiguriertes Modell ergänzen, falls es (noch) nicht in der Liste steht.
        for provider_name, model_id in allowed:
            if provider_name != name:
                continue
            if any(str(model.get("id") or "") == model_id for model in selected):
                continue
            selected.append(_synthetic_model(info.type, model_id, name))
        if not selected:
            continue
        providers.append(
            {
                **info.as_dict(),
                "available": bool(status.available) if status else False,
                "detail": status.detail if status else "",
                "models": selected,
            }
        )
    return {
        "default_provider": ctx.llm.default_provider,
        "providers": providers,
        "capability_labels": CAPABILITY_LABELS,
    }


def _owner_id(request: Request) -> str | None:
    user = current_user(request)
    if user is None:
        return None
    return str(user.get("id") or "")


def _is_admin(request: Request) -> bool:
    return is_admin(current_user(request))


@router.get("/chat/skills")
async def list_skills(request: Request) -> dict:
    """Skills für den aktuellen Benutzer: eingebaut + eigene + globale."""
    ctx = context(request)
    owner = _owner_id(request)
    items: list[dict[str, object]] = []
    for skill in load_builtin_chat_skills().values():
        items.append(
            {
                "key": skill.key,
                "title": skill.title,
                "description": skill.description,
                "source": "builtin",
                "global": True,
                "own": False,
                "editable": False,
            }
        )
    for row in repo.list_custom_chat_skills(ctx.db, owner_id=owner):
        owner_id = str(row.get("owner_id") or "")
        is_global = bool(row.get("is_global"))
        own = owner_id == str(owner or "")
        items.append(
            {
                "key": str(row["key"]),
                "title": str(row["title"]),
                "description": str(row.get("description") or ""),
                "instruction": str(row.get("instruction") or ""),
                "source": "custom",
                "global": is_global,
                "own": own,
                "editable": own or _is_admin(request),
            }
        )
    items.sort(key=lambda item: str(item["title"]).lower())
    return {"skills": items}


@router.post("/chat/skills", status_code=status.HTTP_201_CREATED)
async def create_skill(request: Request, payload: SkillCreate) -> dict:
    ctx = context(request)
    owner = _owner_id(request)
    is_global = bool(getattr(payload, "is_global", False))
    if is_global and not _is_admin(request):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN,
            detail="Nur Admins können globale Skills anlegen.",
        )
    if payload.key in load_builtin_chat_skills():
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Dieser Key ist für einen eingebauten Skill reserviert.",
        )
    repo.create_custom_chat_skill(
        ctx.db,
        key=payload.key,
        title=payload.title,
        description=payload.description,
        instruction=payload.instruction,
        owner_id=None if is_global else owner,
        is_global=is_global,
    )
    return {
        "key": payload.key,
        "title": payload.title,
        "source": "custom",
        "global": is_global,
    }


@router.patch("/chat/skills/{key}")
async def update_skill(request: Request, key: str, payload: SkillUpdate) -> dict:
    """Eigenen (oder als Admin globalen) Skill ändern."""
    ctx = context(request)
    row = repo.get_custom_chat_skill(ctx.db, key)
    if row is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Nur benutzerdefinierte Skills können geändert werden.",
        )
    owner = str(row.get("owner_id") or "")
    was_global = bool(row.get("is_global"))
    is_global = bool(payload.is_global)
    if was_global and not _is_admin(request):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="Nur Admins können globale Skills ändern."
        )
    if not was_global and owner != str(_owner_id(request) or "") and not _is_admin(request):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="Nur eigene Skills können geändert werden."
        )
    if is_global and not _is_admin(request):
        raise HTTPException(
            status.HTTP_403_FORBIDDEN, detail="Nur Admins können Skills global machen."
        )
    updated = repo.update_custom_chat_skill(
        ctx.db,
        key=key,
        title=payload.title,
        description=payload.description,
        instruction=payload.instruction,
        is_global=is_global,
    )
    return {
        "skill": {
            "key": key,
            "title": str((updated or {}).get("title") or payload.title),
            "description": str((updated or {}).get("description") or payload.description),
            "instruction": str((updated or {}).get("instruction") or payload.instruction),
            "source": "custom",
            "global": is_global,
            "own": owner == str(_owner_id(request) or ""),
            "editable": True,
        }
    }


@router.delete("/chat/skills/{key}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_skill(request: Request, key: str) -> Response:
    ctx = context(request)
    row = repo.get_custom_chat_skill(ctx.db, key)
    if row is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Nur benutzerdefinierte Skills können gelöscht werden.",
        )
    is_global = bool(row.get("is_global"))
    owner = str(row.get("owner_id") or "")
    if is_global and not _is_admin(request):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Nur Admins können globale Skills löschen.")
    if not is_global and owner != str(_owner_id(request) or ""):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail="Nur eigene Skills können gelöscht werden.")
    repo.delete_custom_chat_skill(ctx.db, key)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Chats ------------------------------------------------------------------
@router.get("/chats")
async def list_chats(
    request: Request,
    search: str = "",
    tag: str = "",
    favorite: bool = False,
) -> dict:
    ctx = context(request)
    user = current_user(request)
    # Jeder sieht nur eigene Chats – auch Admins.
    user_id = None if user is None else str(user.get("id") or "")
    rows = repo.list_chats(ctx.db, user_id=user_id, tag_id=tag, favorite=favorite)
    tags_map = repo.tags_for_entities(
        ctx.db,
        owner_id=user_id,
        entity_kind="chat",
        entity_ids=[str(row["id"]) for row in rows],
    )
    for row in rows:
        row["tags"] = tags_map.get(str(row["id"]), [])
    chats = [_chat_dict(row) for row in rows]
    needle = search.strip().lower()
    if needle:
        chats = [
            item
            for item in chats
            if needle in item["title"].lower() or needle in item["preview"].lower()
        ]
    return {"chats": chats}


@router.post("/chats", status_code=status.HTTP_201_CREATED)
async def create_chat(request: Request, payload: ChatCreate) -> dict:
    ctx = context(request)
    provider = _validate_provider(request, payload.provider)
    owner_id = session_owner_id(request)
    chat = repo.create_chat(
        ctx.db,
        title=(payload.title or "").strip(),
        provider=provider,
        model=(payload.model or "").strip(),
        skills=dump_skills(payload.skills),
        context_session_ids=dump_skills(payload.context_session_ids),
        user_id=owner_id,
    )
    chat["tags"] = []
    return {"chat": _chat_dict(chat)}


@router.get("/chats/{chat_id}")
async def get_chat(request: Request, chat_id: str) -> dict:
    ctx = context(request)
    chat = _require_chat(request, chat_id)
    chat["tags"] = repo.list_entity_tags(
        ctx.db, owner_id=chat.get("user_id"), entity_kind="chat", entity_id=chat_id
    )
    return {
        "chat": _chat_dict(chat),
        "messages": _chat_messages(request, chat_id),
    }


@router.patch("/chats/{chat_id}")
async def update_chat(request: Request, chat_id: str, payload: ChatUpdate) -> dict:
    _require_chat(request, chat_id)
    fields: dict[str, Any] = {}
    if payload.title is not None:
        fields["title"] = payload.title.strip()
    if payload.provider is not None:
        fields["provider"] = _validate_provider(request, payload.provider)
    if payload.model is not None:
        fields["model"] = payload.model.strip()
    if payload.skills is not None:
        fields["skills"] = dump_skills(payload.skills)
    if payload.context_session_ids is not None:
        fields["context_session_ids"] = dump_skills(payload.context_session_ids)
    if payload.favorite is not None:
        fields["favorite"] = int(payload.favorite)
    if payload.notes is not None:
        fields["notes"] = payload.notes
    repo.update_chat(context(request).db, chat_id, **fields)
    return {"chat": _chat_dict(_require_chat(request, chat_id))}


@router.delete("/chats/{chat_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_chat(request: Request, chat_id: str) -> Response:
    _require_chat(request, chat_id)
    ctx = context(request)
    repo.delete_chat(ctx.db, chat_id)
    ctx.storage.delete_chat(chat_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Nachrichten und Anhänge ------------------------------------------------
@router.post("/chats/{chat_id}/messages")
async def send_message(request: Request, chat_id: str, payload: MessageCreate) -> dict:
    _require_chat(request, chat_id)
    ctx = context(request)
    try:
        result = await ctx.chat.send(
            chat_id,
            content=payload.content,
            provider=payload.provider or None,
            model=payload.model or None,
            attachment_ids=payload.attachments,
        )
    except KeyError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except LLMError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return {
        "chat": _chat_dict(result.get("chat") or {}),
        "user_message": _message_dict(chat_id, result.get("user_message") or {}),
        "assistant_message": _message_dict(
            chat_id, result.get("assistant_message") or {}, _source_ids(request, chat_id)
        ),
    }


@router.post("/chats/{chat_id}/messages/stream")
async def stream_message(
    request: Request, chat_id: str, payload: MessageCreate
) -> StreamingResponse:
    """Antwort als Server-Sent-Events streamen (optimistische UI, „Denken“).

    Die Antwort wird als **Hintergrund-Auftrag** erzeugt und überlebt damit einen
    Seitenwechsel des Browsers. Hier wird nur abonniert und nachgespielt.
    """
    _require_chat(request, chat_id)
    ctx = context(request)
    try:
        job = ctx.chat_jobs.start(
            chat_id,
            content=payload.content,
            provider=payload.provider or None,
            model=payload.model or None,
            attachment_ids=payload.attachments,
        )
    except ChatBusyError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    async def event_source():
        async for event in ctx.chat_jobs.stream(job, replay=True):
            yield _sse(_serialize_event(request, chat_id, event))

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/chats/{chat_id}/messages/stream")
async def follow_message(request: Request, chat_id: str) -> StreamingResponse:
    """Laufende Antwort erneut verfolgen (nach Seitenwechsel/Neuladen).

    Der Client kennt den bisherigen Text bereits über ``GET /api/chats/{id}`` und
    erhält hier nur noch die neuen Ereignisse – zuerst einen ``snapshot`` mit dem
    aktuellen Stand, danach die weiteren Deltas und ``done``/``error``.
    """
    _require_chat(request, chat_id)
    ctx = context(request)
    job = ctx.chat_jobs.active(chat_id)

    async def event_source():
        if job is None:
            return
        yield _sse({"type": "snapshot", "message": _streaming_message(chat_id, job)})
        async for event in ctx.chat_jobs.stream(job, replay=False):
            yield _sse(_serialize_event(request, chat_id, event))

    return StreamingResponse(
        event_source(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/chats/{chat_id}/attachments", status_code=status.HTTP_201_CREATED)
async def upload_attachment(
    request: Request, chat_id: str, file: UploadFile = File(...)
) -> dict:
    _require_chat(request, chat_id)
    ctx = context(request)
    limit = max(1, int(ctx.settings.max_upload_mb)) * 1024 * 1024
    data = await file.read()
    if not data:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Leere Datei.")
    if len(data) > limit:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Datei zu groß (max. {ctx.settings.max_upload_mb} MB).",
        )
    filename = (file.filename or "anhang").strip() or "anhang"
    mime_type = (file.content_type or "application/octet-stream").strip()
    kind = kind_for_mime(mime_type)
    attachment_id = repo.new_id()
    extension = attachment_extension(filename, mime_type)
    relative = f"chats/{chat_id}/{attachment_id}.{extension}"
    ctx.storage.write_bytes(relative, data)
    row = repo.add_chat_attachment(
        ctx.db,
        chat_id=chat_id,
        kind=kind,
        mime_type=mime_type,
        filename=filename,
        path=relative,
        size_bytes=len(data),
        attachment_id=attachment_id,
    )
    repo.touch_chat(ctx.db, chat_id)
    return {"attachment": _attachment_dict(row)}


@router.get("/chats/{chat_id}/attachments/{attachment_id}")
async def download_attachment(request: Request, chat_id: str, attachment_id: str) -> Response:
    _require_chat(request, chat_id)
    ctx = context(request)
    row = repo.get_chat_attachment(ctx.db, attachment_id)
    if row is None or str(row.get("chat_id")) != chat_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Anhang nicht gefunden.")
    data = ctx.storage.read_bytes(str(row.get("path") or ""))
    filename = str(row.get("filename") or "anhang")
    headers = {"Content-Disposition": f"inline; filename*=UTF-8''{quote(filename)}"}
    return Response(
        content=data,
        media_type=str(row.get("mime_type") or "application/octet-stream"),
        headers=headers,
    )
