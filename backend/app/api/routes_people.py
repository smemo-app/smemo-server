"""Globale Personen (Plan 06).

Admin-verwaltet, für normale Nutzer **nicht einsehbar**. Es werden **keine**
Audio-Ausschnitte oder Embeddings ausgeliefert – nur Name/Statistik. Kern ist das
**Zusammenführen** mehrerer Einträge (dieselbe Person).
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field

from .. import repository as repo
from .deps import context, require_admin_in_multi_user
from .routes_sessions import _require_session

router = APIRouter(prefix="/api/people", tags=["people"])
session_router = APIRouter(prefix="/api", tags=["people"])


class PersonCreate(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    notes: str = Field(default="", max_length=2000)


class PersonUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    notes: str | None = Field(default=None, max_length=2000)


class PersonMerge(BaseModel):
    source_ids: list[str] = Field(default_factory=list, max_length=50)
    target_id: str = Field(min_length=1, max_length=64)


class ClusterAssign(BaseModel):
    person_id: str | None = Field(default=None, max_length=64)


def _public(person: dict[str, Any], stats: dict[str, dict[str, int]]) -> dict[str, Any]:
    stat = stats.get(str(person.get("id")), {"sessions": 0, "duration_ms": 0})
    return {
        "id": person.get("id"),
        "name": person.get("name") or "",
        "notes": person.get("notes") or "",
        "sessions": stat["sessions"],
        "duration_ms": stat["duration_ms"],
    }


@router.get("")
async def list_people(
    request: Request, _admin: None = Depends(require_admin_in_multi_user)
) -> dict:
    db = context(request).db
    stats = repo.person_stats(db)
    return {"people": [_public(person, stats) for person in repo.list_people(db)]}


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_person(
    request: Request,
    payload: PersonCreate,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict:
    person = repo.create_person(
        context(request).db, name=payload.name.strip(), notes=payload.notes.strip()
    )
    return {"person": _public(person, {})}


@router.patch("/{person_id}")
async def update_person(
    request: Request,
    person_id: str,
    payload: PersonUpdate,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict:
    repo.update_person(
        context(request).db, person_id, name=payload.name, notes=payload.notes
    )
    person = repo.get_person(context(request).db, person_id)
    if person is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Person nicht gefunden.")
    return {"person": _public(person, repo.person_stats(context(request).db))}


@router.delete("/{person_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_person(
    request: Request, person_id: str, _admin: None = Depends(require_admin_in_multi_user)
) -> Response:
    repo.delete_person(context(request).db, person_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/merge")
async def merge_people(
    request: Request,
    payload: PersonMerge,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict:
    """Mehrere Personen zu einer zusammenführen (dieselbe Person)."""
    result = repo.merge_people(
        context(request).db, source_ids=payload.source_ids, target_id=payload.target_id
    )
    if result is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Zielperson nicht gefunden.")
    return result


@session_router.post("/sessions/{session_id}/clusters/{cluster_key}/person")
async def assign_cluster_person(
    request: Request,
    session_id: str,
    cluster_key: str,
    payload: ClusterAssign,
    _admin: None = Depends(require_admin_in_multi_user),
) -> dict:
    """Einen Sprecher einer Sitzung einer globalen Person zuordnen (Admin)."""
    _require_session(request, session_id)
    db = context(request).db
    clusters = repo.list_clusters(db, session_id)
    target = next(
        (c for c in clusters if str(c.get("cluster_key")) == cluster_key), None
    )
    if target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Sprecher nicht gefunden.")
    repo.assign_cluster_person(db, str(target["id"]), payload.person_id)
    return {"ok": True}
