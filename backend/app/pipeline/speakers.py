"""Sprecher-Zuordnung: Diarization-Turns -> Segmente, Embeddings -> Profile."""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass
from itertools import accumulate
from math import ceil, isfinite

import numpy as np

from ..engines.base import DiarizationTurn, TranscriptSegment
from ..profiles import MIN_VOICE_SAMPLE_MS, normalize_voice

PROFILE_MIN_MARGIN = 0.06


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


def _distinct_turns(turns: list[DiarizationTurn]) -> list[DiarizationTurn]:
    """Vereinigt je Stimme nur tatsächlich zusammenhängende Zeiten, ohne Lücken."""
    valid = (t for t in turns if isfinite(t.start) and isfinite(t.end) and t.end > t.start)
    merged: list[DiarizationTurn] = []
    for turn in sorted(valid, key=lambda t: (t.speaker, t.start)):
        if merged and merged[-1].speaker == turn.speaker and turn.start <= merged[-1].end:
            previous = merged[-1]
            merged[-1] = DiarizationTurn(previous.start, max(previous.end, turn.end), turn.speaker)
        else:
            merged.append(turn)
    return sorted(merged, key=lambda t: t.start)


def assign_speakers(
    segments: list[TranscriptSegment],
    turns: list[DiarizationTurn],
    *,
    fallback: str = "S1",
    pad: float = 0.12,
) -> list[AssignedSegment]:
    """Summiert die Sprechzeit je Stimme und gewichtet das Segmentende leicht höher."""
    merged = _distinct_turns(turns)
    if not merged:
        return [AssignedSegment(segment=segment, speaker=fallback) for segment in segments]

    # Auch bei überlappenden Turns nur bereits vollständig beendete Bereiche überspringen.
    latest_ends = list(accumulate((turn.end for turn in merged), max))
    assignments: list[AssignedSegment] = []
    for segment in segments:
        margin = min(max(0.0, pad), max(0.0, segment.end - segment.start) / 4)
        start = segment.start + margin
        end = segment.end - margin
        scores: dict[str, float] = {}
        for index in range(bisect_right(latest_ends, start), len(merged)):
            turn = merged[index]
            if turn.start >= end:
                break
            overlap = _overlap(start, end, turn.start, turn.end)
            if overlap > 0:
                bonus = 0.15 * (end - start) if turn.end >= end else 0.0
                scores[turn.speaker] = scores.get(turn.speaker, 0.0) + overlap + bonus
        if scores:
            speaker = max(scores, key=scores.__getitem__)
        else:
            # Abstand der Zeitintervalle statt Abstand der Mittelpunkte.
            speaker = min(
                merged,
                key=lambda t: max(0.0, t.start - segment.end, segment.start - t.end),
            ).speaker
        assignments.append(AssignedSegment(segment=segment, speaker=speaker))
    return assignments


def _nearest_speaker(segment: TranscriptSegment, turns: list[DiarizationTurn]) -> str:
    """Sprecher mit dem geringsten Zeitabstand (Fallback ohne Overlap)."""
    return min(
        turns,
        key=lambda t: max(0.0, t.start - segment.end, segment.start - t.end),
    ).speaker


