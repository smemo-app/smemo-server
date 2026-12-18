"""Sprecher-Zuordnung: Diarization-Turns -> Segmente, Embeddings -> Profile."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from ..engines.base import DiarizationTurn, TranscriptSegment

OWNER_ROLE_LABEL = "microphone"


def _overlap(start_a: float, end_a: float, start_b: float, end_b: float) -> float:
    return max(0.0, min(end_a, end_b) - max(start_a, start_b))


@dataclass(slots=True)
class AssignedSegment:
    segment: TranscriptSegment
    speaker: str


def merge_turns(turns: list[DiarizationTurn], max_gap: float = 0.35) -> list[DiarizationTurn]:
    """Fasst gleichnamige, direkt aufeinanderfolgende Turns zusammen."""
    merged: list[DiarizationTurn] = []
    for turn in sorted(turns, key=lambda item: item.start):
        if merged and merged[-1].speaker == turn.speaker and turn.start - merged[-1].end <= max_gap:
            merged[-1] = DiarizationTurn(merged[-1].start, max(merged[-1].end, turn.end), turn.speaker)
        else:
            merged.append(DiarizationTurn(turn.start, turn.end, turn.speaker))
    return merged


def assign_speakers(
    segments: list[TranscriptSegment],
    turns: list[DiarizationTurn],
    *,
    fallback: str = "S1",
    pad: float = 0.12,
) -> list[AssignedSegment]:
    """Ordnet jedem Transkript-Segment den passenden Sprecher zu.

    Verbesserte Heuristik gegen Überlappungs-Artefakte:

    * Segment-Ränder werden um ``pad`` Sekunden gestutzt (Whisper hängt oft etwas
      Stille/Übergang an), damit kurze Fremdwörter am Rand nicht übergewichtet werden.
    * Bewertet wird der **Anteil** des Turns am Segment (nicht die absolute Dauer) –
      dadurch gewinnt der tatsächlich dominante Sprecher.
    * Deckt ein Turn das **Segment-Ende** ab (die zuletzt gesprochenen Wörter),
      erhält er einen kleinen Bonus – so wird das übliche „letzte Wörter gehören dem
      Nächsten“ korrekt zugeordnet.
    """
    if not turns:
        return [AssignedSegment(segment=segment, speaker=fallback) for segment in segments]

    merged = merge_turns(turns)
    assignments: list[AssignedSegment] = []
    for segment in segments:
        start = segment.start + pad
        end = max(start + 0.001, segment.end - pad)
        span = end - start
        best_speaker = fallback
        best_score = 0.0
        for turn in merged:
            overlap = _overlap(start, end, turn.start, turn.end)
            if overlap <= 0.0:
                continue
            score = overlap / span
            if turn.start <= end <= turn.end:
                score += 0.15
            if score > best_score:
                best_score = score
                best_speaker = turn.speaker
        if best_score <= 0.0:
            # Kein Overlap (z. B. Segment über eine Lücke): nächster Turn nach Mittelpunkt.
            center = (segment.start + segment.end) / 2
            best_speaker = min(
                merged,
                key=lambda turn: abs(((turn.start + turn.end) / 2) - center),
            ).speaker
        assignments.append(AssignedSegment(segment=segment, speaker=best_speaker))
    return assignments


def assignment_stats(assignments: list[AssignedSegment]) -> dict[str, dict[str, int]]:
    """Anzahl Segmente und Gesamtdauer je Sprecher (für die Cluster-Tabelle)."""
    stats: dict[str, dict[str, int]] = {}
    for assignment in assignments:
        entry = stats.setdefault(assignment.speaker, {"count": 0, "duration_ms": 0})
        entry["count"] += 1
        entry["duration_ms"] += int(
            max(0.0, assignment.segment.end - assignment.segment.start) * 1000
        )
    return stats


def ordered_speakers(assignments: list[AssignedSegment]) -> list[str]:
    """Sprecher in Reihenfolge des ersten Auftretens."""
    seen: list[str] = []
    for assignment in assignments:
        if assignment.speaker not in seen:
            seen.append(assignment.speaker)
    return seen


def collect_cluster_audio(
    assignments: list[AssignedSegment],
    samples: np.ndarray,
    sample_rate: int,
    *,
    max_seconds: float = 18.0,
) -> dict[str, np.ndarray]:
    """Sammelt je Sprecher die längsten Segmente als Audio (max. ``max_seconds``)."""
    by_speaker: dict[str, list[AssignedSegment]] = {}
    for assignment in assignments:
        by_speaker.setdefault(assignment.speaker, []).append(assignment)

    audio_by_speaker: dict[str, np.ndarray] = {}
    for speaker, items in by_speaker.items():
        chunks: list[np.ndarray] = []
        collected = 0.0
        for item in sorted(
            items,
            key=lambda entry: entry.segment.end - entry.segment.start,
            reverse=True,
        ):
            start = max(0, int(item.segment.start * sample_rate))
            end = min(samples.size, int(item.segment.end * sample_rate))
            if end - start < int(0.4 * sample_rate):
                continue
            duration = (end - start) / sample_rate
            if collected + duration > max_seconds and chunks:
                break
            chunks.append(samples[start:end])
            collected += duration
            if collected >= max_seconds:
                break
        if chunks:
            audio_by_speaker[speaker] = np.concatenate(chunks)
    return audio_by_speaker


def cosine_similarity(left: np.ndarray, right: np.ndarray) -> float:
    left = np.asarray(left, dtype=np.float32).ravel()
    right = np.asarray(right, dtype=np.float32).ravel()
    if left.size == 0 or right.size != left.size:
        return 0.0
    denominator = float(np.linalg.norm(left) * np.linalg.norm(right))
    if denominator == 0.0:
        return 0.0
    return float(np.dot(left, right) / denominator)


def best_profile_match(
    embedding: np.ndarray,
    profiles: list[dict],
    threshold: float,
) -> dict | None:
    """Findet das ähnlichste Voice-Profil über der Schwelle."""
    best: dict | None = None
    for profile in profiles:
        score = cosine_similarity(embedding, profile["embedding"])
        if score < threshold:
            continue
        if best is None or score > best["score"]:
            best = {"id": profile["id"], "name": profile["name"], "score": score}
    return best
