"""Sprecher-Zuordnung und Profil-Matching (reine Funktionen)."""

from __future__ import annotations

import numpy as np
import pytest

from app.engines.base import DiarizationTurn, TranscriptSegment
from app.pipeline.speakers import (
    assign_speakers,
    assignment_stats,
    best_profile_match,
    collect_cluster_audio,
    cosine_similarity,
    merge_turns,
    ordered_speakers,
)


def test_merge_turns_joins_adjacent_same_speaker() -> None:
    turns = [
        DiarizationTurn(0.0, 2.0, "S1"),
        DiarizationTurn(2.1, 4.0, "S1"),
        DiarizationTurn(4.0, 6.0, "S2"),
    ]
    merged = merge_turns(turns, max_gap=0.35)
    assert len(merged) == 2
    assert merged[0].end == 4.0


def test_assign_speakers_uses_largest_overlap() -> None:
    turns = [DiarizationTurn(0.0, 5.0, "S1"), DiarizationTurn(5.0, 10.0, "S2")]
    segments = [
        TranscriptSegment(0.5, 2.0, "hallo"),
        TranscriptSegment(4.5, 7.0, "servus"),
    ]
    assignments = assign_speakers(segments, turns)
    assert [item.speaker for item in assignments] == ["S1", "S2"]


def test_assign_speakers_without_turns_falls_back() -> None:
    segments = [TranscriptSegment(0.0, 1.0, "text")]
    assignments = assign_speakers(segments, [], fallback="S9")
    assert assignments[0].speaker == "S9"


def test_assign_speakers_boundary_prefers_dominant_speaker() -> None:
    """Segment startet in A, endet in B -> B (dominant + Ende) gewinnt."""
    turns = [DiarizationTurn(0.0, 1.0, "A"), DiarizationTurn(1.0, 4.0, "B")]
    segments = [TranscriptSegment(0.8, 2.5, "ja genau das denke ich auch")]
    assignments = assign_speakers(segments, turns)
    assert assignments[0].speaker == "B"


def test_assign_speakers_long_turn_wins_over_short_end_bleed() -> None:
    """Ein langer A-Anteil mit kurzem B-Ausklang am Ende bleibt A."""
    turns = [DiarizationTurn(0.0, 4.0, "A"), DiarizationTurn(4.0, 4.4, "B")]
    segments = [TranscriptSegment(0.0, 4.3, "das war eine längere Aussage")]
    assignments = assign_speakers(segments, turns)
    assert assignments[0].speaker == "A"


def test_assignment_stats_and_order() -> None:
    turns = [DiarizationTurn(0.0, 2.0, "S2"), DiarizationTurn(2.0, 4.0, "S1")]
    segments = [TranscriptSegment(0.0, 2.0, "a"), TranscriptSegment(2.0, 4.0, "b")]
    assignments = assign_speakers(segments, turns)
    assert ordered_speakers(assignments) == ["S2", "S1"]
    stats = assignment_stats(assignments)
    assert stats["S1"]["count"] == 1
    assert stats["S2"]["duration_ms"] == 2000


def test_collect_cluster_audio_respects_limit() -> None:
    sample_rate = 1000
    samples = np.zeros(sample_rate * 10, dtype=np.float32)
    assignments = assign_speakers(
        [TranscriptSegment(0.0, 6.0, "a"), TranscriptSegment(6.0, 9.0, "b")],
        [DiarizationTurn(0.0, 10.0, "S1")],
    )
    audio = collect_cluster_audio(assignments, samples, sample_rate, max_seconds=5.0)
    assert audio["S1"].size <= sample_rate * 6


def test_cosine_and_profile_match() -> None:
    left = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    right = np.array([1.0, 0.0, 0.0], dtype=np.float32)
    assert cosine_similarity(left, right) == pytest.approx(1.0)
    profiles = [
        {"id": "p1", "name": "Alex", "embedding": np.array([0.0, 1.0, 0.0], dtype=np.float32)},
        {"id": "p2", "name": "Sam", "embedding": np.array([0.9, 0.1, 0.0], dtype=np.float32)},
    ]
    match = best_profile_match(left, profiles, threshold=0.8)
    assert match is not None
    assert match["id"] == "p2"
    assert best_profile_match(left, profiles, threshold=0.999) is None
