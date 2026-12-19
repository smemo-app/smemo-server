"""Tests für die nicht-blockierende Sprechertrennung (``diarize_async``)."""

from __future__ import annotations

import numpy as np

from app.config import Settings
from app.engines.diar_none import NoDiarization
from app.engines.mock import MockDiarization


def test_mock_diarize_async_returns_future() -> None:
    engine = MockDiarization(turn_seconds=2.0, speakers=2)
    samples = np.zeros(4 * 16_000, dtype=np.float32)
    future = engine.diarize_async(samples, 16_000)
    turns = future.result()
    assert turns
    assert turns[0].speaker == "S1"
    # Das Future ist sofort fertig (kein echter Prozess nötig).
    assert future.done()


def test_no_diarization_async_marks_single_speaker() -> None:
    engine = NoDiarization()
    future = engine.diarize_async(np.zeros(16_000, dtype=np.float32), 16_000)
    turns = future.result()
    assert len(turns) == 1
    assert turns[0].speaker == "S1"


def test_mock_diarize_delegates_to_async() -> None:
    engine = MockDiarization(turn_seconds=1.0, speakers=1)
    samples = np.zeros(3 * 16_000, dtype=np.float32)
    assert engine.diarize(samples, 16_000) == engine.diarize_async(samples, 16_000).result()


def test_settings_multilingual_limit_ms() -> None:
    settings = Settings(language_multilingual_max_minutes=90)
    assert settings.multilingual_limit_ms() == 90 * 60_000
