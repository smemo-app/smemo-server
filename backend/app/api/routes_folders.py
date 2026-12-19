"""Ordner-Verwaltung (Dateiverwaltung): Baum je Benutzer.

Ordner sind reine Metadaten (Tabelle ``folders``); die Aufnahmen liegen weiter
physisch im Storage und tragen nur eine ``folder_id``. Ein Ordner kann
verschachtelt werden (``parent_id``). Umbenennen, Verschieben und Löschen
(Unterordner/Aufnahmen wandern in den Elternordner) sind hier gebündelt.
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from .. import repository as repo
from .deps import can_access_session, context, current_user, record_activity

router = APIRouter(prefix="/api", tags=["folders"])


class FolderCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    parent_id: str | None = Field(default=None, max_length=64)


class FolderUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    parent_id: str | None = Field(default=None, max_length=64)
    # Unterscheidet „parent_id nicht ändern“ (False) von „in die Wurzel“ (True).
    move: bool = False


class SessionsMove(BaseModel):
    ids: list[str] = Field(default_factory=list, max_length=500)
    folder_id: str | None = Field(default=None, max_length=64)


def _owner_id(request: Request) -> str | None:
    user = current_user(request)
    if user is None:
        return None
    return str(user.get("id") or "")


def _folder_dict(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": row.get("id"),
        "name": row.get("name") or "",
        "parent_id": row.get("parent_id") or None,
    }


def _folder_name(request: Request, folder_id: str | None) -> str:
    """Name eines Ordners (leer für die Wurzel/unbekannt) für das Protokoll."""
    if not folder_id:
        return ""
    row = repo.get_folder(context(request).db, str(folder_id))
    return str((row or {}).get("name") or "")


def _require_owned_folder(request: Request, folder_id: str) -> dict[str, Any]:
    folder = repo.get_folder(context(request).db, folder_id)
    if folder is None or str(folder.get("owner_id") or "") != str(_owner_id(request) or ""):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Ordner nicht gefunden.")
    return folder


def _validate_parent(
    request: Request, folder_id: str | None, parent_id: str | None
) -> str | None:
    """Prüft den Ziel-Elternordner (Existenz, Eigentum, kein Zyklus)."""
    if not parent_id:
        return None
    parent = _require_owned_folder(request, parent_id)
    if folder_id and str(parent_id) == str(folder_id):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Ein Ordner kann nicht sein eigener Elternordner sein.",
        )
    if folder_id:
        # Aufsteigend prüfen: der neue Elternordner darf kein Nachfahre sein.
        folders = {
            str(item["id"]): item
            for item in repo.list_folders(
                context(request).db, owner_id=_owner_id(request)
            )
        }
        walker: dict[str, Any] | None = parent
        seen: set[str] = set()
        while walker:
            current = str(walker.get("id") or "")
            if not current or current in seen:
                break
            if current == str(folder_id):
                raise HTTPException(
                    status.HTTP_400_BAD_REQUEST,
                    detail="Ordner kann nicht in einen eigenen Unterordner verschoben werden.",
                )
            seen.add(current)
            parent_key = str(walker.get("parent_id") or "")
            walker = folders.get(parent_key) if parent_key else None
    return str(parent["id"])


@router.get("/folders")
async def list_folders(request: Request) -> dict:
    folders = repo.list_folders(context(request).db, owner_id=_owner_id(request))
    folders.sort(key=lambda item: str(item.get("name") or "").lower())
    return {"folders": [_folder_dict(folder) for folder in folders]}


@router.post("/folders", status_code=status.HTTP_201_CREATED)
async def create_folder(request: Request, payload: FolderCreate) -> dict:
    parent_id = _validate_parent(request, None, payload.parent_id)
    folder = repo.create_folder(
        context(request).db,
        name=payload.name.strip(),
        parent_id=parent_id,
        owner_id=_owner_id(request),
    )
    record_activity(
        request,
        kind="folder_create",
        entity_kind="folder",
        entity_id=str(folder.get("id") or ""),
        details={"name": str(folder.get("name") or "")},
    )
    return {"folder": _folder_dict(folder)}


@router.patch("/folders/{folder_id}")
async def update_folder(request: Request, folder_id: str, payload: FolderUpdate) -> dict:
    folder = _require_owned_folder(request, folder_id)
    fields: dict[str, Any] = {}
    if payload.name is not None:
        fields["name"] = payload.name.strip()
    if payload.move:
        fields["parent_id"] = _validate_parent(request, folder_id, payload.parent_id)
    if fields:
        repo.update_folder(context(request).db, folder_id, **fields)
    if payload.move:
        record_activity(
            request,
            kind="move",
            entity_kind="folder",
            entity_id=folder_id,
            details={
                "before": _folder_name(request, folder.get("parent_id")),
                "after": _folder_name(request, fields.get("parent_id")),
            },
        )
    fresh = repo.get_folder(context(request).db, folder_id) or {}
    return {"folder": _folder_dict(fresh)}


@router.delete("/folders/{folder_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_folder(request: Request, folder_id: str) -> Response:
    _require_owned_folder(request, folder_id)
    repo.delete_folder(context(request).db, folder_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/sessions/move")
async def move_sessions(request: Request, payload: SessionsMove) -> dict:
    """Mehrfachauswahl verschieben: ``ids`` in ``folder_id`` (leer = Wurzel)."""
    target = None
    if payload.folder_id:
        target = str(_require_owned_folder(request, payload.folder_id)["id"])
    db = context(request).db
    # Erst alle prüfen (Zugriff), dann verschieben – kein Teil-Update.
    for session_id in payload.ids:
        session = repo.get_session(db, str(session_id))
        if session is None or not can_access_session(request, session):
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Session nicht gefunden.")
    before_name = ""
    if payload.ids:
        first = repo.get_session(db, str(payload.ids[0])) or {}
        before_name = _folder_name(request, first.get("folder_id"))
    for session_id in payload.ids:
        repo.update_session(db, str(session_id), folder_id=target)
    record_activity(
        request,
        kind="move",
        entity_kind="session",
        entity_id=",".join(str(item) for item in payload.ids)[:128],
        details={
            "before": before_name,
            "after": _folder_name(request, target),
            "count": len(payload.ids),
        },
    )
    return {"moved": len(payload.ids), "folder_id": target}
