"""Diarization + Speaker-Embeddings über sherpa-onnx (keine gated HF-Modelle)."""

from __future__ import annotations

import threading
import multiprocessing
from concurrent.futures import Future, ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from functools import lru_cache
from pathlib import Path
from typing import Any

import numpy as np

from ..audio.wav import resample_linear
from ..config import Settings
from .base import DiarizationTurn, EngineError, EngineStatus


def find_model_file(model_dir: Path, subdir: str) -> Path | None:
    """Findet die erste ONNX-Datei in ``model_dir/subdir`` (Namensschema bleibt frei)."""
    directory = Path(model_dir) / subdir
    if not directory.is_dir():
        return None
    candidates = sorted(directory.glob("*.onnx"))
    return candidates[0] if candidates else None


class SherpaDiarization:
    name = "sherpa_onnx"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        # Ein Pipeline-Objekt je Clustervorgabe (-1 = automatisch). sherpa-onnx
        # backt die Clusterzahl in die Config, daher lohnt ein kleiner Cache.
        self._pipelines: dict[int, Any] = {}
        self._lock = threading.Lock()
        self._call_lock = threading.Lock()

    @property
    def model_dir(self) -> Path:
        return self.settings.diarization_dir

    def model_paths(self) -> tuple[Path | None, Path | None]:
        return (
            find_model_file(self.model_dir, "segmentation"),
            find_model_file(self.model_dir, "embedding"),
        )

    def status(self) -> EngineStatus:
        try:
            import sherpa_onnx  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            return EngineStatus(
                self.name,
                False,
                f"sherpa-onnx nicht installiert ({exc.__class__.__name__}).",
                "diarization",
            )
        segmentation, embedding = self.model_paths()
        if segmentation is None or embedding is None:
            return EngineStatus(
                self.name,
                False,
                (
                    f"ONNX-Modelle fehlen in {self.model_dir} "
                    "(erwartet: segmentation/*.onnx und embedding/*.onnx – "
                    "scripts/fetch_models.py ausführen)."
                ),
                "diarization",
            )
        return EngineStatus(
            self.name,
            True,
            f"pyannote-Segmentierung + Embedding '{embedding.name}'",
            "diarization",
        )

    def _num_clusters(self, num_speakers: int | None) -> int:
        """Clusterzahl: explizite Vorgabe > Umgebungsvariable > automatisch (-1)."""
        if num_speakers is not None and int(num_speakers) > 0:
            return int(num_speakers)
        configured = int(self.settings.diarization_num_speakers)
        return configured if configured > 0 else -1

    def _build_pipeline(self, num_clusters: int):
        with self._lock:
            cached = self._pipelines.get(num_clusters)
            if cached is not None:
                return cached
            import sherpa_onnx as so

            segmentation, embedding = self.model_paths()
            if segmentation is None or embedding is None:
                raise EngineError(
                    "Diarization-Modelle fehlen – scripts/fetch_models.py ausführen "
                    "oder SMEMO_DIARIZATION_ENGINE=none setzen."
                )
            config = so.OfflineSpeakerDiarizationConfig(
                segmentation=so.OfflineSpeakerSegmentationModelConfig(
                    pyannote=so.OfflineSpeakerSegmentationPyannoteModelConfig(
                        model=str(segmentation)
                    ),
                ),
                embedding=so.SpeakerEmbeddingExtractorConfig(model=str(embedding)),
                clustering=so.FastClusteringConfig(
                    num_clusters=num_clusters,
                    threshold=float(self.settings.diarization_threshold),
                ),
                min_duration_on=0.25,
                min_duration_off=0.5,
            )
            if not config.validate():
                raise EngineError("Diarization-Konfiguration ist ungültig (Modelle prüfen).")
            try:
                pipeline = so.OfflineSpeakerDiarization(config)
            except Exception as exc:  # noqa: BLE001
                raise EngineError(
                    f"Diarization-Pipeline konnte nicht erstellt werden: {exc}"
                ) from exc
            self._pipelines[num_clusters] = pipeline
            return pipeline

    def diarize(
        self,
        samples: np.ndarray,
        sample_rate: int,
        *,
        num_speakers: int | None = None,
    ) -> list[DiarizationTurn]:
        try:
            return self.diarize_async(
                samples, sample_rate, num_speakers=num_speakers
            ).result()
        except BrokenProcessPool as exc:
            _diarization_pool.cache_clear()
            raise EngineError("Sprechererkennung wurde unterbrochen. Bitte erneut verarbeiten.") from exc

    def diarize_async(
        self,
        samples: np.ndarray,
        sample_rate: int,
        *,
        num_speakers: int | None = None,
    ) -> Future[list[DiarizationTurn]]:
        # sherpa's native process() holds the GIL for the complete recording.
        # A thread cannot keep HTTP responsive while it runs; use a separate
        # process and retain its loaded models between recordings.
        return _diarization_pool().submit(
            _process_diarization,
            str(self.model_dir),
            float(self.settings.diarization_threshold),
            self._num_clusters(num_speakers),
            np.ascontiguousarray(samples, dtype=np.float32),
            int(sample_rate),
        )

    def _diarize_local(
        self,
        samples: np.ndarray,
        sample_rate: int,
        *,
        num_speakers: int | None = None,
    ) -> list[DiarizationTurn]:
        pipeline = self._build_pipeline(self._num_clusters(num_speakers))
        audio = np.ascontiguousarray(np.asarray(samples, dtype=np.float32))
        expected_rate = int(getattr(pipeline, "sample_rate", 16000) or 16000)
        if int(sample_rate) != expected_rate:
            audio = resample_linear(audio, int(sample_rate), expected_rate)
        if audio.size == 0:
            return []
        with self._call_lock:
            result = pipeline.process(audio)
            ordered = result.sort_by_start_time()
            return [
                DiarizationTurn(
                    start=float(turn.start),
                    end=float(turn.end),
                    speaker=f"S{int(turn.speaker) + 1}",
                )
                for turn in ordered
            ]


