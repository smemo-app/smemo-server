"""Resumierbare Uploads (Plan 05): Chunks zusammensetzen, dann Pipeline starten."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field, model_validator

from .. import repository as repo
from ..security import CONTAINERS_BY_EXTENSION, sniff_audio_container, validate_upload_name
from ..stt import parse_overrides
from .deps import (
    can_access_session,
    context,
    record_activity,
    session_owner_id,
    stt_overrides_allowed,
)

router = APIRouter(prefix="/api/uploads", tags=["uploads"])


# Zeitpunkte inkl. Zeitzone unverändert übernehmen (z. B. JS toISOString).
Timestamp = Annotated[str, Field(
    max_length=32,
    pattern=r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,6})?(Z|[+-]\d\d:\d\d)$",
)]
Milliseconds = Annotated[int, Field(strict=True, ge=0, le=2**53 - 1)]


class RecordingPause(BaseModel):
    started_at: Timestamp
    ended_at: Timestamp
    audio_position_ms: Milliseconds
    duration_ms: Milliseconds

    @model_validator(mode="after")
    def check_times(self) -> RecordingPause:
        start = datetime.fromisoformat(self.started_at.replace("Z", "+00:00"))
        end = datetime.fromisoformat(self.ended_at.replace("Z", "+00:00"))
        if end < start:
            raise ValueError("Pausenende liegt vor dem Beginn.")
        return self


class UploadCreate(BaseModel):
    filename: str = Field(min_length=1, max_length=200)
    size: int = Field(default=0, ge=0)
    title: str = Field(default="", max_length=200)
    language: str = Field(default="", max_length=16)
    language_mode: str = Field(default="single", pattern=r"^(single|multi)$")
    speakers: int = Field(default=0, ge=0, le=20)
    # Gewählte Auswertungs-Vorlage (leer = keine automatische Auswertung).
    analyze_template: str = Field(default="", max_length=80)
    # STT-Vorgabe (Modell/Gerät/Berechnung/Qualität) – primär für Debug/Test.
    stt: dict[str, Any] | None = None
    recording_pauses: list[RecordingPause] = Field(default_factory=list, max_length=1000)


def _part_path(request: Request, upload_id: str) -> Path:
    return context(request).storage.tmp_dir / "uploads" / f"{upload_id}.part"


def _require_upload(request: Request, upload_id: str) -> dict:
    ctx = context(request)
    upload = repo.get_upload(ctx.db, upload_id)
    if upload is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Upload nicht gefunden.")
    session = repo.get_session(ctx.db, str(upload["session_id"]))
    if session is None or not can_access_session(request, session):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Upload nicht gefunden.")
    return upload


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_upload(request: Request, payload: UploadCreate) -> dict:
    from .routes_sessions import _clean_template

    ctx = context(request)
    extension, display_name = validate_upload_name(payload.filename, ctx.settings)
    fallback_title = Path(display_name).stem[:120] or "Upload"
    owner = session_owner_id(request)
    # Erweiterte STT-Vorgabe (Debug/Test) nur für Admins; sonst bleibt es bei "auto".
    stt_clean = parse_overrides(payload.stt) if stt_overrides_allowed(request) else {}
    session = repo.create_session(
        ctx.db,
        title=(payload.title or "").strip()[:200] or fallback_title,
        status="uploaded",
        source="upload",
        language=payload.language,
        language_mode=payload.language_mode,
        original_filename=display_name,
        speaker_count=payload.speakers,
        stt_options=json.dumps(stt_clean, ensure_ascii=False) if stt_clean else "",
        analyze_template=_clean_template(payload.analyze_template),
        recording_pauses=json.dumps([pause.model_dump() for pause in payload.recording_pauses])
        if payload.recording_pauses else "",
        user_id=owner,
    )
    upload = repo.create_upload(
        ctx.db,
        session_id=session["id"],
        owner_id=owner,
        extension=extension,
        filename=display_name,
        size_bytes=payload.size,
        title=str(session.get("title") or ""),
        language=payload.language,
        speakers=payload.speakers,
        auto_analyze=False,
    )
    part = _part_path(request, str(upload["id"]))
    part.parent.mkdir(parents=True, exist_ok=True)
    part.write_bytes(b"")
    return {"upload_id": upload["id"], "session_id": session["id"], "received": 0}


@router.get("/{upload_id}")
async def upload_status(request: Request, upload_id: str) -> dict:
    upload = _require_upload(request, upload_id)
    return {
        "upload_id": upload_id,
        "received": int(upload.get("received") or 0),
        "size": int(upload.get("size_bytes") or 0),
        "status": upload.get("status"),
    }


@router.put("/{upload_id}/chunk")
async def upload_chunk(request: Request, upload_id: str, offset: int = 0) -> dict:
    upload = _require_upload(request, upload_id)
    if upload.get("status") != "open":
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Upload ist abgeschlossen.")
    part = _part_path(request, upload_id)
    if not part.is_file():
        part.parent.mkdir(parents=True, exist_ok=True)
        part.write_bytes(b"")
    current = part.stat().st_size
    if offset != current:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=f"Offset {offset} passt nicht (erwartet {current}).",
        )
    body = await request.body()
    settings = context(request).settings
    if current + len(body) > settings.max_upload_bytes:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Datei überschreitet das Limit von {settings.max_upload_mb} MB.",
        )
    with part.open("ab") as handle:
        handle.write(body)
    received = part.stat().st_size
    repo.update_upload(context(request).db, upload_id, received=received)
    return {"received": received}


@router.post("/{upload_id}/finish")
async def upload_finish(request: Request, upload_id: str) -> dict:
    from .routes_sessions import _ingest_uploaded, session_detail

    upload = _require_upload(request, upload_id)
    ctx = context(request)
    if upload.get("status") != "open":
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Upload ist bereits abgeschlossen.")
    part = _part_path(request, upload_id)
    if not part.is_file() or part.stat().st_size == 0:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Keine Daten empfangen.")
    extension = str(upload["extension"])
    container = sniff_audio_container(part.read_bytes()[:64])
    if container is None or container not in CONTAINERS_BY_EXTENSION.get(extension, frozenset()):
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Dateiinhalt ist kein erkennbares Audio-Format.",
        )
    session_id = str(upload["session_id"])
    destination = ctx.storage.upload_path(session_id, extension)
    destination.parent.mkdir(parents=True, exist_ok=True)
    part.replace(destination)
    try:
        await _ingest_uploaded(ctx, session_id, destination)
    except HTTPException:
        repo.delete_session(ctx.db, session_id)
        ctx.storage.delete_session(session_id)
        repo.delete_upload(ctx.db, upload_id)
        raise
    except Exception as exc:  # noqa: BLE001 - Decode-/Wertefehler als 400
        repo.delete_session(ctx.db, session_id)
        ctx.storage.delete_session(session_id)
        repo.delete_upload(ctx.db, upload_id)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    repo.update_upload(ctx.db, upload_id, status="done")
    ctx.runner.start(session_id)
    detail = session_detail(request, session_id)
    record_activity(
        request,
        kind="upload",
        entity_kind="session",
        entity_id=session_id,
        details={
            "title": str(detail.get("title") or upload.get("title") or ""),
            "filename": str(upload.get("filename") or ""),
            "duration_ms": int(detail.get("duration_ms") or 0),
            "source": "upload",
        },
    )
    return detail