def assign_segments_by_words(
    segments: list[TranscriptSegment],
    turns: list[DiarizationTurn],
    *,
    fallback: str = "S1",
    pad: float = 0.12,
) -> list[AssignedSegment]:
    """Wort-genaue Zuordnung: jedes Wort -> Turn mit größtem Overlap.

    Innerhalb eines Whisper-Segments werden aufeinanderfolgende Wörter mit
    gleichem Sprecher zu einem neuen (feineren) Abschnitt gebündelt; bei einem
    Sprecherwechsel entsteht eine neue Zeile. Segmente **ohne** Wort-Zeitstempel
    (z. B. Mock-Engine oder Live-Vorschau) werden wie mit
    :func:`assign_speakers` behandelt. Ohne Turns bekommt alles ``fallback``.
    """
    merged = _distinct_turns(turns)
    if not merged:
        return [AssignedSegment(segment=segment, speaker=fallback) for segment in segments]

    latest_ends = list(accumulate((turn.end for turn in merged), max))

    def word_speaker(start: float, end: float) -> str:
        scores: dict[str, float] = {}
        for index in range(bisect_right(latest_ends, start), len(merged)):
            turn = merged[index]
            if turn.start >= end:
                break
            overlap = _overlap(start, end, turn.start, turn.end)
            if overlap > 0:
                scores[turn.speaker] = scores.get(turn.speaker, 0.0) + overlap
        if scores:
            return max(scores, key=scores.__getitem__)
        return _nearest_speaker(TranscriptSegment(start, end, ""), merged)

    assignments: list[AssignedSegment] = []
    for segment in segments:
        if not segment.words:
            assignments.extend(assign_speakers([segment], turns, fallback=fallback, pad=pad))
            continue
        run_speaker: str | None = None
        run_start = 0.0
        run_end = 0.0
        run_words: list[str] = []

        def flush() -> None:
            if run_speaker is not None and run_words and run_end > run_start:
                assignments.append(
                    AssignedSegment(
                        segment=TranscriptSegment(
                            run_start, run_end, " ".join(run_words), language=segment.language
                        ),
                        speaker=run_speaker,
                    )
                )

        for word in segment.words:
            speaker = word_speaker(word.start, word.end)
            if run_speaker is not None and speaker != run_speaker:
                flush()
                run_words = []
            if not run_words:
                run_start = word.start
            run_speaker = speaker
            run_end = word.end
            run_words.append(word.text)
        flush()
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
    turns: list[DiarizationTurn] | None = None,
) -> dict[str, np.ndarray]:
    """Sammelt je Stimme die längsten Abschnitte ohne gleichzeitig sprechende Personen."""
    if sample_rate <= 0 or not assignments or not samples.size or not isfinite(max_seconds) or max_seconds <= 0:
        return {}
    if turns is None:
        turns = [
            DiarizationTurn(item.segment.start, item.segment.end, item.speaker)
            for item in assignments
        ]

    # Auch Stimmen ohne Textzuordnung schließen überlappende Bereiche aus.
    intervals: dict[str, list[tuple[int, int]]] = {item.speaker: [] for item in assignments}
    events = []
    for turn in _distinct_turns(turns):
        events.append((turn.start, True, turn.speaker))
        events.append((turn.end, False, turn.speaker))
    active: set[str] = set()
    previous = 0.0
    minimum = ceil(0.4 * sample_rate)
    duration = samples.size / sample_rate
    budget = samples.size if max_seconds >= duration else int(max_seconds * sample_rate)
    for timestamp, entering, speaker in sorted(events):
        if len(active) == 1 and timestamp > previous:
            only = next(iter(active))
            start = ceil(max(0.0, min(previous, duration)) * sample_rate)
            end = samples.size if timestamp >= duration else int(max(0.0, timestamp) * sample_rate)
            if only in intervals and end - start >= minimum:
                intervals[only].append((start, end))
        if entering:
            active.add(speaker)
        else:
            active.remove(speaker)
        previous = timestamp

    audio_by_speaker: dict[str, np.ndarray] = {}
    for speaker, ranges in intervals.items():
        remaining = budget
        chunks: list[np.ndarray] = []
        for start, end in sorted(ranges, key=lambda pair: pair[1] - pair[0], reverse=True):
            if remaining <= 0:
                break
            chunk = samples[start:min(end, start + remaining)]
            chunks.append(chunk)
            remaining -= chunk.size
        if chunks:
            audio_by_speaker[speaker] = np.concatenate(chunks)
    return audio_by_speaker


def cosine_similarity(left: np.ndarray, right: np.ndarray) -> float:
    left = normalize_voice(left)
    right = normalize_voice(right)
    if left is None or right is None or left.size != right.size:
        return 0.0
    return float(np.dot(left, right))


def best_profile_match(
    embedding: np.ndarray,
    profiles: list[dict],
    threshold: float,
    *,
    sample_ms: int | None = None,
    include_suggestions: bool = False,
) -> dict | None:
    """Prüft auch den Abstand zum Zweiten, selbst knapp unter der Schwelle."""
    voice = normalize_voice(embedding)
    if voice is None or not isfinite(threshold):
        return None
    ranked = []
    for profile in profiles:
        candidate = normalize_voice(profile["embedding"])
        if candidate is None or candidate.size != voice.size:
            continue
        ranked.append((float(np.dot(voice, candidate)), profile))
    ranked.sort(key=lambda entry: entry[0], reverse=True)
    if not ranked or ranked[0][0] < threshold:
        return None
    score, best = ranked[0]
    margin = score - ranked[1][0] if len(ranked) > 1 else float("inf")
    if margin <= 1e-6:  # Bei Gleichstand keinen beliebigen Namen vorschlagen.
        return None
    short = sample_ms is not None and sample_ms < MIN_VOICE_SAMPLE_MS
    suggestion = short or margin < PROFILE_MIN_MARGIN
    if suggestion and not include_suggestions:
        return None
    return {"id": best["id"], "name": best["name"], "score": score, "suggestion": suggestion}