@lru_cache(maxsize=1)
def _diarization_pool() -> ProcessPoolExecutor:
    # Zwei Prozesse, damit getrennte Spuren (Mikrofon + System) parallel
    # diarisiert werden können. Jeder Prozess hält eigene Modellkopien –
    # mehr als zwei lohnen wegen des Speicherbedarfs nicht.
    return ProcessPoolExecutor(max_workers=2, mp_context=multiprocessing.get_context("spawn"))


@lru_cache(maxsize=2)
def _isolated_diarizer(model_dir: str, threshold: float) -> SherpaDiarization:
    return SherpaDiarization(Settings(
        diarization_model_dir=Path(model_dir),
        diarization_threshold=threshold,
        diarization_num_speakers=-1,
    ))


def _process_diarization(
    model_dir: str,
    threshold: float,
    clusters: int,
    samples: np.ndarray,
    sample_rate: int,
) -> list[DiarizationTurn]:
    return _isolated_diarizer(model_dir, threshold)._diarize_local(
        samples, sample_rate, num_speakers=clusters if clusters > 0 else None,
    )


class SherpaEmbedding:
    """Berechnet Sprecher-Embeddings für Voice-Profile/Zuordnung."""

    name = "sherpa_onnx"
    window_seconds = 6.0
    max_windows = 3

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._extractor = None
        self._lock = threading.Lock()

    def status(self) -> EngineStatus:
        try:
            import sherpa_onnx  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            return EngineStatus(
                self.name,
                False,
                f"sherpa-onnx nicht installiert ({exc.__class__.__name__}).",
                "embedding",
            )
        embedding = find_model_file(self.settings.diarization_dir, "embedding")
        if embedding is None:
            return EngineStatus(
                self.name,
                False,
                f"Embedding-Modell fehlt in {self.settings.diarization_dir / 'embedding'}.",
                "embedding",
            )
        return EngineStatus(self.name, True, f"Speaker-Embedding '{embedding.name}'", "embedding")

    def _get_extractor(self):
        with self._lock:
            if self._extractor is not None:
                return self._extractor
            import sherpa_onnx as so

            embedding = find_model_file(self.settings.diarization_dir, "embedding")
            if embedding is None:
                raise EngineError("Embedding-Modell fehlt (scripts/fetch_models.py ausführen).")
            try:
                self._extractor = so.SpeakerEmbeddingExtractor(
                    so.SpeakerEmbeddingExtractorConfig(model=str(embedding))
                )
            except Exception as exc:  # noqa: BLE001
                raise EngineError(f"Embedding-Modell konnte nicht geladen werden: {exc}") from exc
            return self._extractor

    def embed(self, samples: np.ndarray, sample_rate: int) -> np.ndarray | None:
        extractor = self._get_extractor()
        audio = np.asarray(samples, dtype=np.float32)
        if audio.size == 0:
            return None
        rate = int(sample_rate) or 16000
        window = max(1, int(self.window_seconds * rate))
        vectors: list[np.ndarray] = []
        for index in range(self.max_windows):
            chunk = audio[index * window : (index + 1) * window]
            if chunk.size < int(0.5 * rate):
                break
            vector = self._embed_once(extractor, chunk, rate)
            if vector is not None:
                vectors.append(vector)
        if not vectors:
            return None
        mean = np.mean(np.stack(vectors), axis=0)
        norm = float(np.linalg.norm(mean))
        return (mean / norm).astype(np.float32) if norm > 0 else None

    @staticmethod
    def _embed_once(extractor, audio: np.ndarray, sample_rate: int) -> np.ndarray | None:
        stream = extractor.create_stream()
        stream.accept_waveform(int(sample_rate), np.ascontiguousarray(audio, dtype=np.float32))
        stream.input_finished()
        if not extractor.is_ready(stream):
            return None
        vector = np.asarray(extractor.compute(stream), dtype=np.float32)
        norm = float(np.linalg.norm(vector))
        return vector / norm if norm > 0 else None

