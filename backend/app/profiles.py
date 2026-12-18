"""Voice-Profile: Stimmen merken (Name -> Embedding) für künftige Aufnahmen."""

from __future__ import annotations

import numpy as np

from . import repository as repo
from .crypto import CryptoError
from .db import Database
from .storage import Storage

MIN_VOICE_SAMPLE_MS = 1500


def normalize_voice(vector: np.ndarray | None) -> np.ndarray | None:
    if vector is None:
        return None
    array = np.asarray(vector, dtype=np.float64).ravel()
    if not array.size or not np.isfinite(array).all():
        return None
    norm = float(np.linalg.norm(array))
    return (array / norm).astype(np.float32) if np.isfinite(norm) and norm > 0 else None


def voice_sample_seconds(cluster: dict) -> float:
    """Die Probe gilt für die gesamte Gruppe, auch bei mehreren Spuren."""
    milliseconds = cluster.get("voice_sample_ms")
    if milliseconds is None:  # Altbestand ohne getrennt gemessene Stimmprobe
        milliseconds = min(18_000, cluster.get("duration_ms") or 0)
    return milliseconds / 1000.0


def remember_voice(
    db: Database,
    storage: Storage,
    *,
    name: str,
    vector: np.ndarray,
    sample_seconds: float = 0.0,
    user_id: str | None = None,
) -> dict | None:
    """Speichert/aktualisiert ein Stimmprofil unter ``name``.

    Existiert bereits ein Profil gleichen Namens (desselben Benutzers), wird das
    Embedding gemittelt – so verbessert jede Korrektur die Wiedererkennung in
    späteren Aufnahmen.
    """
    clean_name = (name or "").strip()[:80]
    normalized = normalize_voice(vector)
    if not clean_name or normalized is None or not np.isfinite(sample_seconds) or sample_seconds < 0:
        return None

    existing = repo.find_profile_by_name(db, clean_name, user_id=user_id)
    merged = normalized
    if existing:
        if not existing.get("embedding_path"):
            return None
        try:
            target = storage.resolve(existing["embedding_path"])
            previous = normalize_voice(storage.load_npy(target))
        except (OSError, ValueError, TypeError, CryptoError):
            return None
        if previous is None or previous.size != normalized.size:
            return None
        # Eine lange Aufnahme darf kürzere bestätigte Proben nicht verdrängen.
        old_seconds = float(existing.get("sample_seconds") or 0.0)
        old_weight = min(54.0, old_seconds or 1.0)
        new_weight = min(18.0, sample_seconds or 1.0)
        merged = normalize_voice(previous * old_weight + normalized * new_weight)
        if merged is None:
            return None
        sample_seconds += old_seconds
    else:
        target = storage.profile_path(repo.new_id())
    storage.save_npy(target, merged)

    if existing:
        repo.update_profile_embedding(
            db,
            existing["id"],
            embedding_path=storage.relative(target),
            sample_seconds=sample_seconds,
        )
        return repo.get_profile(db, existing["id"])
    return repo.add_profile(
        db,
        name=clean_name,
        embedding_path=storage.relative(target),
        sample_seconds=float(sample_seconds),
        user_id=user_id,
    )


__all__ = ["MIN_VOICE_SAMPLE_MS", "normalize_voice", "remember_voice", "voice_sample_seconds"]
