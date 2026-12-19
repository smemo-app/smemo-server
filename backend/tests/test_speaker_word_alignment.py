"""Tests für die wort-genaue Sprecherzuordnung (assign_segments_by_words)."""

from __future__ import annotations

from app.engines.base import DiarizationTurn, TranscriptSegment, Word
from app.pipeline.speakers import assign_segments_by_words


def _seg(start: float, end: float, text: str, words: list[tuple[float, float, str]]):
    return TranscriptSegment(
        start, end, text, [Word(s, e, t) for s, e, t in words]
    )


def test_splits_segment_at_speaker_change() -> None:
    turns = [
        DiarizationTurn(0.0, 4.0, "S1"),
        DiarizationTurn(4.0, 8.0, "S2"),
    ]
    segment = _seg(
        0.0,
        8.0,
        "hallo welt wie geht",
        [(0.0, 2.0, "hallo"), (2.0, 3.9, "welt"), (4.1, 6.0, "wie"), (6.0, 8.0, "geht")],
    )
    assignments = assign_segments_by_words([segment], turns)
    assert [a.speaker for a in assignments] == ["S1", "S2"]
    assert [a.segment.text for a in assignments] == ["hallo welt", "wie geht"]
    assert assignments[0].segment.start == 0.0
    assert assignments[0].segment.end == 3.9
    assert assignments[1].segment.start == 4.1


def test_without_words_falls_back_to_assign_speakers() -> None:
    turns = [
        DiarizationTurn(0.0, 4.0, "S1"),
        DiarizationTurn(4.0, 8.0, "S2"),
    ]
    segment = TranscriptSegment(0.0, 8.0, "kein wortstempel")
    assignments = assign_segments_by_words([segment], turns)
    assert len(assignments) == 1
    assert assignments[0].segment is segment


def test_without_turns_uses_fallback() -> None:
    segment = _seg(0.0, 1.0, "hi", [(0.0, 1.0, "hi")])
    assignments = assign_segments_by_words([segment], [], fallback="S9")
    assert len(assignments) == 1
    assert assignments[0].speaker == "S9"


def test_word_without_overlap_goes_to_nearest_turn() -> None:
    turns = [DiarizationTurn(0.0, 1.0, "S1"), DiarizationTurn(5.0, 6.0, "S2")]
    segment = _seg(3.0, 3.5, "hier", [(3.0, 3.5, "hier")])
    assignments = assign_segments_by_words([segment], turns)
    assert assignments[0].speaker == "S2"
