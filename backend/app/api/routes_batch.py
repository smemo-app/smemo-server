"""Batch-Aktionen und Sammel-ZIP-Export (Plan 04)."""

from __future__ import annotations

import json
import re
import zipfile
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask
from pydantic import BaseModel, Field

from .. import repository as repo
from ..llm import LLMError
from ..utils import human_duration, ms_to_timestamp, utcnow_iso
from .deps import can_access_session, context

router = APIRouter(prefix="/api", tags=["batch"])

ACTIVE_STATUSES = {"queued", "preparing", "transcribing", "diarizing", "analyzing", "capturing"}
MAX_BATCH = 50


class BatchIds(BaseModel):
    ids: list[str] = Field(default_factory=list, max_length=MAX_BATCH)


class BatchAnalyze(BatchIds):
    template_key: str = Field(min_length=1, max_length=64)
    provider: str | None = Field(default=None, max_length=40)
    model: str | None = Field(default=None, max_length=120)


class ExportRequest(BatchIds):
    include_audio: bool = True
    include_transcript: bool = True
    include_analyses: bool = True
    include_meta: bool = True


def _safe_name(value: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]+", "_", str(value or "")).strip("_")
    return name[:60] or "aufnahme"


def _accessible(request: Request, ids: list[str]) -> list[dict[str, Any]]:
    ctx = context(request)
    result: list[dict[str, Any]] = []
    for session_id in ids:
        session = repo.get_session(ctx.db, session_id)
        if session is not None and can_access_session(request, session):
            result.append(session)
    return result


@router.post("/batch/reprocess", status_code=status.HTTP_202_ACCEPTED)
async def batch_reprocess(request: Request, payload: BatchIds) -> dict:
    ctx = context(request)
    started: list[str] = []
    skipped: list[str] = []
    for session in _accessible(request, payload.ids):
        session_id = str(session["id"])
        if session.get("status") in ACTIVE_STATUSES:
            skipped.append(session_id)
            continue
        repo.delete_segments(ctx.db, session_id)
        repo.update_session(
            ctx.db, session_id, status="queued",
            stage_message="Erneute Verarbeitung eingeplant ...", error="", progress=1,
        )
        ctx.runner.start(session_id)
        started.append(session_id)
    return {"started": started, "skipped": skipped}


@router.post("/batch/analyze", status_code=status.HTTP_202_ACCEPTED)
async def batch_analyze(request: Request, payload: BatchAnalyze) -> dict:
    ctx = context(request)
    created: list[str] = []
    failed: list[dict[str, str]] = []
    for session in _accessible(request, payload.ids):
        session_id = str(session["id"])
        try:
            analysis = await ctx.analysis.create(
                session_id,
                payload.template_key,
                model=payload.model or None,
                provider=payload.provider or None,
            )
        except (KeyError, LLMError) as exc:
            failed.append({"id": session_id, "error": str(exc)})
            continue
        created.append(str(analysis.get("id")))
    return {"created": created, "failed": failed}


@router.post("/batch/delete")
async def batch_delete(request: Request, payload: BatchIds) -> dict:
    ctx = context(request)
    deleted: list[str] = []
    for session in _accessible(request, payload.ids):
        session_id = str(session["id"])
        repo.delete_session(ctx.db, session_id)
        ctx.storage.delete_session(session_id)
        deleted.append(session_id)
    return {"deleted": deleted}


def _transcript_markdown(session: dict[str, Any], segments: list[dict[str, Any]]) -> str:
    lines = [f"# {session.get('title') or 'Aufnahme'}", ""]
    lines.append(f"- Datum: {(session.get('created_at') or '')[:19].replace('T', ' ')}")
    lines.append(f"- Dauer: {human_duration(session.get('duration_ms') or 0)}")
    lines.append("")
    for segment in segments:
        speaker = segment.get("speaker_label") or "Sprecher"
        lines.append(
            f"**[{ms_to_timestamp(segment['start_ms'])}] {speaker}:** {segment['text']}"
        )
    return "\n".join(lines)


@router.post("/sessions/export")
async def export_sessions(request: Request, payload: ExportRequest) -> FileResponse:
    ctx = context(request)
    sessions = _accessible(request, payload.ids)
    if not sessions:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Keine exportierbaren Aufnahmen.")

    target = ctx.storage.tmp_dir / f"export-{repo.new_id()}.zip"
    try:
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            for session in sessions:
                session_id = str(session["id"])
                folder = _safe_name(session.get("title") or session_id)
                if payload.include_transcript:
                    segments = repo.list_segments(ctx.db, session_id)
                    archive.writestr(f"{folder}/transcript.md", _transcript_markdown(session, segments))
                if payload.include_analyses:
                    for analysis in repo.list_analyses(ctx.db, session_id):
                        if not str(analysis.get("content") or "").strip():
                            continue
                        name = _safe_name(analysis.get("title") or analysis.get("template_key") or analysis["id"])
                        archive.writestr(f"{folder}/analyses/{name}.md", str(analysis["content"]))
                if payload.include_meta:
                    meta = {
                        "id": session_id,
                        "title": session.get("title"),
                        "created_at": session.get("created_at"),
                        "duration_ms": session.get("duration_ms"),
                        "language": session.get("language"),
                        "speaker_count": session.get("speaker_count"),
                        "exported_at": utcnow_iso(),
                    }
                    archive.writestr(
                        f"{folder}/meta.json",
                        json.dumps(meta, ensure_ascii=False, indent=2),
                    )
                if payload.include_audio:
                    mix = ctx.storage.resolve(f"work/{session_id}/mix.wav")
                    if mix.is_file():
                        archive.write(ctx.storage.plain_path(mix), f"{folder}/audio.wav")
    except Exception:  # noqa: BLE001 - Temp aufräumen, dann weiterwerfen
        target.unlink(missing_ok=True)
        raise

    filename = f"smemo-export-{utcnow_iso()[:10]}.zip"
    return FileResponse(
        target,
        media_type="application/zip",
        filename=filename,
        background=BackgroundTask(target.unlink, missing_ok=True),
    )
