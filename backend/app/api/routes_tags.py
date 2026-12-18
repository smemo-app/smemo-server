"""Farbige Tags für Aufnahmen und Chats (Plan 02)."""

from __future__ import annotations

import re
from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from .. import repository as repo
from .deps import can_access_chat, can_access_session, context, current_user

router = APIRouter(prefix="/api", tags=["tags"])

_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
DEFAULT_COLOR = "#5b9dff"


class TagCreate(BaseModel):
    label: str = Field(min_length=1, max_length=50)
    color: str = Field(default="", max_length=9)


class TagUpdate(BaseModel):
    label: str = Field(min_length=1, max_length=50)
    color: str = Field(default="", max_length=9)


class TagsSet(BaseModel):
    tags: list[dict[str, str]] = Field(default_factory=list)


def _owner_id(request: Request) -> str | None:
    user = current_user(request)
    if user is None:
        return None
    return str(user.get("id") or "")


def _clean_color(value: str) -> str:
    text = (value or "").strip()
    return text if _COLOR_RE.match(text) else DEFAULT_COLOR


def _public(row: dict[str, Any]) -> dict[str, Any]:
    return {"id": row.get("id"), "label": row.get("label"), "color": row.get("color")}


@router.get("/tags")
async def list_tags(request: Request) -> dict:
    tags = repo.list_tags(context(request).db, owner_id=_owner_id(request))
    return {"tags": [_public(tag) for tag in tags]}


@router.post("/tags", status_code=status.HTTP_201_CREATED)
async def create_tag(request: Request, payload: TagCreate) -> dict:
    tag = repo.get_or_create_tag(
        context(request).db,
        owner_id=_owner_id(request),
        label=payload.label.strip(),
        color=_clean_color(payload.color),
    )
    return {"tag": _public(tag)}


@router.patch("/tags/{tag_id}")
async def update_tag(request: Request, tag_id: str, payload: TagUpdate) -> dict:
    repo.update_tag(
        context(request).db,
        tag_id,
        owner_id=_owner_id(request),
        label=payload.label.strip(),
        color=_clean_color(payload.color),
    )
    tags = repo.list_tags(context(request).db, owner_id=_owner_id(request))
    for tag in tags:
        if str(tag.get("id")) == tag_id:
            return {"tag": _public(tag)}
    raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Tag nicht gefunden.")


@router.delete("/tags/{tag_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_tag(request: Request, tag_id: str) -> Response:
    repo.delete_tag(context(request).db, tag_id, owner_id=_owner_id(request))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


def _require_session(request: Request, session_id: str) -> dict[str, Any]:
    session = repo.get_session(context(request).db, session_id)
    if session is None or not can_access_session(request, session):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Session nicht gefunden.")
    return session


def _require_chat(request: Request, chat_id: str) -> dict[str, Any]:
    chat = repo.get_chat(context(request).db, chat_id)
    if chat is None or not can_access_chat(request, chat):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Chat nicht gefunden.")
    return chat


def _normalized(payload: TagsSet) -> list[dict[str, str]]:
    seen: list[dict[str, str]] = []
    labels: set[str] = set()
    for item in payload.tags:
        label = str(item.get("label") or "").strip()[:50]
        if not label:
            continue
        key = label.lower()
        if key in labels:
            continue
        labels.add(key)
        seen.append({"label": label, "color": _clean_color(str(item.get("color") or ""))})
    return seen


@router.put("/sessions/{session_id}/tags")
async def set_session_tags(request: Request, session_id: str, payload: TagsSet) -> dict:
    session = _require_session(request, session_id)
    owner_id = session.get("user_id")
    repo.set_entity_tags(
        context(request).db,
        owner_id=owner_id,
        entity_kind="session",
        entity_id=session_id,
        tags=_normalized(payload),
    )
    tags = repo.list_entity_tags(
        context(request).db, owner_id=owner_id, entity_kind="session", entity_id=session_id
    )
    return {"tags": [_public(tag) for tag in tags]}


@router.put("/chats/{chat_id}/tags")
async def set_chat_tags(request: Request, chat_id: str, payload: TagsSet) -> dict:
    chat = _require_chat(request, chat_id)
    owner_id = chat.get("user_id")
    repo.set_entity_tags(
        context(request).db,
        owner_id=owner_id,
        entity_kind="chat",
        entity_id=chat_id,
        tags=_normalized(payload),
    )
    tags = repo.list_entity_tags(
        context(request).db, owner_id=owner_id, entity_kind="chat", entity_id=chat_id
    )
    return {"tags": [_public(tag) for tag in tags]}
