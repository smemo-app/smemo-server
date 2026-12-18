"""Voice-Profile: Anlegen (Upload), Auflisten, Löschen, aus Sprecher-Cluster übernehmen."""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, File, Form, HTTPException, Request, Response, UploadFile, status
from pydantic import BaseModel, Field

from .. import repository as repo
from ..audio import SAMPLE_RATE, decode_to_wav16k, load_mono_16k
from ..audio.decode import DecodeError
from ..crypto import CryptoError
from ..profiles import MIN_VOICE_SAMPLE_MS, normalize_voice, voice_sample_seconds
from ..security import store_upload, validate_upload_name
from .deps import context, current_user
from .routes_sessions import _require_session

router = APIRouter(prefix="/api", tags=["profiles"])


class EnrollRequest(BaseModel):
    name: str = Field(min_length=1, max_length=80)


def _profile_scope(request: Request) -> str | None:
    """Benutzer-ID für Profil-Queries (``None`` = Altbetrieb ohne Konten).

    Jeder sieht nur eigene Profile – auch Admins.
    """
    user = current_user(request)
    if user is None:
        return None
    return str(user.get("id") or "")


def _public_profile(row: dict) -> dict:
    return {
        "id": row["id"],
        "name": row["name"],
        "sample_seconds": row.get("sample_seconds") or 0,
        "created_at": row.get("created_at"),
        "has_embedding": bool(row.get("embedding_path")),
    }


@router.get("/profiles")
async def list_profiles(request: Request) -> dict:
    rows = repo.list_profiles(context(request).db, user_id=_profile_scope(request))
    return {"profiles": [_public_profile(row) for row in rows]}


@router.post("/profiles", status_code=status.HTTP_201_CREATED)
async def create_profile(
    request: Request,
    name: str = Form(..., min_length=1),
    file: UploadFile = File(...),
) -> dict:
    """Voice-Enrollment aus einer Audiodatei (3–20 s Sprache empfohlen)."""
    ctx = context(request)
    settings = ctx.settings
    engine_status = ctx.engines.embedding.status()
    if not engine_status.available:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Sprecher-Embeddings nicht verfügbar: {engine_status.detail}",
        )
    extension, _display = validate_upload_name(file.filename or "", settings)
    token = repo.new_id()
    raw = ctx.storage.tmp_dir / f"profile_{token}.{extension}"
    wav = ctx.storage.tmp_dir / f"profile_{token}.wav"
    try:
        await store_upload(file, raw, extension=extension, settings=settings)
        try:
            await asyncio.to_thread(decode_to_wav16k, raw, wav, settings)
        except DecodeError as exc:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
        samples = await asyncio.to_thread(load_mono_16k, wav)
        vector = normalize_voice(await asyncio.to_thread(ctx.engines.embedding.embed, samples, SAMPLE_RATE))
        if vector is None or samples.size * 1000 < MIN_VOICE_SAMPLE_MS * SAMPLE_RATE:
            raise HTTPException(
                status.HTTP_400_BAD_REQUEST,
                detail="Bitte eine deutliche Sprachprobe von mindestens 1,5 Sekunden verwenden.",
            )
        profile_id = repo.new_id()
        target = ctx.storage.profile_path(profile_id)
        ctx.storage.save_npy(target, vector)
        profile = repo.add_profile(
            ctx.db,
            name=name.strip()[:80],
            embedding_path=ctx.storage.relative(target),
            sample_seconds=float(samples.size) / SAMPLE_RATE,
            user_id=_profile_scope(request),
        )
    finally:
        raw.unlink(missing_ok=True)
        wav.unlink(missing_ok=True)
    return _public_profile(profile)


@router.delete("/profiles/{profile_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_profile(request: Request, profile_id: str) -> Response:
    ctx = context(request)
    profile = repo.get_owned_profile(ctx.db, profile_id, _profile_scope(request))
    if profile is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Profil nicht gefunden.")
    repo.delete_profile(ctx.db, profile_id)
    ctx.storage.delete_file(ctx.storage.resolve(profile["embedding_path"]))
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/sessions/{session_id}/speakers/{cluster_id}/enroll", status_code=status.HTTP_201_CREATED)
async def enroll_cluster(
    request: Request, session_id: str, cluster_id: str, payload: EnrollRequest
) -> dict:
    """Übernimmt die Stimme eines erkannten Sprechers als wiederverwendbares Profil."""
    session = _require_session(request, session_id)
    ctx = context(request)
    cluster = repo.get_cluster(ctx.db, cluster_id)
    if cluster is None or cluster["session_id"] != session_id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, detail="Sprecher nicht gefunden.")
    embedding_path = cluster.get("embedding_path")
    if not embedding_path or voice_sample_seconds(cluster) * 1000 < MIN_VOICE_SAMPLE_MS:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST,
            detail="Keine geeignete Sprachprobe von mindestens 1,5 Sekunden vorhanden.",
        )
    try:
        vector = normalize_voice(ctx.storage.load_npy(embedding_path))
    except CryptoError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            detail=(
                "Sprecher-Embedding kann nicht entschlüsselt werden (Master-Key fehlt "
                "oder passt nicht)."
            ),
        ) from exc
    if vector is None:
        raise HTTPException(
            status.HTTP_400_BAD_REQUEST, detail="Sprecher-Embedding ist nicht lesbar."
        )
    profile_id = repo.new_id()
    target = ctx.storage.profile_path(profile_id)
    ctx.storage.save_npy(target, vector)
    profile = repo.add_profile(
        ctx.db,
        name=payload.name.strip()[:80],
        embedding_path=ctx.storage.relative(target),
        sample_seconds=voice_sample_seconds(cluster),
        user_id=session.get("user_id"),
    )
    repo.update_cluster(
        ctx.db, cluster_id, label=payload.name.strip()[:80], profile_id=profile_id
    )
    return _public_profile(profile)
