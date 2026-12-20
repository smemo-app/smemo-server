"""Mock-Engines: lassen die komplette Pipeline ohne Modelle laufen.

Verwendung: Tests (`pytest`), UI-Demos (`SMEMO_MOCK_PIPELINE=true`) und
Entwicklung ohne heruntergeladene Whisper-/sherpa-Modelle.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from pathlib import Path

import numpy as np

from ..audio import read_audio
from .base import DiarizationTurn, EngineStatus, TranscriptSegment


class MockSTT:
    name = "mock"

    def __init__(self, segment_seconds: float = 4.0) -> None:
        self.segment_seconds = max(0.5, segment_seconds)

    def status(self) -> EngineStatus:
        return EngineStatus(self.name, True, "Mock-Transkription (keine Spracherkennung)", "stt")

    def transcribe(
        self,
        wav_path: Path,
        *,
        language: str | None = None,
        on_segment: Callable[[TranscriptSegment], None] | None = None,
        word_timestamps: bool = False,
        on_language: Callable[[str], None] | None = None,
        options: object | None = None,
        thread_divisor: int = 1,
    ) -> list[TranscriptSegment]:
        # Automatischer Modus: die (Mock-)Erkennung liefert Deutsch.
        if not language and on_language is not None:
            on_language("de")
        samples, rate = read_audio(wav_path)
        duration = samples.size / float(max(1, rate))
        segments: list[TranscriptSegment] = []
        index = 0
        start = 0.0
        while start < duration:
            end = min(duration, start + self.segment_seconds)
            if end - start < 0.2:
                break
            segment = TranscriptSegment(
                start=round(start, 3),
                end=round(end, 3),
                text=f"Mock-Segment {index + 1} ({end - start:.1f}s).",
            )
            segments.append(segment)
            if on_segment is not None:
                on_segment(segment)
            index += 1
            start = end
        return segments

    def detect_languages(self, wav_path: Path) -> dict[str, float]:
        """Mock-Spracherkennung: Deutsch, damit die Pipeline vollständig testbar ist."""
        return {"de": 0.9, "en": 0.05}

    def detect_language(self, samples: np.ndarray, sample_rate: int) -> str:
        """Mock-Sprachschätzung je Abschnitt: immer Deutsch."""
        return "de" if np.asarray(samples).size else ""


class MockDiarization:
    name = "mock"

    def __init__(self, turn_seconds: float = 6.0, speakers: int = 2) -> None:
        self.turn_seconds = max(1.0, turn_seconds)
        self.speakers = max(1, speakers)

    def status(self) -> EngineStatus:
        return EngineStatus(self.name, True, "Mock-Diarization (2 Sprecher im Wechsel)", "diarization")

    def diarize(
        self,
        samples: np.ndarray,
        sample_rate: int,
        *,
        num_speakers: int | None = None,
    ) -> list[DiarizationTurn]:
        duration = float(np.asarray(samples).size) / float(max(1, sample_rate))
        speakers = num_speakers or self.speakers
        turns: list[DiarizationTurn] = []
        index = 0
        start = 0.0
        while start < duration:
            end = min(duration, start + self.turn_seconds)
            turns.append(
                DiarizationTurn(
                    start=round(start, 3),
                    end=round(end, 3),
                    speaker=f"S{index % speakers + 1}",
                )
            )
            index += 1
            start = end
        return turns

    def diarize_async(
        self,
        samples: np.ndarray,
        sample_rate: int,
        *,
        num_speakers: int | None = None,
    ) -> Future[list[DiarizationTurn]]:
        future: Future[list[DiarizationTurn]] = Future()
        try:
            future.set_result(self.diarize(samples, sample_rate, num_speakers=num_speakers))
        except Exception as exc:  # noqa: BLE001 - wie ein Prozess-Future weiterreichen
            future.set_exception(exc)
        return future


class MockEmbedding:
    name = "mock"

    def status(self) -> EngineStatus:
        return EngineStatus(self.name, True, "Mock-Embedding (deterministisch aus Audiodaten)", "embedding")

    def embed(self, samples: np.ndarray, sample_rate: int) -> np.ndarray | None:
        audio = np.asarray(samples, dtype=np.float32)
        if audio.size == 0:
            return None
        # Deterministisch, aber abhängig vom Signal (RMS + Zero-Crossing-Rate).
        rms = float(np.sqrt(np.mean(np.square(audio))))
        crossings = float(np.mean(np.abs(np.diff(np.sign(audio))) > 0))
        vector = np.array([rms, crossings, 1.0 - rms, 0.5], dtype=np.float32)
        norm = float(np.linalg.norm(vector))
        return vector / norm if norm > 0 else None
