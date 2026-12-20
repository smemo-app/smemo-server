"""Engine-Interfaces (STT, Diarization, Speaker-Embeddings).

Erweiterbarkeit: eine neue Engine ist ein neues Modul, das eines der Protokolle
hier implementiert und in :mod:`app.engines` registriert wird. Die Pipeline kennt
nur diese Protokolle – nicht die konkrete Implementierung.
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import Future
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import numpy as np


class EngineError(RuntimeError):
    """Engine konnte nicht initialisiert werden oder ist fehlkonfiguriert."""


@dataclass(slots=True)
class Word:
    start: float
    end: float
    text: str


@dataclass(slots=True)
class TranscriptSegment:
    start: float
    end: float
    text: str
    # Wort-Zeitstempel (optional; nur bei wort-genauer Zuordnung gefüllt).
    words: list[Word] = field(default_factory=list)
    # Erkannte Sprache des Abschnitts (nur im mehrsprachigen Modus gefüllt).
    language: str = ""
    # Konfidenz des Modells (nur von Engines gefüllt, die sie liefern).
    # ``avg_logprob`` nahe 0 = sicher; sehr negativ = unsicher (Zweiter Durchgang).
    avg_logprob: float | None = None
    no_speech_prob: float | None = None


@dataclass(slots=True)
class DiarizationTurn:
    start: float
    end: float
    speaker: str


@dataclass(slots=True)
class EngineStatus:
    name: str
    available: bool
    detail: str = ""
    kind: str = ""


@runtime_checkable
class STTEngine(Protocol):
    name: str

    def status(self) -> EngineStatus:
        """Verfügbarkeit + Kurzbeschreibung (für /api/health)."""

    def transcribe(
        self,
        wav_path: Path,
        *,
        language: str | None = None,
        on_segment: Callable[[TranscriptSegment], None] | None = None,
        word_timestamps: bool = False,
        on_language: Callable[[str], None] | None = None,
        options: Any | None = None,
        thread_divisor: int = 1,
    ) -> list[TranscriptSegment]:
        """Transkribiert eine 16-kHz-mono-WAV-Datei.

        Mit ``word_timestamps=True`` füllt die Engine (falls unterstützt)
        ``TranscriptSegment.words`` für die wort-genaue Sprecherzuordnung.

        Mit ``language=None`` erkennt die Engine die Sprache selbst; erkennt sie
        einen Code, meldet sie ihn einmalig über ``on_language`` (kostenlose
        Sprach-Erkennung für den automatischen Einsprach-Modus).

        ``options`` (``app.stt.SttOptions``) erzwingt Modell/Gerät/Berechnung/
        Qualität je Aufruf – primär für Debug/Test. ``thread_divisor`` teilt die
        CPU-Threads, wenn mehrere Spuren parallel laufen.
        """

    def detect_languages(self, wav_path: Path) -> dict[str, float]:
        """Sprachwahrscheinlichkeiten (Code -> 0..1); leer, wenn nicht verfügbar."""

    def detect_language(self, samples: np.ndarray, sample_rate: int) -> str:
        """Sprache eines kurzen Audioabschnitts (Code oder ``""``).

        Wird für die mehrsprachige Erkennung je Abschnitt genutzt; die Engine
        lädt dafür kein Audio von der Platte.
        """


@runtime_checkable
class DiarizationEngine(Protocol):
    name: str

    def status(self) -> EngineStatus: ...

    def diarize(
        self,
        samples: np.ndarray,
        sample_rate: int,
        *,
        num_speakers: int | None = None,
    ) -> list[DiarizationTurn]:
        """Teilt Audio in Sprecher-Turns (Zeiten in Sekunden)."""

    def diarize_async(
        self,
        samples: np.ndarray,
        sample_rate: int,
        *,
        num_speakers: int | None = None,
    ) -> Future[list[DiarizationTurn]]:
        """Nicht-blockierende Diarization (Future) für die STT-Überlappung."""


@runtime_checkable
class SpeakerEmbeddingEngine(Protocol):
    name: str

    def status(self) -> EngineStatus: ...

    def embed(self, samples: np.ndarray, sample_rate: int) -> np.ndarray | None:
        """L2-normalisiertes Speaker-Embedding oder ``None``."""
