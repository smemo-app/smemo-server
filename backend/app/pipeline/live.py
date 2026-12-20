"""Live-Vorschau: chunkweise Transkription während der Aufnahme.

Die Vorschau dient nur der Orientierung. Nach Aufnahmeende wird immer die
vollständige Datei neu transkribiert (bessere Qualität, konsistente Zeitachse)
und alle ``is_partial``-Segmente werden ersetzt.
"""

from __future__ import annotations

import asyncio
import logging

from .. import repository as repo
from ..audio.wav import pcm16_to_float32, write_wav
from ..config import Settings
from ..db import Database
from ..engines import Engines
from ..stt import resolve_options
from ..storage import Storage
from .worker import PipelineWorker

logger = logging.getLogger(__name__)


class LiveTranscriber:
    def __init__(
        self,
        settings: Settings,
        storage: Storage,
        db: Database,
        engines: Engines,
        *,
        max_pending: int = 2,
        worker: PipelineWorker | None = None,
    ) -> None:
        self.settings = settings
        self.storage = storage
        self.db = db
        self.engines = engines
        self.max_pending = max(1, max_pending)
        # Vorschau-Transkriptionen teilen sich den gedrosselten Arbeits-Thread mit
        # der Pipeline, damit sie den Event-Loop (Web-UI) nicht ausbremsen.
        self._owns_worker = worker is None
        self.worker = worker or PipelineWorker(
            keep_free_cores=settings.pipeline_cpu_cores_reserved,
            low_priority=settings.pipeline_low_priority,
        )
        self._semaphore = asyncio.Semaphore(1)
        self._pending = 0
        self._counter_lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        # Live-Vorschau: eigenes (meist kleineres) Modell und schneller Modus.
        overrides: dict[str, object] = {"quality": "fast"}
        if (settings.whisper_live_model or "").strip():
            overrides["model"] = settings.whisper_live_model.strip()
        self._stt_options = resolve_options(settings, overrides)

    def shutdown(self) -> None:
        """Gibt den Arbeits-Thread frei (nur, wenn selbst erzeugt)."""
        if self._owns_worker:
            self.worker.shutdown()

    async def submit(
        self,
        *,
        session_id: str,
        track_id: str,
        chunk: bytes,
        offset_ms: int,
        seq: int,
        language: str | None,
        sample_rate: int = 16_000,
    ) -> bool:
        """Plant eine Chunk-Transkription. ``False`` = übersprungen (Backlog zu gross)."""
        if not chunk:
            return False
        async with self._counter_lock:
            if self._pending >= self.max_pending:
                return False
            self._pending += 1
        task = asyncio.create_task(
            self._transcribe(
                session_id=session_id,
                track_id=track_id,
                chunk=chunk,
                offset_ms=offset_ms,
                seq=seq,
                language=language,
                sample_rate=sample_rate,
            )
        )
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return True

    async def _transcribe(
        self,
        *,
        session_id: str,
        track_id: str,
        chunk: bytes,
        offset_ms: int,
        seq: int,
        language: str | None,
        sample_rate: int,
    ) -> None:
        wav = self.storage.tmp_dir / f"live_{session_id}_{track_id}_{seq}.wav"
        try:
            async with self._semaphore:
                write_wav(wav, pcm16_to_float32(chunk), sample_rate)
                segments = await self.worker.run(
                    self.engines.stt.transcribe,
                    wav,
                    language=language,
                    options=self._stt_options,
                )
                rows = [
                    {
                        "track_id": track_id,
                        "start_ms": offset_ms + int(round(segment.start * 1000)),
                        "end_ms": offset_ms + int(round(segment.end * 1000)),
                        "text": segment.text,
                        "speaker_key": "",
                        "speaker_label": "",
                        "is_partial": True,
                    }
                    for segment in segments
                ]
                repo.insert_segments(self.db, session_id, rows)
        except Exception as exc:  # noqa: BLE001 - Vorschau darf nie die Aufnahme stören
            logger.warning("Live-Transkription fehlgeschlagen: %s", exc)
        finally:
            wav.unlink(missing_ok=True)
            async with self._counter_lock:
                self._pending = max(0, self._pending - 1)
