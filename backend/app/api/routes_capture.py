"""Capture-Endpunkte: Session anlegen, PCM-Chunks streamen, abschliessen.

Protokoll des nativen Clients (siehe ``client/``):
1. ``POST /api/capture/sessions``      -> session_id + track_ids
2. ``POST .../chunks?track=&seq=``     -> rohe PCM-Chunks (int16 LE, mono, 16 kHz)
3. ``POST .../finish``                 -> Pipeline startet (Transkription/Diarization/LLM)
"""

from __future__ import annotations

import json
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field

from .. import repository as repo
from ..audio import SAMPLE_RATE, pcm16_duration_ms
from ..languages import normalize_language
from ..storage import is_valid_session_id
from ..stt import parse_overrides
from .deps import can_access_session, context, record_activity, session_owner_id, stt_overrides_allowed
from .routes_sessions import session_detail

router = APIRouter(prefix="/api/capture", tags=["capture"])

SOURCE_ROLES: dict[str, list[str]] = {
    "mic": ["microphone"],
    "system": ["system"],
    "mixed": ["mixed"],
    "split": ["microphone", "system"],
}


class CaptureCreate(BaseModel):
    title: str = Field(default="", max_length=200)
    source: Literal["mic", "system", "mixed", "split"] = "split"
    live: bool = False
    language: str = Field(default="", max_length=16)
    # Erwartete Sprecherzahl inklusive der aufnehmenden Person (0 = automatisch).
    speakers: int = Field(default=0, ge=0, le=20)
    # STT-Vorgabe (Modell/Gerät/Berechnung/Qualität) – primär für Debug/Test.
    stt: dict[str, Any] | None = None


def _require_capturing(request: Request, session_id: str) -> dict:
    if not is_valid_session_id(session_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Session nicht gefunden.")
    session = repo.get_session(context(request).db, session_id)
    if session is None or not can_access_session(request, session):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Session nicht gefunden.")
    if session["status"] != "capturing":
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=f"Session nimmt nicht auf (Status: {session['status']}).",
        )
    return session


@router.post("/sessions", status_code=status.HTTP_201_CREATED)
async def create_capture(request: Request, payload: CaptureCreate) -> dict:
    ctx = context(request)
    roles = SOURCE_ROLES[payload.source]
    # Erweiterte STT-Vorgabe (Debug/Test) nur für Admins; sonst bleibt es bei "auto".
    stt_clean = parse_overrides(payload.stt) if stt_overrides_allowed(request) else {}
    session = repo.create_session(
        ctx.db,
        title=payload.title.strip()[:200] or "Live-Aufnahme",
        status="capturing",
        source="capture",
        capture_source=payload.source,
        live=payload.live,
        language=normalize_language(payload.language),
        speaker_count=payload.speakers,
        stt_options=json.dumps(stt_clean, ensure_ascii=False) if stt_clean else "",
        user_id=session_owner_id(request),
    )
    session_id = session["id"]
    tracks = []
    for position, role in enumerate(roles):
        track_id = repo.new_id()
        pcm = ctx.storage.pcm_path(session_id, track_id)
        pcm.parent.mkdir(parents=True, exist_ok=True)
        pcm.touch()
        repo.add_track(
            ctx.db,
            session_id=session_id,
            role=role,
            position=position,
            pcm_path=ctx.storage.relative(pcm),
            sample_rate=SAMPLE_RATE,
            track_id=track_id,
        )
        tracks.append({"id": track_id, "role": role})
    repo.add_event(ctx.db, session_id, f"Capture-Session gestartet ({payload.source}).")
    record_activity(
        request,
        kind="upload",
        entity_kind="session",
        entity_id=session_id,
        details={
            "title": str(session.get("title") or ""),
            "filename": "",
            "duration_ms": 0,
            "source": "capture",
        },
    )
    return {
        "session_id": session_id,
        "tracks": tracks,
        "sample_rate": SAMPLE_RATE,
        "chunk_bytes_max": ctx.settings.max_chunk_bytes,
        "live": payload.live,
    }


