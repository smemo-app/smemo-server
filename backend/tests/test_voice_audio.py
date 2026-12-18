"""Zeitgrenzen und eindeutige Sprachproben für Stimmprofile."""

import numpy as np

from app.engines.base import DiarizationTurn as Turn
from app.engines.base import TranscriptSegment
from app.pipeline.speakers import AssignedSegment, assign_speakers, collect_cluster_audio


def _assignment(start, end, speaker="A"):
    return AssignedSegment(TranscriptSegment(start, end, "Text"), speaker)


def test_voice_uses_only_actual_solo_turns_including_untranscribed_competitors():
    samples = np.arange(100)
    turns = [
        Turn(6, 9, "A"), Turn(1, 4, "A"), Turn(2, 5, "A"),
        Turn(3, 4, "B"), Turn(7, 8, "B"), Turn(7, 8, "C"),
    ]
    audio = collect_cluster_audio([_assignment(0, 10)], samples, 10, turns=turns)
    assert set(audio) == {"A"}
    np.testing.assert_array_equal(audio["A"], np.r_[10:30, 40:50, 60:70, 80:90])


def test_no_fallback_to_mixed_audio_when_turns_have_no_clean_sample():
    assignments = [_assignment(0, 2), _assignment(0, 2, "B")]
    samples = np.arange(20)
    turns = [Turn(0, 2, "A"), Turn(0.3, 1.7, "B")]
    assert collect_cluster_audio(assignments, samples, 10, turns=turns) == {}
    assert collect_cluster_audio(assignments, samples, 10, turns=[]) == {}


def test_clips_to_recording_and_keeps_touching_speakers_separate():
    samples = np.arange(20)
    turns = [Turn(-1, 1, "A"), Turn(1, 3, "B"), Turn(2, 1, "C"), Turn(float("nan"), 1, "C")]
    assignments = [_assignment(0, 1), _assignment(1, 2, "B")]
    audio = collect_cluster_audio(assignments, samples, 10, turns=turns)
    np.testing.assert_array_equal(audio["A"], samples[:10])
    np.testing.assert_array_equal(audio["B"], samples[10:])


def test_exact_sample_budget_even_for_long_first_turn_and_silent_mock_audio():
    samples = np.zeros(300)
    audio = collect_cluster_audio([_assignment(0, 30)], samples, 10, turns=[Turn(0, 30, "A")])
    assert audio["A"].size == 180


def test_transcript_fallback_deduplicates_and_fills_remaining_budget():
    samples = np.arange(100)
    assignments = [_assignment(0, 3), _assignment(1, 4), _assignment(6, 9)]
    audio = collect_cluster_audio(assignments, samples, 10, max_seconds=5)
    np.testing.assert_array_equal(audio["A"], np.r_[0:40, 60:70])


def test_assignment_sums_disjoint_turns_without_counting_duplicates():
    segment = TranscriptSegment(0, 10, "Text")
    turns = [Turn(0, 3, "A"), Turn(3, 7, "B"), Turn(3, 7, "B"), Turn(7, 10, "A")]
    assert assign_speakers([segment], turns)[0].speaker == "A"


def test_short_interjection_stays_inside_its_actual_window():
    segment = TranscriptSegment(0, 0.08, "Ja")
    turns = [Turn(0, 0.08, "A"), Turn(0.08, 2, "B")]
    assert assign_speakers([segment], turns)[0].speaker == "A"


def test_gap_uses_nearest_turn_boundary_instead_of_midpoint():
    segment = TranscriptSegment(50.1, 50.3, "Hm")
    turns = [Turn(0, 50, "A"), Turn(51, 52, "B")]
    assert assign_speakers([segment], turns)[0].speaker == "A"
