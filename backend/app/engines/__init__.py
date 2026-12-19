"""Engine-Registry – die einzige Stelle, die konkrete Engines kennt.

Neue Engine ergänzen:
1. Modul schreiben, das ``STTEngine``/``DiarizationEngine``/``SpeakerEmbeddingEngine`` erfüllt.
2. Hier im ``build_engines``-Mapping eintragen.
3. Fertig – Pipeline, API und UI bleiben unverändert.
"""

from __future__ import annotations

from dataclasses import dataclass

from ..config import Settings
from .base import (
    DiarizationEngine,
    DiarizationTurn,
    EngineError,
    EngineStatus,
    SpeakerEmbeddingEngine,
    STTEngine,
    TranscriptSegment,
    Word,
)
from .diar_none import NoDiarization, NoEmbedding
from .diar_sherpa import SherpaDiarization, SherpaEmbedding
from .mock import MockDiarization, MockEmbedding, MockSTT
from .stt_faster_whisper import FasterWhisperSTT

STT_ALIASES: dict[str, str] = {
    "faster_whisper": "faster_whisper",
    "faster-whisper": "faster_whisper",
    "whisper": "faster_whisper",
    "mock": "mock",
}

DIARIZATION_ALIASES: dict[str, str] = {
    "sherpa_onnx": "sherpa_onnx",
    "sherpa-onnx": "sherpa_onnx",
    "sherpa": "sherpa_onnx",
    "none": "none",
    "off": "none",
    "disabled": "none",
    "mock": "mock",
}


@dataclass(slots=True)
class Engines:
    stt: STTEngine
    diarization: DiarizationEngine
    embedding: SpeakerEmbeddingEngine

    def statuses(self) -> dict[str, EngineStatus]:
        return {
            "stt": self.stt.status(),
            "diarization": self.diarization.status(),
            "embedding": self.embedding.status(),
        }


def _resolve(value: str, aliases: dict[str, str], kind: str) -> str:
    key = (value or "").strip().lower()
    if key not in aliases:
        raise EngineError(
            f"Unbekannte {kind}-Engine '{value}'. Erlaubt: {', '.join(sorted(set(aliases)))}."
        )
    return aliases[key]


def build_engines(settings: Settings) -> Engines:
    if settings.mock_pipeline:
        return Engines(stt=MockSTT(), diarization=MockDiarization(), embedding=MockEmbedding())

    stt_name = _resolve(settings.stt_engine, STT_ALIASES, "STT")
    diar_name = _resolve(settings.diarization_engine, DIARIZATION_ALIASES, "Diarization")

    stt: STTEngine = MockSTT() if stt_name == "mock" else FasterWhisperSTT(settings)

    if diar_name == "mock":
        diarization: DiarizationEngine = MockDiarization()
        embedding: SpeakerEmbeddingEngine = MockEmbedding()
    elif diar_name == "none":
        diarization = NoDiarization()
        embedding = NoEmbedding()
    else:
        diarization = SherpaDiarization(settings)
        embedding = SherpaEmbedding(settings)

    return Engines(stt=stt, diarization=diarization, embedding=embedding)


__all__ = [
    "DiarizationEngine",
    "DiarizationTurn",
    "EngineError",
    "EngineStatus",
    "Engines",
    "STTEngine",
    "SpeakerEmbeddingEngine",
    "TranscriptSegment",
    "Word",
    "build_engines",
]