@router.post("/sessions/{session_id}/chunks")
async def upload_chunk(
    request: Request,
    session_id: str,
    track: str = Query(..., min_length=8, max_length=64),
    seq: int = Query(..., ge=0),
) -> dict:
    """Nimmt rohe PCM-Chunks an und haengt sie an die Spur an."""
    ctx = context(request)
    session = _require_capturing(request, session_id)
    body = await request.body()
    if not body:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Leerer Chunk.")
    if len(body) > ctx.settings.max_chunk_bytes:
        raise HTTPException(
            status.HTTP_413_REQUEST_ENTITY_TOO_LARGE,
            detail=f"Chunk überschreitet {ctx.settings.max_chunk_mb} MB.",
        )
    if len(body) % 2 != 0:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, detail="PCM-Chunks müssen 16-bit-Samples enthalten."
        )
    track_row = repo.get_track(ctx.db, track)
    if track_row is None or track_row["session_id"] != session_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Track nicht gefunden.")
    expected = int(track_row.get("chunk_seq") or 0)
    if seq != expected:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=f"Unerwartete Sequenznummer (erwartet: {expected}, erhalten: {seq}).",
        )
    pcm = ctx.storage.resolve(track_row["pcm_path"])
    sample_rate = int(track_row.get("sample_rate") or SAMPLE_RATE)
    offset_ms = pcm16_duration_ms(pcm.stat().st_size, sample_rate)
    with pcm.open("ab") as handle:
        handle.write(body)
    duration_ms = pcm16_duration_ms(pcm.stat().st_size, sample_rate)
    repo.update_track(ctx.db, track, chunk_seq=seq + 1, duration_ms=duration_ms)
    total_ms = sum(
        int(item.get("duration_ms") or 0) for item in repo.list_tracks(ctx.db, session_id)
    )
    repo.update_session(ctx.db, session_id, duration_ms=total_ms)

    live_accepted = False
    if session.get("live"):
        live_accepted = await ctx.live.submit(
            session_id=session_id,
            track_id=track,
            chunk=body,
            offset_ms=offset_ms,
            seq=seq,
            language=(session.get("language") or "").strip() or None,
            sample_rate=sample_rate,
        )
    return {
        "track": track,
        "seq": seq,
        "received_bytes": len(body),
        "duration_ms": duration_ms,
        "session_duration_ms": total_ms,
        "live_accepted": live_accepted,
    }


@router.post("/sessions/{session_id}/finish", status_code=status.HTTP_202_ACCEPTED)
async def finish_capture(request: Request, session_id: str) -> dict:
    _require_capturing(request, session_id)
    ctx = context(request)
    tracks = repo.list_tracks(ctx.db, session_id)
    if not tracks or not any(int(item.get("duration_ms") or 0) > 0 for item in tracks):
        repo.delete_session(ctx.db, session_id)
        ctx.storage.delete_session(session_id)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Aufnahme enthält kein Audio.")
    # Stufe 2: Roh-PCM nach Aufnahmeende versiegeln (keine weiteren Chunks).
    for track in tracks:
        pcm_relative = track.get("pcm_path")
        if pcm_relative:
            ctx.storage.seal_in_place(ctx.storage.resolve(pcm_relative))
    repo.update_session(
        ctx.db,
        session_id,
        status="queued",
        stage_message="Aufnahme beendet, Verarbeitung startet ...",
    )
    repo.add_event(ctx.db, session_id, "Aufnahme beendet.")
    ctx.runner.start(session_id)
    return session_detail(request, session_id)


@router.post("/sessions/{session_id}/abort", status_code=status.HTTP_204_NO_CONTENT)
async def abort_capture(request: Request, session_id: str) -> Response:
    _require_capturing(request, session_id)
    ctx = context(request)
    repo.delete_session(ctx.db, session_id)
    ctx.storage.delete_session(session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/sessions/{session_id}")
async def capture_status(request: Request, session_id: str) -> dict:
    return session_detail(request, session_id)
