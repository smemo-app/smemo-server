"""Session-Endpunkte: Upload, Liste, Detail, Export, Audio, Sprecher, Reprocess."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

import numpy as np
from fastapi import APIRouter, File, Form, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse, Response
from pydantic import BaseModel, Field

from .. import repository as repo
from ..audio import SAMPLE_RATE, mix_audio_files
from ..audio.decode import DecodeError
from ..crypto import CryptoError
from ..exporters import FORMATS, export_session
from ..languages import label, normalize_language
from ..pipeline.speaker_groups import combine_embeddings
from ..profiles import MIN_VOICE_SAMPLE_MS, remember_voice, voice_sample_seconds
from ..security import store_upload, validate_upload_name
from ..storage import is_valid_session_id
from ..stt import describe as describe_stt
from ..stt import parse_overrides, resolve_options
from .deps import (
    can_access_session,
    context,
    current_user,
    is_admin,
    record_activity,
    require_admin_reason,
    session_owner_id,
    stt_overrides_allowed,
)

router = APIRouter(prefix="/api/sessions", tags=["sessions"])

ACTIVE_STATUSES = {"queued", "preparing", "transcribing", "diarizing", "analyzing"}


class SessionPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    favorite: bool | None = None
    notes: str | None = Field(default=None, max_length=20_000)
    # Angezeigte Sprecher-Variante: schnell (segmentgenau) oder wort-genau.
    active_variant: str | None = Field(default=None, pattern=r"^(fast|word)$")


class SpeakerPatch(BaseModel):
    label: str = Field(min_length=1, max_length=80, pattern=r"\S")
    role: str | None = Field(default=None, max_length=80)
    profile_id: str | None = None
    # Stimme unter diesem Namen merken -> automatische Zuordnung in künftigen Aufnahmen
    remember: bool = False


class SegmentPatch(BaseModel):
    cluster_id: str = Field(min_length=8, max_length=64)


class SpeakerMerge(BaseModel):
    source_cluster_id: str = Field(min_length=8, max_length=64)
    target_cluster_id: str = Field(min_length=8, max_length=64)


class ReprocessRequest(BaseModel):
    # Neue Vorgabe für die Sprecherzahl (0 = automatisch erkennen).
    speakers: int | None = Field(default=None, ge=0, le=20)
    # Neue Sprachvorgabe (leer/„auto“ = automatisch erkennen, z. B. „gsw“).
    language: str | None = Field(default=None, max_length=16)
    # Automatik-Modus: einsprachig (schnell) oder mehrsprachig (je Abschnitt).
    language_mode: str | None = Field(default=None, pattern=r"^(single|multi)$")
    # STT-Vorgabe (Modell/Gerät/Berechnung/Qualität) – primär für Debug/Test.
    stt: dict[str, Any] | None = None


class RediarizeRequest(BaseModel):
    # Neue Vorgabe für die Sprecherzahl (0 = automatisch erkennen).
    speakers: int | None = Field(default=None, ge=0, le=20)
    # Wort-genaue Zuordnung erzwingen (einmaliger Wort-Zeitstempel-Lauf).
    word_alignment: bool = False


def _language_report(session: dict[str, Any]) -> dict[str, Any]:
    """Sprachbericht aus der DB-Zeile als Dict (robust gegen alte Daten)."""
    raw = session.get("language_report")
    if isinstance(raw, dict):
        return raw
    try:
        parsed = json.loads(raw or "")
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _clamp_speakers(value: int) -> int:
    return max(0, min(20, int(value or 0)))


def _variant_exists(db: Any, session_id: str, variant: str) -> bool:
    row = db.query_one(
        "SELECT 1 AS ok FROM segments WHERE session_id = ? AND variant = ? AND is_partial = 0 LIMIT 1",
        (session_id, str(variant)),
    )
    return row is not None


def _ensure_mix(storage: Any, session_id: str, rows: list[dict]) -> Path:
    """Baut (und cached) einen Mixdown aller Spuren – neu, wenn eine Quelle neuer ist."""
    sources = [storage.resolve(row["wav_path"]) for row in rows]
    target = storage.mix_path(session_id)
    newest = max(path.stat().st_mtime for path in sources)
    if target.is_file() and target.stat().st_size > 44 and target.stat().st_mtime >= newest:
        return target
    # Mix aus lesbaren Klartext-Kopien bauen und das Ergebnis versiegelt ablegen.
    plain_sources = [storage.plain_path(path) for path in sources]
    temp_mix = storage.tmp_dir / f"mix_{session_id}.wav"
    try:
        mix_audio_files(plain_sources, temp_mix, SAMPLE_RATE)
        return storage.seal_from(temp_mix, target)
    finally:
        temp_mix.unlink(missing_ok=True)


def _require_session(request: Request, session_id: str) -> dict:
    if not is_valid_session_id(session_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Session nicht gefunden.")
    db = context(request).db
    raw = db.query_one("SELECT user_id FROM sessions WHERE id = ?", (session_id,))
    if raw is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Session nicht gefunden.")
    # Admin-Zugriff auf fremde Daten: Begründung + Audit-Pflicht (vor dem Entschlüsseln).
    require_admin_reason(request, raw)
    session = repo.get_session(db, session_id)
    # Mandantentrennung: fremde Sessions sehen aus wie „nicht vorhanden“.
    if session is None or not can_access_session(request, session):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Session nicht gefunden.")
    return session


def session_detail(request: Request, session_id: str) -> dict:
    """Vollständiges Session-Paket für UI/Polling."""
    ctx = context(request)
    raw = ctx.db.query_one("SELECT user_id FROM sessions WHERE id = ?", (session_id,))
    if raw is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Session nicht gefunden.")
    require_admin_reason(request, raw)
    session = repo.get_session(ctx.db, session_id)
    if session is None or not can_access_session(request, session):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Session nicht gefunden.")
    include_partial = session["status"] == "capturing" or bool(session.get("live"))
    segments = repo.list_segments(ctx.db, session_id, include_partial=include_partial)
    tracks = repo.list_tracks(ctx.db, session_id)
    pauses = json.loads(session.pop("recording_pauses", "") or "[]")
    stt_effective = resolve_options(ctx.settings, session.get("stt_options") or "")
    return {
        "session": session,
        "recording_pauses": pauses,
        "language_report": _language_report(session),
        # STT-Konfiguration: gesetzt (Vorgabe), zuletzt genutzt, aktuell wirksam.
        "stt": {
            "configured": parse_overrides(session.get("stt_options") or ""),
            "processed": parse_overrides(session.get("processed_stt_options") or ""),
            "effective": stt_effective.as_dict(),
            "label": describe_stt(stt_effective),
        },
        "tags": repo.list_entity_tags(
            ctx.db,
            owner_id=session.get("user_id"),
            entity_kind="session",
            entity_id=session_id,
        ),
        "tracks": [
            {
                "id": track["id"],
                "role": track["role"],
                "duration_ms": track["duration_ms"],
                "sample_rate": track["sample_rate"],
                "has_wav": bool(track.get("wav_path")),
            }
            for track in tracks
        ],
        "segments": segments,
        "clusters": repo.list_clusters(ctx.db, session_id),
        "merge_suggestions": repo.list_merge_suggestions(ctx.db, session_id),
        "segment_suggestions": repo.list_segment_suggestions(ctx.db, session_id),
        "analyses": repo.list_analyses(ctx.db, session_id),
        "variants": repo.list_segment_variants(ctx.db, session_id),
        "queue": _session_queue_info(request, session_id),
    }


def _session_queue_info(request: Request, session_id: str) -> dict | None:
    """Warteschlangen-Info einer Aufnahme (Position/Priorität) für die Detailseite."""
    ctx = context(request)
    scheduler = getattr(ctx, "scheduler", None)
    if scheduler is None:
        return None
    wanted = {f"transcription:{session_id}", f"speakers:{session_id}"}
    for entry in scheduler.snapshot():
        if entry["id"] in wanted:
            return {
                "priority": entry["priority"],
                "effective_priority": entry["effective_priority"],
                "position": entry["position"],
                "running": entry["running"],
                "waiting": entry["waiting"],
                "paused": entry["paused"],
            }
    return None


_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _clean_date(value: str) -> str:
    """Akzeptiert nur ``YYYY-MM-DD`` (sonst leer = kein Datumsfilter)."""
    text = (value or "").strip()
    return text if _DATE_RE.match(text) else ""


_TEMPLATE_KEY_RE = re.compile(r"^[A-Za-z0-9_-]{1,80}$")


def _clean_template(value: str) -> str:
    """Auswertungs-Vorlage je Aufnahme: leer = keine (nur sichere Schlüssel)."""
    text = (value or "").strip()
    return text if _TEMPLATE_KEY_RE.match(text) else ""


@router.get("")
async def list_sessions(
    request: Request,
    q: str = Query("", max_length=200),
    created_from: str = Query("", max_length=10),
    created_to: str = Query("", max_length=10),
    user: str = Query("", max_length=64),
    sort: str = Query("created_at", max_length=20),
    direction: str = Query("desc", max_length=4),
    tag: str = Query("", max_length=64),
    favorite: bool = Query(False),
    folder: str = Query("", max_length=64),
) -> dict:
    ctx = context(request)
    current = current_user(request)
    # Jeder sieht nur eigene Aufnahmen – auch Admins. Altbetrieb (ohne Konten): alles.
    scope = None if current is None else str(current.get("id") or "")
    sort_key = sort if (sort in repo.SESSION_SORT_COLUMNS or sort == "title") else "created_at"
    folder_id: str | None = None
    root_only = False
    if folder == "root":
        root_only = True
    elif folder:
        folder_id = folder
    sessions = repo.list_sessions(
        ctx.db,
        user_id=scope,
        created_from=_clean_date(created_from),
        created_to=_clean_date(created_to),
        owner=user if scope is None else "",
        # Titel sind versiegelt – SQL-Sortierung nach Titel gibt es nicht mehr.
        sort="created_at" if sort_key == "title" else sort_key,
        direction=direction,
        tag_id=tag,
        favorite=favorite,
        folder_id=folder_id,
        root_only=root_only,
    )
    tags_map = repo.tags_for_entities(
        ctx.db,
        owner_id=scope,
        entity_kind="session",
        entity_ids=[str(item["id"]) for item in sessions],
    )
    for item in sessions:
        item["tags"] = tags_map.get(str(item["id"]), [])
    # Titelsuche läuft auf den bereits autorisierten (eigenen) Zeilen – entschlüsselt
    # im Arbeitsspeicher, nicht per SQL. So bleibt die Suche ohne Klartext-Index.
    needle = (q or "").strip().lower()
    if needle:
        sessions = [
            item for item in sessions if needle in str(item.get("title") or "").lower()
        ]
    if sort_key == "title":
        sessions.sort(
            key=lambda item: str(item.get("title") or "").lower(),
            reverse=str(direction).lower() != "asc",
        )
    return {"sessions": sessions, "admin": is_admin(current)}


async def _ingest_uploaded(
    ctx: Any, session_id: str, destination: Path
) -> None:
    """Roh-Upload versiegeln und einreihen.

    Die (CPU-lastige) Dekodierung passiert **nicht** hier, sondern im
    Hintergrund-Worker (``runner._prepare_tracks``) – so kehrt der Upload-Request
    schnell zurück und der Browser blockiert nicht (Plan 20).
    """
    # Versiegeln im Thread (AES-GCM/IO) – blockiert den Event-Loop nicht.
    await asyncio.to_thread(ctx.storage.seal_in_place, destination)
    relative = ctx.storage.relative(destination)
    repo.add_track(
        ctx.db,
        session_id=session_id,
        role="upload",
        position=0,
        source_path=relative,
        sample_rate=SAMPLE_RATE,
    )
    repo.update_session(
        ctx.db, session_id, status="queued", stage_message="In Warteschlange ...", progress=1
    )
    repo.add_event(ctx.db, session_id, "Upload gespeichert; Verarbeitung läuft im Hintergrund.")


@router.post("", status_code=status.HTTP_201_CREATED)
async def create_session(
    request: Request,
    file: UploadFile = File(...),
    title: str = Form(""),
    language: str = Form(""),
    language_mode: str = Form("single"),
    analyze_template: str = Form(""),
    speakers: int = Form(0),
    stt_options: str = Form(""),
) -> dict:
    """Datei-Upload: validieren, dekodieren (16 kHz mono) und Pipeline starten."""
    ctx = context(request)
    settings = ctx.settings
    extension, display_name = validate_upload_name(file.filename or "", settings)
    fallback_title = Path(display_name).stem[:120] or "Upload"
    # Erweiterte STT-Vorgabe (Debug/Test) nur für Admins; sonst bleibt es bei "auto".
    stt_clean = parse_overrides(stt_options) if stt_overrides_allowed(request) else {}
    session = repo.create_session(
        ctx.db,
        title=(title or "").strip()[:200] or fallback_title,
        status="uploaded",
        source="upload",
        language=normalize_language(language),
        language_mode=language_mode,
        original_filename=display_name,
        speaker_count=_clamp_speakers(speakers),
        stt_options=json.dumps(stt_clean, ensure_ascii=False) if stt_clean else "",
        analyze_template=_clean_template(analyze_template),
        user_id=session_owner_id(request),
    )
    session_id = session["id"]
    destination = ctx.storage.upload_path(session_id, extension)
    try:
        await store_upload(file, destination, extension=extension, settings=settings)
        await _ingest_uploaded(ctx, session_id, destination)
    except HTTPException:
        repo.delete_session(ctx.db, session_id)
        ctx.storage.delete_session(session_id)
        raise
    except (DecodeError, ValueError) as exc:
        repo.delete_session(ctx.db, session_id)
        ctx.storage.delete_session(session_id)
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    ctx.runner.start(session_id)
    detail = session_detail(request, session_id)
    record_activity(
        request,
        kind="upload",
        entity_kind="session",
        entity_id=session_id,
        details={
            "title": str(detail.get("title") or ""),
            "filename": display_name,
            "duration_ms": int(detail.get("duration_ms") or 0),
            "source": "upload",
        },
    )
    return detail


@router.get("/{session_id}")
async def get_session(request: Request, session_id: str) -> dict:
    _require_session(request, session_id)
    return session_detail(request, session_id)


@router.patch("/{session_id}")
async def patch_session(request: Request, session_id: str, payload: SessionPatch) -> dict:
    session = _require_session(request, session_id)
    fields: dict[str, Any] = {}
    if payload.title is not None:
        fields["title"] = payload.title.strip()
        # Eigener Titel gesetzt -> einen offenen KI-Titelvorschlag verwerfen.
        fields["suggested_title"] = ""
    if payload.favorite is not None:
        fields["favorite"] = int(payload.favorite)
    if payload.notes is not None:
        fields["notes"] = payload.notes
    if payload.active_variant is not None:
        # Nur umschalten, wenn diese Variante auch tatsächlich vorliegt.
        if not _variant_exists(context(request).db, session_id, payload.active_variant):
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail="Diese Sprecher-Variante ist noch nicht berechnet.",
            )
        fields["active_variant"] = payload.active_variant
    if fields:
        repo.update_session(context(request).db, session_id, **fields)
    if "title" in fields and fields["title"] != str(session.get("title") or ""):
        record_activity(
            request,
            kind="rename",
            entity_kind="session",
            entity_id=session_id,
            details={"before": str(session.get("title") or ""), "after": fields["title"]},
        )
    return session_detail(request, session_id)


@router.post("/{session_id}/title-suggestion/accept")
async def accept_title_suggestion(request: Request, session_id: str) -> dict:
    """Vorgeschlagenen KI-Titel übernehmen (setzt ihn als Titel)."""
    session = _require_session(request, session_id)
    suggested = str(session.get("suggested_title") or "").strip()
    ctx = context(request)
    if suggested:
        repo.update_session(ctx.db, session_id, title=suggested, suggested_title="")
        record_activity(
            request,
            kind="rename",
            entity_kind="session",
            entity_id=session_id,
            details={"before": str(session.get("title") or ""), "after": suggested, "source": "ai"},
        )
    else:
        repo.update_session(ctx.db, session_id, suggested_title="")
    return session_detail(request, session_id)


@router.post("/{session_id}/title-suggestion/reject")
async def reject_title_suggestion(request: Request, session_id: str) -> dict:
    """Vorgeschlagenen KI-Titel ablehnen (verwerfen)."""
    _require_session(request, session_id)
    repo.update_session(context(request).db, session_id, suggested_title="")
    return session_detail(request, session_id)


@router.delete("/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(request: Request, session_id: str) -> Response:
    _require_session(request, session_id)
    ctx = context(request)
    repo.delete_session(ctx.db, session_id)
    ctx.storage.delete_session(session_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/{session_id}/cancel", status_code=status.HTTP_202_ACCEPTED)
async def cancel_session(request: Request, session_id: str) -> dict:
    """Laufende (Neu-)Verarbeitung der eigenen Aufnahme abbrechen.

    Nutzer dürfen ihre eigene, gerade laufende Verarbeitung stoppen – die
    Aufnahme bleibt erhalten, der Auftrag wird als abgebrochen markiert.
    """
    session = _require_session(request, session_id)
    ctx = context(request)
    if str(session.get("status")) not in ACTIVE_STATUSES:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="Diese Aufnahme wird gerade nicht verarbeitet.",
        )
    await ctx.runner.cancel(session_id)
    record_activity(
        request,
        kind="pipeline_cancelled",
        entity_kind="session",
        entity_id=session_id,
    )
    return session_detail(request, session_id)


@router.post("/{session_id}/reprocess", status_code=status.HTTP_202_ACCEPTED)
async def reprocess(
    request: Request, session_id: str, payload: ReprocessRequest | None = None
) -> dict:
    session = _require_session(request, session_id)
    ctx = context(request)
    if session["status"] in ACTIVE_STATUSES:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Session wird bereits verarbeitet.")
    processed_language = str(session.get("processed_language") or "")
    processed_speakers = int(session.get("processed_speaker_count") or 0)
    processed_mode = str(session.get("processed_language_mode") or "")
    processed_stt = str(session.get("processed_stt_options") or "")
    new_language: str | None = None
    new_speakers: int | None = None
    new_mode: str | None = None
    new_stt: str | None = None
    if payload is not None and payload.stt is not None and stt_overrides_allowed(request):
        cleaned = parse_overrides(payload.stt)
        new_stt = json.dumps(cleaned, ensure_ascii=False) if cleaned else ""
        repo.update_session(ctx.db, session_id, stt_options=new_stt)
        repo.add_event(
            ctx.db,
            session_id,
            f"Transkription geändert: {describe_stt(resolve_options(ctx.settings, new_stt))}.",
        )
    if payload is not None and payload.speakers is not None:
        new_speakers = _clamp_speakers(payload.speakers)
        repo.update_session(ctx.db, session_id, speaker_count=new_speakers)
        repo.add_event(
            ctx.db,
            session_id,
            "Sprecher-Vorgabe geändert: "
            + ("automatisch." if new_speakers == 0 else f"{new_speakers} Sprecher."),
        )
    if payload is not None and payload.language is not None:
        new_language = normalize_language(payload.language)
        repo.update_session(ctx.db, session_id, language=new_language)
        repo.add_event(
            ctx.db,
            session_id,
            "Sprache geändert: "
            + (label(new_language) if new_language else "automatisch erkennen")
            + ".",
        )
    if payload is not None and payload.language_mode is not None:
        new_mode = "multi" if payload.language_mode == "multi" else "single"
        # Eine feste Sprache ist immer einsprachig.
        if new_language:
            new_mode = "single"
        elif new_mode == "multi" and new_language is None:
            # Mehrsprachig ist immer automatisch: eine feste Sprache wird gelöst.
            repo.update_session(ctx.db, session_id, language="")
            new_language = ""
        repo.update_session(ctx.db, session_id, language_mode=new_mode)
        repo.add_event(
            ctx.db,
            session_id,
            "Sprach-Erkennung: "
            + ("mehrsprachig (je Abschnitt)." if new_mode == "multi" else "einsprachig (automatisch)."),
        )
    elif new_language:
        # Feste Sprache -> Einsprach-Modus.
        new_mode = "single"
        repo.update_session(ctx.db, session_id, language_mode="single")

    has_transcript = _variant_exists(ctx.db, session_id, "fast") or _variant_exists(
        ctx.db, session_id, "word"
    )
    # Sprachwechsel/Moduswechsel erfordern eine neue Transkription (STT). Ist nur
    # die Sprecherzahl betroffen, reicht die schnelle Neuberechnung ohne STT.
    language_changed = new_language is not None and new_language != processed_language
    mode_changed = new_mode is not None and new_mode != (processed_mode or "single")
    stt_changed = new_stt is not None and new_stt != processed_stt
    full_run = (not has_transcript) or language_changed or mode_changed or stt_changed

    if full_run:
        # Bei Sprachwechsel ist der alte Text in der falschen Sprache -> verwerfen.
        if language_changed:
            repo.delete_segments(ctx.db, session_id)
        repo.update_session(
            ctx.db,
            session_id,
            status="queued",
            stage_message="Erneute Verarbeitung eingeplant ...",
            error="",
            progress=1,
        )
        ctx.runner.start(session_id)
    else:
        hint = new_speakers if new_speakers is not None else processed_speakers
        repo.update_session(
            ctx.db,
            session_id,
            status="queued",
            stage_message="Sprecher werden neu berechnet ...",
            error="",
            progress=1,
        )
        ctx.runner.start_speakers_only(session_id, speaker_hint=hint)
    return session_detail(request, session_id)


@router.post("/{session_id}/rediarize", status_code=status.HTTP_202_ACCEPTED)
async def rediarize(
    request: Request, session_id: str, payload: RediarizeRequest | None = None
) -> dict:
    """Sprecher neu berechnen – ohne das Transkript neu zu transkribieren.

    ``word_alignment=true`` erzwingt einmalig die wort-genaue Variante (mit
    Wort-Zeitstempeln); das bisherige Ergebnis bleibt erhalten und umschaltbar.
    """
    session = _require_session(request, session_id)
    ctx = context(request)
    if session["status"] in ACTIVE_STATUSES:
        raise HTTPException(status.HTTP_409_CONFLICT, detail="Session wird bereits verarbeitet.")
    if not (_variant_exists(ctx.db, session_id, "fast") or _variant_exists(ctx.db, session_id, "word")):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail="Noch kein Transkript vorhanden – bitte zuerst verarbeiten.",
        )
    options = payload or RediarizeRequest()
    hint: int | None = None
    if options.speakers is not None:
        hint = _clamp_speakers(options.speakers)
        repo.update_session(ctx.db, session_id, speaker_count=hint)
        repo.add_event(
            ctx.db,
            session_id,
            "Sprecher-Vorgabe geändert: "
            + ("automatisch." if hint == 0 else f"{hint} Sprecher."),
        )
    repo.update_session(
        ctx.db,
        session_id,
        status="queued",
        stage_message="Sprecher werden neu berechnet ...",
        error="",
        progress=1,
    )
    ctx.runner.start_speakers_only(
        session_id, word_alignment=bool(options.word_alignment), speaker_hint=hint
    )
    return session_detail(request, session_id)


@router.get("/{session_id}/events")
async def get_events(request: Request, session_id: str) -> dict:
    _require_session(request, session_id)
    return {"events": repo.list_events(context(request).db, session_id)}


@router.get("/{session_id}/audio")
async def get_audio(
    request: Request, session_id: str, track: str | None = Query(None)
) -> FileResponse:
    """Audio der Session: Spur-ID oder ``mix`` (Standard, wenn mehrere Spuren existieren).

    Ohne ``track`` bekommt man bei getrennten Aufnahmen (Mikrofon + System) einen
    Mixdown, damit beim Abspielen beide Stimmen hörbar sind.
    """
    _require_session(request, session_id)
    ctx = context(request)
    rows = [
        row
        for row in repo.list_tracks(ctx.db, session_id)
        if row.get("wav_path") and ctx.storage.resolve(row["wav_path"]).is_file()
    ]
    if not rows:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Keine Audiodatei vorhanden.")

    wanted = (track or "").strip()
    if wanted and wanted not in {"mix", "all"}:
        row = next((item for item in rows if item["id"] == wanted), None)
        if row is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Spur nicht gefunden.")
        path = ctx.storage.resolve(row["wav_path"])
    elif len(rows) == 1:
        path = ctx.storage.resolve(rows[0]["wav_path"])
    else:
        path = await asyncio.to_thread(_ensure_mix, ctx.storage, session_id, rows)

    if not path.is_file():
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Audiodatei fehlt.")
    # Verschlüsselte Datei für die Wiedergabe transparent entschlüsseln.
    try:
        plain = await asyncio.to_thread(ctx.storage.plain_path, path)
    except CryptoError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=(
                "Audio kann nicht entschlüsselt werden: fehlt data/keys/master.key "
                "oder passt der Key nicht? Ohne den ursprünglichen Master-Key sind "
                "verschlüsselte Aufnahmen nicht lesbar."
            ),
        ) from exc
    return FileResponse(plain, media_type="audio/wav", filename=f"{session_id}.wav")


@router.get("/{session_id}/export")
async def export(request: Request, session_id: str, format: str = Query("markdown")) -> Response:
    session = _require_session(request, session_id)
    ctx = context(request)
    if format not in FORMATS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail=f"Unbekanntes Format. Erlaubt: {', '.join(sorted(FORMATS))}",
        )
    payload, export_format = export_session(
        format,
        session,
        repo.list_segments(ctx.db, session_id),
        repo.list_clusters(ctx.db, session_id),
        repo.list_analyses(ctx.db, session_id),
    )
    safe_title = re.sub(r"[^A-Za-z0-9._-]+", "_", session.get("title") or "smemo")[:60] or "smemo"
    filename = f"{safe_title}.{export_format.extension}"
    headers = {"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"}
    return Response(content=payload, media_type=export_format.media_type, headers=headers)


@router.patch("/{session_id}/speakers/{cluster_id}")
async def patch_speaker(
    request: Request, session_id: str, cluster_id: str, payload: SpeakerPatch
) -> dict:
    """Sprecher umbenennen – optional Stimme für künftige Aufnahmen merken."""
    session = _require_session(request, session_id)
    ctx = context(request)
    cluster = repo.get_cluster(ctx.db, cluster_id)
    if cluster is None or cluster["session_id"] != session_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Sprecher nicht gefunden.")
    owner = session.get("user_id")
    label = payload.label.strip()
    profile_id = payload.profile_id
    existing_profile = None
    if profile_id is not None:
        if repo.get_owned_profile(ctx.db, profile_id, owner) is None:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Voice-Profil unbekannt.")
    elif cluster.get("profile_id"):
        existing_profile = repo.get_owned_profile(ctx.db, cluster["profile_id"], owner)
        if existing_profile and "profile_id" not in payload.model_fields_set and not payload.remember:
            profile_id = existing_profile["id"]

    if payload.remember and profile_id is None:
        same_name = (
            existing_profile is not None
            and str(existing_profile["name"]).strip().lower() == label.lower()
        )
        if same_name:
            # Schon als Profil gemerkt und gleicher Name -> nichts neu mitteln.
            profile_id = str(existing_profile["id"])
        else:
            vector = None
            sample_seconds = voice_sample_seconds(cluster)
            if cluster.get("embedding_path") and sample_seconds * 1000 >= MIN_VOICE_SAMPLE_MS:
                try:
                    vector = ctx.storage.load_npy(cluster["embedding_path"])
                except (OSError, ValueError, CryptoError):
                    vector = None
            if vector is not None:
                profile = remember_voice(
                    ctx.db,
                    ctx.storage,
                    name=label,
                    vector=vector,
                    sample_seconds=sample_seconds,
                    user_id=session.get("user_id"),
                )
                if profile is not None:
                    profile_id = str(profile["id"])
                    repo.add_event(
                        ctx.db,
                        session_id,
                        f"Stimme als Profil '{label}' gespeichert (gilt für künftige Aufnahmen).",
                    )
            else:
                repo.add_event(
                    ctx.db,
                    session_id,
                    "Stimme konnte nicht gemerkt werden (keine geeignete Sprachprobe).",
                    "warning",
                )

    repo.update_cluster(
        ctx.db,
        cluster_id,
        label=label,
        role=payload.role.strip() if payload.role is not None else None,
        profile_id=profile_id,
    )
    return session_detail(request, session_id)


@router.patch("/{session_id}/segments/{segment_id}")
async def patch_segment(
    request: Request, session_id: str, segment_id: int, payload: SegmentPatch
) -> dict:
    """Ordnet einen einzelnen Abschnitt einer anderen Person zu."""
    _require_session(request, session_id)
    ctx = context(request)
    cluster = repo.get_cluster(ctx.db, payload.cluster_id)
    if cluster is None or cluster["session_id"] != session_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Sprecher nicht gefunden.")
    updated = repo.update_segment_speaker(
        ctx.db,
        session_id=session_id,
        segment_id=segment_id,
        speaker_key=cluster["cluster_key"],
        speaker_label=repo.speaker_label(cluster["label"], cluster["role"]),
    )
    if not updated:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Abschnitt nicht gefunden.")
    return session_detail(request, session_id)


@router.post("/{session_id}/speakers/merge")
async def merge_speakers(request: Request, session_id: str, payload: SpeakerMerge) -> dict:
    """Führt zwei erkannte Sprecher zu einer Person zusammen (gleiche Stimme)."""
    _require_session(request, session_id)
    ctx = context(request)
    source = repo.get_cluster(ctx.db, payload.source_cluster_id)
    target = repo.get_cluster(ctx.db, payload.target_cluster_id)
    if source is None or target is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Sprecher nicht gefunden.")
    if source["session_id"] != session_id or target["session_id"] != session_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Sprecher nicht gefunden.")
    if source["cluster_key"] == target["cluster_key"]:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, detail="Beide Sprecher sind identisch.")

    repo.merge_clusters(
        ctx.db,
        session_id=session_id,
        source_key=source["cluster_key"],
        target_key=target["cluster_key"],
        target_label=repo.speaker_label(target["label"], target["role"]),
    )

    # Embeddings zusammenführen, damit die Person später wiedererkannt wird.
    vectors: list[np.ndarray] = []
    sample_seconds = 0.0
    for candidate in (source, target):
        if not candidate.get("embedding_path"):
            continue
        try:
            vector = ctx.storage.load_npy(candidate["embedding_path"])
        except (OSError, ValueError, CryptoError):
            continue
        if vector is not None:
            vectors.append(vector)
            sample_seconds += voice_sample_seconds(candidate)
    # Eine Korrektur in diesem Gespräch ist keine Freigabe zum Profiltraining.
    merged = combine_embeddings(vectors)
    path = None
    if merged is not None:
        target_path = ctx.storage.cluster_embedding_path(session_id, target["cluster_key"])
        ctx.storage.save_npy(target_path, merged)
        path = ctx.storage.relative(target_path)
    ctx.db.execute(
        "UPDATE speaker_clusters SET embedding_path = ?, voice_sample_ms = ?, "
        "suggested_profile_id = NULL WHERE session_id = ? AND cluster_key = ?",
        (path, round(sample_seconds * 1000) if path else 0, session_id, target["cluster_key"]),
    )

    repo.add_event(
        ctx.db,
        session_id,
        f"Sprecher '{source['label']}' wurde '{target['label']}' zugeordnet.",
    )
    return session_detail(request, session_id)


@router.delete("/{session_id}/speakers/{cluster_id}/suggestion", status_code=status.HTTP_204_NO_CONTENT)
async def dismiss_speaker_suggestion(
    request: Request, session_id: str, cluster_id: str
) -> Response:
    """KI-Vorschlag (Name/Rolle) einer Stimme verwerfen."""
    _require_session(request, session_id)
    ctx = context(request)
    cluster = repo.get_cluster(ctx.db, cluster_id)
    if cluster is None or cluster["session_id"] != session_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Sprecher nicht gefunden.")
    repo.clear_cluster_suggestion(ctx.db, session_id, str(cluster["cluster_key"]))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/{session_id}/speaker-merge-suggestions/{suggestion_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def dismiss_merge_suggestion(
    request: Request, session_id: str, suggestion_id: str
) -> Response:
    """KI-Vorschlag zum Zusammenführen zweier Stimmen verwerfen."""
    _require_session(request, session_id)
    ctx = context(request)
    if not repo.delete_merge_suggestion(ctx.db, session_id, suggestion_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Vorschlag nicht gefunden.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.delete(
    "/{session_id}/segment-suggestions/{suggestion_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def dismiss_segment_suggestion(
    request: Request, session_id: str, suggestion_id: str
) -> Response:
    """KI-Vorschlag zur Umzuordnung eines Abschnitts verwerfen."""
    _require_session(request, session_id)
    ctx = context(request)
    if not repo.delete_segment_suggestion(ctx.db, session_id, suggestion_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Vorschlag nicht gefunden.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


