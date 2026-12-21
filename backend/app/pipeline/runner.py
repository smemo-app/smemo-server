"""Pipeline-Orchestrierung: Vorbereiten -> Transkribieren -> Diarisieren -> Speichern.

Ablauf pro Session:
1. Tracks laden, PCM -> WAV (16 kHz mono) konvertieren
2. STT je Track (Whisper lokal)
3. Diarization je „fremder“ Spur (Mikrofon-Spur gehört der aufnehmenden Person)
4. Sprecher-Mapping inkl. Voice-Profile und Cluster-Embeddings
5. Segmente + Cluster persistieren, Status/Events fortschreiben
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from concurrent.futures import Future
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from .. import repository as repo
from ..audio import SAMPLE_RATE, build_wav_from_pcm, decode_to_wav16k, load_mono_16k, pcm16_duration_ms
from ..config import Settings
from ..crypto import CryptoError
from ..db import Database
from ..engines import DiarizationTurn, EngineError, Engines, TranscriptSegment
from ..languages import build_report, describe_report, label, normalize_language
from ..llm import LLMRouter
from ..profiles import normalize_voice
from ..stt import describe as describe_stt
from ..stt import resolve_options
from ..storage import Storage
from ..utils import utcnow_iso
from .analysis import AnalysisService
from .postprocess import analyze_speakers_llm, postprocess_segments, suggest_title
from .rag import RAGService
from .scheduler import (
    CPU_LANE,
    DEFAULT_PRIORITY,
    KIND_SPEAKERS,
    KIND_TRANSCRIPTION,
    JobScheduler,
    QueueJob,
    clamp_priority,
)
from .speaker_groups import (
    ClusterDraft,
    SpeakerGroup,
    combine_embeddings,
    merge_drafts,
    smooth_groups,
)
from .speakers import (
    PROFILE_MIN_MARGIN,
    assign_segments_by_words,
    assign_speakers,
    best_profile_match,
    collect_cluster_audio,
    ordered_speakers,
)
from .worker import PipelineWorker

logger = logging.getLogger(__name__)

# Spuren, auf denen Sprechertrennung sinnvoll ist. Die Mikrofon-Spur gehört
# definitionsgemäss der aufnehmenden Person und wird nicht diarisiert.
DIARIZED_ROLES = {"upload", "system", "mixed"}

#: Status, in denen eine Aufnahme aktiv verarbeitet wird (Warteschlange/Pipeline).
ACTIVE_STATUSES = {
    "uploaded",
    "queued",
    "preparing",
    "transcribing",
    "diarizing",
    "analyzing",
    "capturing",
}

#: Grund, der beim Abbruch über die Admin-Warteschlange gesetzt wird.
CANCELLED_MESSAGE = "Vom Administrator abgebrochen."


class PipelineError(RuntimeError):
    """Fachlicher Fehler (kein Audio, kein Text, ...)."""


@dataclass(slots=True)
class PreparedTrack:
    track: dict[str, Any]
    wav: Path


class PipelineRunner:
    def __init__(
        self,
        settings: Settings,
        storage: Storage,
        db: Database,
        engines: Engines,
        analysis: AnalysisService,
        *,
        worker: PipelineWorker | None = None,
        rag: RAGService | None = None,
        llm: LLMRouter | None = None,
        scheduler: JobScheduler | None = None,
    ) -> None:
        self.settings = settings
        self.storage = storage
        self.db = db
        self.engines = engines
        self.analysis = analysis
        self.rag = rag
        self.llm = llm
        self.scheduler = scheduler
        # CPU-intensive Schritte laufen in einem eigenen, gedrosselten Thread,
        # damit Event-Loop und Web-UI während der Verarbeitung bedienbar bleiben.
        self._owns_worker = worker is None
        self.worker = worker or PipelineWorker(
            keep_free_cores=settings.pipeline_cpu_cores_reserved,
            low_priority=settings.pipeline_low_priority,
        )
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()
        #: Laufender/wartender Hintergrund-Task je Session (für „Abbrechen“).
        self._task_by_session: dict[str, asyncio.Task] = {}
        #: Sessions, deren Verarbeitung abgebrochen wurde (Fortschritt ignorieren).
        self._cancelled: set[str] = set()

    # -- Öffentliche API -----------------------------------------------------
    def _track_task(self, session_id: str, task: asyncio.Task) -> None:
        """Task registrieren, damit die Warteschlange ihn abbrechen kann."""
        self._tasks.add(task)
        self._task_by_session[session_id] = task

        def _done(finished: asyncio.Task, sid: str = session_id) -> None:
            self._tasks.discard(finished)
            if self._task_by_session.get(sid) is finished:
                self._task_by_session.pop(sid, None)

        task.add_done_callback(_done)

    def start(self, session_id: str) -> asyncio.Task:
        """Startet die Pipeline im Hintergrund (Prioritäts-Warteschlange)."""
        self._cancelled.discard(session_id)
        task = asyncio.create_task(self.run(session_id))
        self._track_task(session_id, task)
        return task

    def _enqueue_cpu_job(self, session_id: str, kind: str) -> QueueJob | None:
        """CPU-Auftrag einreihen; Priorität kommt aus der Session (Admin-änderbar)."""
        if self.scheduler is None:
            return None
        session = repo.get_session(self.db, session_id) or {}
        return self.scheduler.enqueue(
            QueueJob(
                id=f"{kind}:{session_id}",
                kind=kind,
                lane=CPU_LANE,
                priority=clamp_priority(session.get("priority"), DEFAULT_PRIORITY),
                session_id=session_id,
                label=str(session.get("title") or ""),
                owner_id=str(session.get("user_id") or ""),
            )
        )

    async def _acquire_turn(self, job: QueueJob | None) -> None:
        if job is not None and self.scheduler is not None:
            await self.scheduler.wait_turn(job)

    def _release_turn(self, job: QueueJob | None) -> None:
        if job is not None and self.scheduler is not None:
            self.scheduler.finish(job)

    async def cancel(self, session_id: str) -> bool:
        """Verarbeitung einer Aufnahme abbrechen (Status -> ``failed``).

        Der laufende/wartende Hintergrund-Task bekommt ``Task.cancel()``; sein
        ``CancelledError``-Handler markiert die Aufnahme als abgebrochen. Gibt es
        keinen aktiven Task mehr (z. B. nach einem Serverneustart), wird direkt
        abgebrochen. Aufruf aus der Admin-Warteschlange.
        """
        session = repo.get_session(self.db, session_id)
        if session is None or str(session.get("status")) not in ACTIVE_STATUSES:
            return False
        self._cancelled.add(session_id)
        task = self._task_by_session.get(session_id)
        if task is not None and not task.done():
            task.cancel()
            # Kurz warten, damit der Handler Status/Grund persistiert.
            await asyncio.wait({task}, timeout=2.0)
        current = repo.get_session(self.db, session_id)
        if current is not None and str(current.get("status")) in ACTIVE_STATUSES:
            self._mark_cancelled(session_id)
        return True

    def _mark_cancelled(self, session_id: str) -> None:
        """Abgebrochene Aufnahme als Fehler mit klarem Grund markieren."""
        try:
            repo.update_session(
                self.db, session_id, status="failed", stage_message="", error=CANCELLED_MESSAGE
            )
            repo.add_event(self.db, session_id, "Verarbeitung abgebrochen.", "warning")
            logger.info("Pipeline %s abgebrochen.", session_id)
        except Exception:  # noqa: BLE001 - Abbruch darf nie einen Fehler auslösen
            logger.debug("Abbruch-Status konnte nicht gespeichert werden", exc_info=True)

    def shutdown(self) -> None:
        """Gibt den Arbeits-Thread frei (nur, wenn der Runner ihn selbst erzeugt hat)."""
        if self._owns_worker:
            self.worker.shutdown()

    async def run(self, session_id: str) -> None:
        completed = False
        job = self._enqueue_cpu_job(session_id, KIND_TRANSCRIPTION)
        try:
            try:
                await self._acquire_turn(job)
                async with self._lock:
                    await self._run(session_id)
                    completed = True
            except asyncio.CancelledError:
                # Aus der Admin-Warteschlange abgebrochen (oder beim Herunterfahren).
                self._mark_cancelled(session_id)
                raise
            except PipelineError as exc:
                logger.warning("Pipeline %s fehlgeschlagen: %s", session_id, exc)
                repo.update_session(
                    self.db, session_id, status="failed", stage_message="", error=str(exc)
                )
                repo.add_event(self.db, session_id, str(exc), "error")
            except CryptoError as exc:
                message = (
                    "Audio kann nicht entschlüsselt werden: fehlt data/keys/master.key "
                    f"oder passt er nicht? ({exc})"
                )
                logger.error("Pipeline %s: %s", session_id, message)
                repo.update_session(
                    self.db, session_id, status="failed", stage_message="", error=message
                )
                repo.add_event(self.db, session_id, message, "error")
            except Exception as exc:  # noqa: BLE001 - Job darf den Server nicht killen
                logger.exception("Unerwarteter Pipeline-Fehler bei %s", session_id)
                repo.update_session(
                    self.db,
                    session_id,
                    status="failed",
                    stage_message="",
                    error=f"Unerwarteter Fehler: {exc}",
                )
                repo.add_event(self.db, session_id, f"Unerwarteter Fehler: {exc}", "error")

            # Der optionale Index blockiert weder die nächste Transkription noch
            # darf ein Ollama-Fehler den Abschlussstatus zurücksetzen.
            if completed and self.rag and self.rag.enabled:
                try:
                    await self.rag.index_session(session_id, only_if_needed=True)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("RAG-Indexierung fehlgeschlagen (%s)", type(exc).__name__)
        finally:
            self._release_turn(job)

    def start_speakers_only(
        self,
        session_id: str,
        *,
        word_alignment: bool = False,
        speaker_hint: int | None = None,
    ) -> asyncio.Task:
        """Startet „Sprecher neu berechnen“ im Hintergrund (ohne STT)."""
        self._cancelled.discard(session_id)
        task = asyncio.create_task(
            self.run_speakers_only(
                session_id, word_alignment=word_alignment, speaker_hint=speaker_hint
            )
        )
        self._track_task(session_id, task)
        return task

    async def run_speakers_only(
        self,
        session_id: str,
        *,
        word_alignment: bool = False,
        speaker_hint: int | None = None,
    ) -> None:
        """Sprecher neu zuordnen, ohne das Transkript neu zu transkribieren.

        Standardmäßig wird der gespeicherte Text wiederverwendet (schnell). Nur
        für die wort-genaue Variante (``word_alignment=True``) läuft einmalig eine
        Transkription mit Wort-Zeitstempeln.
        """
        job = self._enqueue_cpu_job(session_id, KIND_SPEAKERS)
        try:
            try:
                await self._acquire_turn(job)
                async with self._lock:
                    await self._run_speakers_only(
                        session_id, word_alignment=word_alignment, speaker_hint=speaker_hint
                    )
            except asyncio.CancelledError:
                self._mark_cancelled(session_id)
                raise
            except PipelineError as exc:
                logger.warning("Sprecher-Neuberechnung %s fehlgeschlagen: %s", session_id, exc)
                repo.update_session(
                    self.db, session_id, status="failed", stage_message="", error=str(exc)
                )
                repo.add_event(self.db, session_id, str(exc), "error")
            except Exception as exc:  # noqa: BLE001 - Job darf den Server nicht killen
                logger.exception("Unerwarteter Fehler bei der Sprecher-Neuberechnung %s", session_id)
                repo.update_session(
                    self.db,
                    session_id,
                    status="failed",
                    stage_message="",
                    error=f"Unerwarteter Fehler: {exc}",
                )
                repo.add_event(self.db, session_id, f"Unerwarteter Fehler: {exc}", "error")
        finally:
            self._release_turn(job)

    async def _run_speakers_only(
        self,
        session_id: str,
        *,
        word_alignment: bool = False,
        speaker_hint: int | None = None,
    ) -> None:
        session = repo.get_session(self.db, session_id)
        if session is None:
            return
        language = normalize_language(session.get("language") or "") or None
        hint = (
            max(0, int(speaker_hint))
            if speaker_hint is not None
            else max(0, int(session.get("speaker_count") or 0))
        )
        repo.add_event(
            self.db,
            session_id,
            "Sprecher werden neu berechnet"
            + (" (wort-genau, mit Wort-Zeitstempeln)." if word_alignment else " (ohne Transkription)."),
        )
        repo.update_session(
            self.db,
            session_id,
            status="diarizing",
            stage_message="Sprecher werden neu berechnet ...",
            progress=70,
            error="",
            started_at=utcnow_iso(),
        )
        prepared = await self.worker.run(self._prepare_tracks, session_id)
        if not prepared:
            raise PipelineError("Keine Audiodaten gefunden (leere Aufnahme?).")

        diarization_ready = self.engines.diarization.status().available
        stt_options = resolve_options(self.settings, session.get("stt_options") or "")
        transcribed: list[tuple[PreparedTrack, list[TranscriptSegment]]] = []
        use_words: set[str] = set()
        for item in prepared:
            role = str(item.track["role"])
            track_id = str(item.track["id"])
            if word_alignment and role in DIARIZED_ROLES and diarization_ready:
                segments = await self.worker.run(
                    self.engines.stt.transcribe,
                    item.wav,
                    language=language,
                    word_timestamps=True,
                    options=stt_options,
                )
                use_words.add(track_id)
            else:
                segments = self._stored_segments(session_id, track_id)
            transcribed.append((item, segments))

        if not any(segments for _item, segments in transcribed):
            raise PipelineError("Kein gespeichertes Transkript gefunden – bitte neu verarbeiten.")

        rows, diarization_used, word_used = await self.worker.run(
            self._build_rows, session_id, transcribed, hint, use_words=use_words
        )
        mode = "word" if word_used else "fast"
        repo.delete_segments(self.db, session_id, variant=mode)
        repo.insert_segments(self.db, session_id, [{**row, "variant": mode} for row in rows])
        repo.update_session(self.db, session_id, active_variant=mode)

        if stt_options.postprocess_speakers and self.llm is not None:
            await self._refine_speakers(
                session_id, stt_options, language=language or "", speaker_hint=hint
            )

        repo.update_session(
            self.db,
            session_id,
            status="completed",
            stage_message="",
            error="",
            progress=100,
            diarization_used=int(diarization_used),
            speaker_mode=mode,
            active_variant=mode,
            processed_speaker_count=hint,
            processed_language_mode=(
                "multi" if str(session.get("language_mode") or "single").lower() == "multi" else "single"
            ),
            completed_at=utcnow_iso(),
        )
        repo.add_event(
            self.db,
            session_id,
            f"Sprecher neu berechnet: {len(rows)} Segmente ({'wort-genau' if word_used else 'schnell'}).",
        )

    def _stored_segments(self, session_id: str, track_id: str) -> list[TranscriptSegment]:
        """Gespeichertes Transkript einer Spur wiederverwenden (ohne STT).

        Bevorzugt die grobe ``fast``-Variante; existiert sie nicht, wird die
        aktive Variante genutzt. So bleibt die Neuberechnung auch dann möglich,
        wenn bisher nur wort-genaue Zeilen vorliegen.
        """
        rows = repo.list_segments(self.db, session_id, variant="fast")
        if not rows:
            rows = repo.list_segments(self.db, session_id)
        return [
            TranscriptSegment(
                float(row["start_ms"]) / 1000.0,
                float(row["end_ms"]) / 1000.0,
                str(row.get("text") or ""),
                language=str(row.get("language") or ""),
            )
            for row in rows
            if str(row.get("track_id")) == track_id and str(row.get("text") or "").strip()
        ]

    def _track_use_words(self, role: str, duration_ms: int, diarization_ready: bool) -> bool:
        """Wort-genaue Zuordnung für eine Spur? (Rolle, Diarization, Länge)."""
        if role not in DIARIZED_ROLES or not diarization_ready:
            return False
        return self.settings.word_alignment_for(duration_ms)

    # -- Schritte ------------------------------------------------------------
    async def _run(self, session_id: str) -> None:
        session = repo.get_session(self.db, session_id)
        if session is None:
            return
        language = normalize_language(session.get("language") or "")
        language_mode = (
            "multi" if str(session.get("language_mode") or "single").lower() == "multi" else "single"
        )
        auto_language = not language
        speaker_hint = max(0, int(session.get("speaker_count") or 0))
        stt_options = resolve_options(self.settings, session.get("stt_options") or "")
        repo.add_event(self.db, session_id, "Pipeline gestartet.")
        repo.add_event(
            self.db,
            session_id,
            f"Transkription: {describe_stt(stt_options)}.",
        )
        repo.update_session(
            self.db,
            session_id,
            status="preparing",
            stage_message="Audio wird vorbereitet ...",
            progress=3,
            error="",
            started_at=utcnow_iso(),
        )
        prepared = await self.worker.run(self._prepare_tracks, session_id)
        if not prepared:
            raise PipelineError("Keine Audiodaten gefunden (leere Aufnahme?).")

        total_ms = sum(int(item.track.get("duration_ms") or 0) for item in prepared)
        repo.update_session(
            self.db,
            session_id,
            status="transcribing",
            stage_message="Transkription läuft ...",
            progress=8,
            duration_ms=total_ms,
        )
        repo.delete_segments(self.db, session_id, partial_only=True)

        diarization_ready = self.engines.diarization.status().available
        track_hint = self._track_speaker_hint(speaker_hint, [(item, []) for item in prepared])
        # Sprechertrennung läuft in einem eigenen Prozess: parallel zur
        # Transkription starten und erst vor dem Sprecher-Mapping einsammeln.
        pending_diarization = await self.worker.run(
            self._start_diarization, session_id, prepared, track_hint, diarization_ready
        )

        transcribed: list[tuple[PreparedTrack, list[TranscriptSegment]]] = []
        track_count = max(1, len(prepared))
        use_words: set[str] = set()
        detected: list[str] = []
        word_flags = {
            str(item.track["id"]): self._track_use_words(
                str(item.track["role"]),
                int(item.track.get("duration_ms") or 0),
                diarization_ready,
            )
            for item in prepared
        }
        for item in prepared:
            if word_flags[str(item.track["id"])]:
                use_words.add(str(item.track["id"]))

        if stt_options.parallel_tracks and len(prepared) > 1:
            # Getrennte Spuren parallel transkribieren (eigene Modellinstanz je
            # Spur). Nur mit ausreichend Kernen/GPU sinnvoll – Standard: aus.
            repo.update_session(
                self.db,
                session_id,
                stage_message="Transkription läuft (Spuren parallel) ...",
            )
            transcribed = await self.worker.run(
                self._transcribe_parallel,
                session_id,
                prepared,
                language or None,
                word_flags,
                stt_options,
                detected if auto_language else None,
            )
        else:
            for index, item in enumerate(prepared):
                repo.update_session(
                    self.db,
                    session_id,
                    stage_message=f"Transkription läuft ({item.track['role']}) ...",
                )
                # Fortschritt: 8 % .. 68 % über alle Spuren (echter Whisper-Fortschritt)
                base = 8 + int(60 * index / track_count)
                span = max(1, int(60 / track_count))
                on_segment = self._stt_progress_callback(
                    session_id,
                    base=base,
                    span=span,
                    total_seconds=max(0.1, int(item.track.get("duration_ms") or total_ms) / 1000.0),
                )
                track_id = str(item.track["id"])
                word_timestamps = word_flags[track_id]
                try:
                    segments = await self.worker.run(
                        self.engines.stt.transcribe,
                        item.wav,
                        language=language or None,
                        on_segment=on_segment,
                        word_timestamps=word_timestamps,
                        on_language=(detected.append if auto_language else None),
                        options=stt_options,
                    )
                except EngineError as exc:
                    raise PipelineError(f"Spracherkennung fehlgeschlagen: {exc}") from exc
                except Exception as exc:  # noqa: BLE001 - Fehler mit Kontext nach aussen geben
                    logger.exception("Unerwarteter STT-Fehler bei %s", session_id)
                    raise PipelineError(
                        f"Spracherkennung fehlgeschlagen ({type(exc).__name__}): {exc}"
                    ) from exc
                transcribed.append((item, segments))

        if not any(segments for _, segments in transcribed):
            raise PipelineError(
                "Transkription lieferte keinen Text (stille oder defekte Aufnahme?)."
            )

        if stt_options.postprocess and self.llm is not None:
            detected_language = language or (detected[0] if detected else "")
            await self._postprocess_transcript(
                session_id, transcribed, detected_language, stt_options
            )

        repo.update_session(
            self.db,
            session_id,
            stage_message="Sprache wird erkannt ...",
            progress=69,
        )
        probabilities: dict[str, float] = {}
        if auto_language and language_mode == "single":
            # Einsprachig: erkannte Sprache wie eine manuelle Auswahl setzen.
            base = await self.worker.run(
                self._detect_single_language, session_id, transcribed, detected
            )
            if base:
                probabilities = {base: 1.0}
        elif auto_language and language_mode == "multi":
            repo.update_session(
                self.db, session_id, stage_message="Sprachen je Abschnitt werden erkannt ..."
            )
            counts = await self.worker.run(
                self._annotate_segment_languages,
                session_id,
                transcribed,
                pending_diarization,
                total_ms,
            )
            total = sum(counts.values()) or 1
            probabilities = {code: value / total for code, value in counts.items()}

        report = await self.worker.run(
            self._language_report,
            session_id,
            transcribed,
            language,
            probabilities=probabilities,
        )

        final_language = language
        if auto_language and language_mode == "single":
            resolved = normalize_language(str(report.get("resolved") or ""))
            if resolved:
                final_language = resolved
                repo.update_session(self.db, session_id, language=resolved)
                repo.add_event(
                    self.db,
                    session_id,
                    f"Sprache automatisch erkannt: {label(resolved)} (wie manuell gewählt).",
                )

        diarized = await self.worker.run(
            self._collect_diarization, session_id, pending_diarization
        )
        repo.update_session(
            self.db,
            session_id,
            status="diarizing",
            stage_message="Sprecher werden erkannt und zugeordnet ...",
            progress=70,
        )
        rows, diarization_used, word_used = await self.worker.run(
            self._build_rows,
            session_id,
            transcribed,
            speaker_hint,
            use_words=use_words,
            diarized=diarized,
        )

        mode = "word" if word_used else "fast"
        repo.update_session(
            self.db, session_id, progress=92, stage_message="Ergebnisse werden gespeichert ..."
        )
        # Nur die eigene Variante ersetzen – eine zuvor berechnete andere bleibt
        # erhalten und ist per Umschalter weiterhin verfügbar.
        repo.delete_segments(self.db, session_id, variant=mode)
        repo.insert_segments(self.db, session_id, [{**row, "variant": mode} for row in rows])
        # Aktive Variante vorab setzen, damit die KI-Nachbearbeitung die neuen
        # Zeilen/Cluster liest (die Auswertung filtert nach ``active_variant``).
        repo.update_session(self.db, session_id, active_variant=mode)

        if stt_options.postprocess_speakers and self.llm is not None:
            detected_language = language or (detected[0] if detected else "")
            await self._refine_speakers(
                session_id, stt_options, language=detected_language, speaker_hint=speaker_hint
            )
            await self._suggest_title(session_id, stt_options, language=detected_language)

        repo.update_session(
            self.db,
            session_id,
            status="completed",
            stage_message="",
            error="",
            progress=100,
            duration_ms=total_ms,
            diarization_used=int(diarization_used),
            speaker_mode=mode,
            active_variant=mode,
            processed_language=normalize_language(final_language or ""),
            processed_language_mode=language_mode,
            processed_speaker_count=speaker_hint,
            processed_stt_options=json.dumps(stt_options.as_dict(), ensure_ascii=False),
            completed_at=utcnow_iso(),
        )
        repo.add_event(
            self.db,
            session_id,
            f"Fertig: {len(rows)} Segmente"
            + (" (mit Sprechertrennung)." if diarization_used else ".")
            + (" Wort-genaue Zuordnung aktiv." if word_used else ""),
        )

        # Auswertung nur, wenn für diese Aufnahme eine Vorlage gewählt wurde.
        template = str(session.get("analyze_template") or "").strip()
        if template:
            try:
                await self.analysis.create(session_id, template)
            except KeyError as exc:
                repo.add_event(
                    self.db, session_id, f"Auswertung nicht gestartet: {exc}", "warning"
                )

    # -- Sprache -------------------------------------------------------------
    def _detect_single_language(
        self,
        session_id: str,
        transcribed: list[tuple[PreparedTrack, list[TranscriptSegment]]],
        detected: list[str],
    ) -> str:
        """Sprache für den automatischen Einsprach-Modus bestimmen.

        Bevorzugt die von Whisper ohnehin gelieferte Erkennung (kostenlos);
        fehlt sie, wird die erste befüllte Spur per Audio erkannt.
        """
        for code in detected:
            normalized = normalize_language(code)
            if normalized:
                return normalized
        for item, segments in transcribed:
            if not segments:
                continue
            try:
                values = self.engines.stt.detect_languages(item.wav)
            except Exception as exc:  # noqa: BLE001 - Erkennung ist optional
                logger.warning("Spracherkennung (%s) fehlgeschlagen: %s", item.track["role"], exc)
                continue
            ranked = sorted(
                ((normalize_language(code) or "", float(value)) for code, value in values.items()),
                key=lambda entry: entry[1],
                reverse=True,
            )
            for code, _value in ranked:
                if code:
                    return code
        return ""

    def _track_samples(
        self, item: PreparedTrack, cache: dict[str, np.ndarray | None]
    ) -> np.ndarray | None:
        """16-kHz-Samples einer Spur – einmal dekodieren, dann wiederverwenden."""
        track_id = str(item.track["id"])
        if track_id in cache:
            return cache[track_id]
        try:
            samples: np.ndarray | None = load_mono_16k(item.wav)
        except Exception as exc:  # noqa: BLE001 - nur Sprach-Erkennung, nie fatal
            logger.warning("Audio für Sprach-Erkennung nicht lesbar (%s): %s", track_id, exc)
            samples = None
        cache[track_id] = samples
        return samples

    def _annotate_segment_languages(
        self,
        session_id: str,
        transcribed: list[tuple[PreparedTrack, list[TranscriptSegment]]],
        diarization: dict[str, tuple[list[DiarizationTurn], np.ndarray | None]] | None,
        total_ms: int,
    ) -> dict[str, int]:
        """Mehrsprachiger Modus: Sprache je Abschnitt erkennen und setzen.

        Liefert die Häufigkeit je Sprache (für die dominante Sprache der
        Session). Nach ``language_multilingual_max_minutes`` wird abgebrochen,
        damit sehr lange Aufnahmen nicht endlos laufen.
        """
        counts: dict[str, int] = {}
        limit_ms = self.settings.multilingual_limit_ms()
        used_ms = 0
        capped = False
        cache: dict[str, np.ndarray | None] = {
            track_id: entry[1] for track_id, entry in (diarization or {}).items()
        }
        for item, segments in transcribed:
            if not segments:
                continue
            samples = self._track_samples(item, cache)
            if samples is None or not samples.size:
                continue
            for segment in segments:
                if limit_ms > 0 and used_ms >= limit_ms:
                    capped = True
                    break
                start = max(0, int(segment.start * SAMPLE_RATE))
                end = min(samples.size, int(segment.end * SAMPLE_RATE))
                if end - start >= int(0.2 * SAMPLE_RATE):
                    try:
                        code = self.engines.stt.detect_language(samples[start:end], SAMPLE_RATE)
                    except Exception as exc:  # noqa: BLE001 - Erkennung ist optional
                        logger.warning("Sprach-Erkennung (Abschnitt) fehlgeschlagen: %s", exc)
                        code = ""
                    if code:
                        segment.language = code
                        counts[code] = counts.get(code, 0) + 1
                used_ms += int(max(0.0, segment.end - segment.start) * 1000)
            if capped:
                break
        if capped:
            repo.add_event(
                self.db,
                session_id,
                "Mehrsprachige Erkennung nach "
                f"{self.settings.language_multilingual_max_minutes} min abgebrochen – "
                "restliche Abschnitte in der dominanten Sprache.",
                "warning",
            )
        return counts

    async def _postprocess_transcript(
        self,
        session_id: str,
        transcribed: list[tuple[PreparedTrack, list[TranscriptSegment]]],
        language: str,
        stt_options: Any,
    ) -> int:
        """Transkript per LLM nachbearbeiten (Zeichensetzung, offensichtliche Fehler).

        Fehler sind nie fatal: Schlägt ein Aufruf fehl, bleibt der Originaltext.
        """
        if self.llm is None:
            return 0
        repo.update_session(
            self.db,
            session_id,
            stage_message="Transkript wird nachbearbeitet (KI) ...",
            progress=68,
        )
        model = getattr(stt_options, "postprocess_model", "") or ""
        provider = getattr(stt_options, "postprocess_provider", "") or None
        changed = 0
        for _item, segments in transcribed:
            if not segments:
                continue
            try:
                changed += await postprocess_segments(
                    self.llm,
                    self.settings,
                    segments,
                    language=language or "",
                    model=model,
                    provider=provider,
                )
            except Exception as exc:  # noqa: BLE001 - Nachbearbeitung ist optional
                logger.warning("KI-Nachbearbeitung fehlgeschlagen: %s", exc)
        repo.add_event(
            self.db,
            session_id,
            (
                f"KI-Nachbearbeitung: {changed} Abschnitt(e) korrigiert."
                if changed
                else "KI-Nachbearbeitung ohne Änderungen."
            ),
            "info",
        )
        return changed

    async def _refine_speakers(
        self, session_id: str, stt_options: Any, *, language: str, speaker_hint: int = 0
    ) -> None:
        """Sprecher per LLM prüfen: Namen/Rollen erkennen, Stimmen zusammenführen.

        Sichere Vorschläge (ab ``postprocess_min_confidence`` Prozent) werden
        sofort angewendet, unsichere nur als Vorschlag gespeichert. Für das
        Zusammenführen gilt eine eigene, höhere Schwelle
        (``stt_postprocess_merge_min_confidence``), und bei einer vom Nutzer
        vorgegebenen Personenzahl wird nie darunter zusammengeführt. Fehler sind
        nie fatal – das Transkript bleibt in jedem Fall erhalten.
        """
        if self.llm is None:
            return
        rows = repo.list_segments(self.db, session_id)
        clusters = repo.list_clusters(self.db, session_id)
        if not rows or not clusters:
            return
        repo.clear_speaker_suggestions(self.db, session_id)
        repo.update_session(
            self.db,
            session_id,
            stage_message="Sprecher/Namen werden geprüft (KI) ...",
            progress=96,
        )
        try:
            refinement = await analyze_speakers_llm(
                self.llm,
                self.settings,
                rows=rows,
                clusters=clusters,
                language=language or "",
                model=getattr(stt_options, "postprocess_model", "") or "",
                provider=getattr(stt_options, "postprocess_provider", "") or None,
                custom_prompt=self.settings.stt_postprocess_speaker_prompt,
            )
        except Exception as exc:  # noqa: BLE001 - Nachbearbeitung ist optional
            logger.warning("Sprecher-Nachbearbeitung fehlgeschlagen: %s", exc)
            repo.add_event(
                self.db,
                session_id,
                f"KI-Sprecher-Nachbearbeitung fehlgeschlagen ({type(exc).__name__}).",
                "warning",
            )
            return
        if refinement.notice:
            repo.add_event(
                self.db,
                session_id,
                f"KI-Sprecher-Nachbearbeitung übersprungen: {refinement.notice}",
                "warning",
            )
            return
        if refinement.empty:
            repo.add_event(
                self.db,
                session_id,
                "KI-Sprecher-Nachbearbeitung: keine Vorschläge (Modell lieferte "
                "keine verwertbaren Namen/Rollen/Zuordnungen).",
                "info",
            )
            return

        threshold = max(0, min(100, int(getattr(stt_options, "postprocess_min_confidence", 80))))
        # Für das Zusammenführen gilt eine höhere Schwelle – gleiche Stimmen
        # werden nur bei sehr hoher Sicherheit automatisch verschmolzen.
        merge_threshold = max(
            threshold,
            max(0, min(100, int(self.settings.stt_postprocess_merge_min_confidence))),
        )
        # Vom Nutzer erwartete Personenzahl: darunter wird nicht automatisch
        # zusammengeführt, damit aus „3 Personen" nicht am Ende „2" wird.
        min_persons = max(0, int(speaker_hint or 0))
        by_key = {str(cluster["cluster_key"]): cluster for cluster in clusters}
        applied_names = suggested_names = applied_merges = suggested_merges = 0

        # Namen/Rollen zuerst – Merges übernehmen später das Ziel-Label.
        for item in refinement.speakers:
            cluster = by_key.get(item["key"])
            if cluster is None:
                continue
            confidence = int(round(float(item.get("confidence") or 0.0) * 100))
            label = item["name"] or str(cluster.get("label") or item["key"])
            if confidence >= threshold:
                repo.update_cluster(
                    self.db,
                    cluster["id"],
                    label=label,
                    # Vorhandene Rolle behalten, wenn die KI keine liefert.
                    role=item["role"] or str(cluster.get("role") or ""),
                    profile_id=cluster.get("profile_id"),
                )
                applied_names += 1
            else:
                repo.set_cluster_suggestion(
                    self.db,
                    session_id,
                    item["key"],
                    label=label,
                    role=item["role"],
                    confidence=confidence,
                )
                suggested_names += 1

        if refinement.merges:
            for item in refinement.merges:
                # Nach jeder Anwendung frisch laden: Ziel-/Quell-Stimmen können
                # durch vorherige Merges verschwunden sein.
                clusters = repo.list_clusters(self.db, session_id)
                by_key = {str(cluster["cluster_key"]): cluster for cluster in clusters}
                source = by_key.get(item["from"])
                target = by_key.get(item["to"])
                if source is None or target is None:
                    continue
                confidence = int(round(float(item.get("confidence") or 0.0) * 100))
                distinct = {str(cluster["cluster_key"]) for cluster in clusters}
                below_hint = min_persons > 0 and len(distinct) <= min_persons
                if confidence >= merge_threshold and not below_hint:
                    repo.merge_clusters(
                        self.db,
                        session_id=session_id,
                        source_key=item["from"],
                        target_key=item["to"],
                        target_label=repo.speaker_label(
                            str(target.get("label") or item["to"]),
                            str(target.get("role") or ""),
                        ),
                    )
                    applied_merges += 1
                else:
                    repo.add_merge_suggestion(
                        self.db,
                        session_id,
                        source_key=item["from"],
                        target_key=item["to"],
                        confidence=confidence,
                    )
                    suggested_merges += 1

        if refinement.reassignments:
            applied_reassign = suggested_reassign = 0
            for item in refinement.reassignments:
                clusters = repo.list_clusters(self.db, session_id)
                by_key = {str(cluster["cluster_key"]): cluster for cluster in clusters}
                target = by_key.get(item["to"])
                segment = repo.get_segment(self.db, int(item["segment_id"]))
                if target is None or segment is None or segment.get("session_id") != session_id:
                    continue
                confidence = int(round(float(item.get("confidence") or 0.0) * 100))
                if confidence >= threshold:
                    repo.update_segment_speaker(
                        self.db,
                        session_id=session_id,
                        segment_id=int(item["segment_id"]),
                        speaker_key=item["to"],
                        speaker_label=repo.speaker_label(
                            str(target.get("label") or item["to"]),
                            str(target.get("role") or ""),
                        ),
                    )
                    applied_reassign += 1
                else:
                    repo.add_segment_suggestion(
                        self.db,
                        session_id,
                        segment_id=int(item["segment_id"]),
                        target_key=item["to"],
                        confidence=confidence,
                    )
                    suggested_reassign += 1
        else:
            applied_reassign = suggested_reassign = 0

        parts: list[str] = []
        if applied_names:
            parts.append(f"{applied_names} Sprecher benannt")
        if applied_merges:
            parts.append(f"{applied_merges} Stimmen zusammengeführt")
        if applied_reassign:
            parts.append(f"{applied_reassign} Abschnitte umgeordnet")
        suggested_total = suggested_names + suggested_merges + suggested_reassign
        if suggested_total:
            parts.append(f"{suggested_total} Vorschläge")
        if parts:
            repo.add_event(
                self.db,
                session_id,
                "KI-Sprecher-Nachbearbeitung: " + ", ".join(parts) + ".",
            )

    async def _suggest_title(
        self, session_id: str, stt_options: Any, *, language: str
    ) -> None:
        """Aus dem Inhalt einen Titel vorschlagen (nur speichern, nicht setzen).

        Der Vorschlag landet in ``sessions.suggested_title`` und wird im Web unter
        dem Titel mit „Übernehmen/Ablehnen“ angeboten. Fehler sind nie fatal.
        """
        if self.llm is None:
            return
        rows = repo.list_segments(self.db, session_id)
        if not rows:
            return
        try:
            title = await suggest_title(
                self.llm,
                self.settings,
                rows,
                language=language or "",
                model=getattr(stt_options, "postprocess_model", "") or "",
                provider=getattr(stt_options, "postprocess_provider", "") or None,
            )
        except Exception as exc:  # noqa: BLE001 - Titelvorschlag ist optional
            logger.warning("Titelvorschlag fehlgeschlagen (%s)", type(exc).__name__)
            return
        title = (title or "").strip()[:200]
        if not title:
            return
        session = repo.get_session(self.db, session_id)
        if session is None or title == str(session.get("title") or ""):
            return
        repo.update_session(self.db, session_id, suggested_title=title)
        repo.add_event(self.db, session_id, f"Titelvorschlag (KI): „{title}“.")

    def _language_report(
        self,
        session_id: str,
        transcribed: list[tuple[PreparedTrack, list[TranscriptSegment]]],
        requested: str,
        *,
        probabilities: dict[str, float] | None = None,
        per_track: dict[str, dict[str, float]] | None = None,
    ) -> dict[str, Any]:
        """Sprachbericht aus bereits erkannter Sprache bauen und speichern.

        Die Audio-Erkennung selbst läuft schon in der Pipeline (Whisper bzw.
        je Abschnitt); hier wird nur noch der Bericht inkl. Mundart-Einschätzung
        erstellt. Ist die Sprache fest vorgegeben, entfällt jede Erkennung.
        """
        texts = [segment.text for _item, segments in transcribed for segment in segments]
        report = build_report(
            requested=requested,
            probabilities=probabilities or {},
            texts=texts,
            tracks=per_track or {},
        )
        detected = str(report.get("resolved") or "")
        repo.update_session(
            self.db,
            session_id,
            detected_language=detected,
            language_report=json.dumps(report, ensure_ascii=False),
        )
        if detected:
            repo.add_event(
                self.db, session_id, f"Sprache erkannt: {describe_report(report)}"
            )
        return report

    def _prepare_tracks(self, session_id: str) -> list[PreparedTrack]:
        prepared: list[PreparedTrack] = []
        for track in repo.list_tracks(self.db, session_id):
            wav_relative = track.get("wav_path")
            if wav_relative:
                wav = self.storage.resolve(wav_relative)
                if wav.is_file() and wav.stat().st_size > 44:
                    # Engines/ffmpeg brauchen Klartext – transparent entschlüsseln.
                    prepared.append(
                        PreparedTrack(track=track, wav=self.storage.plain_path(wav))
                    )
                    continue
            # Roh-Upload (Container): hier – im Hintergrund-Worker – dekodieren.
            source_relative = track.get("source_path")
            if source_relative:
                source = self.storage.resolve(source_relative)
                if source.is_file() and source.stat().st_size > 0:
                    wav = self.storage.wav_path(session_id, track["id"])
                    plain_source = self.storage.plain_path(source)
                    decoded = decode_to_wav16k(plain_source, wav, self.settings)
                    self.storage.seal_in_place(wav)
                    if decoded.duration_ms <= 0:
                        raise PipelineError("Audio enthält keine Samples.")
                    relative = self.storage.relative(wav)
                    repo.update_track(
                        self.db,
                        track["id"],
                        wav_path=relative,
                        duration_ms=decoded.duration_ms,
                    )
                    prepared.append(
                        PreparedTrack(
                            track={**track, "wav_path": relative, "duration_ms": decoded.duration_ms},
                            wav=self.storage.plain_path(wav),
                        )
                    )
                    continue
            pcm_relative = track.get("pcm_path")
            if not pcm_relative:
                continue
            pcm = self.storage.resolve(pcm_relative)
            if not pcm.is_file() or pcm.stat().st_size == 0:
                continue
            plain_pcm = self.storage.plain_path(pcm)
            sample_rate = int(track.get("sample_rate") or SAMPLE_RATE)
            wav = self.storage.wav_path(session_id, track["id"])
            temp_wav = self.storage.tmp_dir / f"build_{track['id']}.wav"
            try:
                build_wav_from_pcm(plain_pcm, temp_wav, sample_rate)
                self.storage.seal_from(temp_wav, wav)
            finally:
                temp_wav.unlink(missing_ok=True)
            duration_ms = pcm16_duration_ms(plain_pcm.stat().st_size, sample_rate)
            relative = self.storage.relative(wav)
            repo.update_track(self.db, track["id"], wav_path=relative, duration_ms=duration_ms)
            prepared.append(
                PreparedTrack(
                    track={**track, "wav_path": relative, "duration_ms": duration_ms},
                    wav=self.storage.plain_path(wav),
                )
            )
        return prepared

    def _load_profiles(self, session_id: str) -> list[dict[str, Any]]:
        """Voice-Profile des Session-Besitzers (Mandantentrennung)."""
        session = repo.get_session(self.db, session_id) or {}
        owner = session.get("user_id")
        if self.settings.multi_user and not owner:
            return []
        scope = str(owner) if owner else None
        profiles: list[dict[str, Any]] = []
        for row in repo.list_profiles(self.db, user_id=scope):
            try:
                embedding = normalize_voice(self.storage.load_npy(row["embedding_path"]))
            except (OSError, ValueError, TypeError, CryptoError) as exc:
                # Verschlüsselte Datei mit fremdem/fehlendem Master-Key: Profil
                # überspringen, statt die ganze Session scheitern zu lassen.
                logger.warning("Voice-Profil %s nicht lesbar: %s", row["id"], exc)
                continue
            if embedding is None:
                continue
            profiles.append(
                {
                    "id": row["id"],
                    "name": row["name"],
                    "embedding": embedding,
                }
            )
        return profiles

    def _build_rows(
        self,
        session_id: str,
        transcribed: list[tuple[PreparedTrack, list[TranscriptSegment]]],
        speaker_hint: int = 0,
        *,
        use_words: set[str] | None = None,
        diarized: dict[str, tuple[list[DiarizationTurn], np.ndarray | None]] | None = None,
    ) -> tuple[list[dict[str, Any]], bool, bool]:
        """Sprecher erkennen, gruppieren und DB-Zeilen für Segmente/Cluster bauen.

        Ablauf: Diarization je Spur -> Cluster-Embeddings -> Cluster zu Personen
        zusammenführen (gleiche Stimme = gleicher Sprecher) -> kurze Cluster
        glätten -> Namen/Profile zuordnen -> persistieren.

        ``speaker_hint`` ist die vom Nutzer vorgegebene Gesamtzahl der Sprecher
        (0 = automatisch). Bei getrennten Spuren (Mikrofon + System) zählt die
        Mikrofon-Spur als „Ich“, daher wird die Vorgabe für die Fremdspur um
        eins reduziert.

        ``use_words`` sind Track-IDs, für die wort-genaue Zuordnung gewünscht
        ist (nur wirksam, wenn die Transkription Wort-Zeitstempel geliefert hat).
        ``diarized`` enthält bereits (parallel zur Transkription) berechnete
        Sprecher-Turns je Track. Rückgabe: ``(rows, diarization_used, word_used)``.
        """
        rows: list[dict[str, Any]] = []
        drafts: list[ClusterDraft] = []
        diarization_used = False
        word_used = False
        use_words = use_words or set()
        profiles = self._load_profiles(session_id)
        embedding_ready = self.engines.embedding.status().available
        diarization_ready = self.engines.diarization.status().available
        track_hint = self._track_speaker_hint(speaker_hint, transcribed)
        if speaker_hint > 0:
            repo.add_event(
                self.db,
                session_id,
                f"Sprecher-Vorgabe: {speaker_hint} gesamt"
                + (
                    f" -> {track_hint} Stimmen auf der Fremdspur."
                    if track_hint
                    else " (keine diarisierbare Fremdspur – Vorgabe wirkt nur auf System/Datei)."
                ),
            )

        # Alte Cluster entfernen, damit Neuverarbeitung keine Karteileichen hinterlässt.
        repo.delete_clusters(self.db, session_id)

        for item, segments in transcribed:
            track = item.track
            track_id = str(track["id"])
            role = str(track["role"])
            if diarized is not None and track_id in diarized and segments:
                turns, samples = diarized[track_id]
            else:
                turns, samples = self._diarize_track(
                    session_id, item, segments, role, diarization_ready, track_hint
                )
            if turns:
                diarization_used = True
            elif role in DIARIZED_ROLES:
                repo.add_event(
                    self.db,
                    session_id,
                    "Keine Sprechertrennung – alle Stimmen dieser Spur als ein Sprecher geführt.",
                    "info",
                )

            if track_id in use_words and any(segment.words for segment in segments):
                assignments = assign_segments_by_words(segments, turns)
                if turns:
                    word_used = True
            else:
                assignments = assign_speakers(segments, turns)
            if not assignments:
                continue
            audio_by_speaker: dict[str, np.ndarray] = {}
            if turns and samples is not None and embedding_ready:
                try:
                    audio_by_speaker = collect_cluster_audio(
                        assignments, samples, SAMPLE_RATE, turns=turns
                    )
                except ValueError:
                    audio_by_speaker = {}

            for key in ordered_speakers(assignments):
                embedding: np.ndarray | None = None
                audio = audio_by_speaker.get(key)
                if audio is not None and audio.size > 0:
                    try:
                        embedding = normalize_voice(self.engines.embedding.embed(audio, SAMPLE_RATE))
                    except Exception as exc:  # noqa: BLE001
                        logger.warning("Embedding fehlgeschlagen (%s): %s", key, exc)
                member_assignments = [
                    assignment for assignment in assignments if assignment.speaker == key
                ]
                drafts.append(
                    ClusterDraft(
                        track_id=track_id,
                        role=role,
                        key=key,
                        assignments=member_assignments,
                        embedding=embedding,
                        voice_sample_ms=int(audio.size * 1000 / SAMPLE_RATE) if audio is not None else 0,
                    )
                )

        groups = self._group_speakers(drafts, preserve_tracks=bool(track_hint and track_hint > 1))
        matches = self._identify_speakers(groups, profiles)

        labels_used: set[str] = set()
        speaker_number = 0
        for group, match in zip(groups, matches, strict=True):
            group.key = f"S{len(labels_used) + 1}"
            suggested_id = match["id"] if match and match["suggestion"] else None
            if match is not None and not match["suggestion"]:
                base_label = str(match["name"])
                profile_id: str | None = str(match["id"])
            elif group.is_owner:
                base_label = self.settings.owner_label
                profile_id = None
            else:
                speaker_number += 1
                base_label = f"Sprecher {speaker_number}"
                profile_id = None

            label = base_label
            suffix = 2
            while label in labels_used:
                label = f"{base_label} ({suffix})"
                suffix += 1
            labels_used.add(label)

            embedding_path: str | None = None
            if group.embedding is not None:
                target = self.storage.cluster_embedding_path(session_id, group.key)
                try:
                    self.storage.save_npy(target, group.embedding)
                    embedding_path = self.storage.relative(target)
                except (OSError, ValueError) as exc:
                    logger.warning("Embedding konnte nicht gespeichert werden: %s", exc)

            for draft in group.drafts:
                repo.upsert_cluster(
                    self.db,
                    session_id=session_id,
                    track_id=draft.track_id,
                    cluster_key=group.key,
                    label=label,
                    profile_id=profile_id,
                    suggested_profile_id=suggested_id,
                    voice_sample_ms=group.voice_sample_ms,
                    embedding_path=embedding_path,
                    segment_count=len(draft.assignments),
                    duration_ms=draft.duration_ms,
                )
                for assignment in draft.assignments:
                    rows.append(
                        {
                            "track_id": draft.track_id,
                            "start_ms": int(round(assignment.segment.start * 1000)),
                            "end_ms": int(round(assignment.segment.end * 1000)),
                            "text": assignment.segment.text,
                            "speaker_key": group.key,
                            "speaker_label": label,
                            "is_partial": False,
                            "language": assignment.segment.language,
                        }
                    )

        rows.sort(key=lambda row: (row["start_ms"], row["end_ms"]))
        return rows, diarization_used, word_used

    def _start_diarization(
        self,
        session_id: str,
        prepared: list[PreparedTrack],
        track_hint: int | None,
        diarization_ready: bool,
    ) -> dict[str, tuple[Future, np.ndarray, str]]:
        """Sprechertrennung für alle diarisierbaren Spuren anstoßen (nicht blockierend)."""
        pending: dict[str, tuple[Future, np.ndarray, str]] = {}
        if not diarization_ready:
            return pending
        for item in prepared:
            role = str(item.track["role"])
            if role not in DIARIZED_ROLES:
                continue
            track_id = str(item.track["id"])
            try:
                samples = load_mono_16k(item.wav)
            except Exception as exc:  # noqa: BLE001 - Fehler pro Spur protokollieren
                repo.add_event(
                    self.db,
                    session_id,
                    f"Sprechertrennung fehlgeschlagen ({role}): Audio nicht lesbar ({exc})",
                    "warning",
                )
                continue
            if not samples.size:
                continue
            try:
                future = self.engines.diarization.diarize_async(
                    samples, SAMPLE_RATE, num_speakers=track_hint
                )
            except Exception as exc:  # noqa: BLE001
                repo.add_event(
                    self.db,
                    session_id,
                    f"Sprechertrennung fehlgeschlagen ({role}): {exc}",
                    "warning",
                )
                continue
            pending[track_id] = (future, samples, role)
        return pending

    def _collect_diarization(
        self,
        session_id: str,
        pending: dict[str, tuple[Future, np.ndarray, str]],
    ) -> dict[str, tuple[list[DiarizationTurn], np.ndarray | None]]:
        """Ergebnisse der parallel gestarteten Sprechertrennung einsammeln."""
        result: dict[str, tuple[list[DiarizationTurn], np.ndarray | None]] = {}
        for track_id, (future, samples, role) in pending.items():
            try:
                turns = list(future.result())
            except (EngineError, ValueError) as exc:
                repo.add_event(
                    self.db,
                    session_id,
                    f"Sprechertrennung fehlgeschlagen ({role}): {exc}",
                    "warning",
                )
                turns = []
            except Exception as exc:  # noqa: BLE001
                logger.exception("Diarization-Fehler")
                repo.add_event(
                    self.db,
                    session_id,
                    f"Sprechertrennung fehlgeschlagen: {exc}",
                    "warning",
                )
                turns = []
            result[track_id] = (turns, samples)
        return result

    def _transcribe_parallel(
        self,
        session_id: str,
        prepared: list[PreparedTrack],
        language: str | None,
        word_flags: dict[str, bool],
        stt_options: Any,
        detected: list[str] | None,
    ) -> list[tuple[PreparedTrack, list[TranscriptSegment]]]:
        """Mehrere Spuren parallel transkribieren – je Spur eine STT-Instanz.

        faster-whisper-Modelle sind nicht threadsicher; deshalb bekommt jede
        parallele Spur eine eigene Engine (eigener Modell-Cache). Die CPU-Threads
        werden geteilt (``thread_divisor``), damit nicht mehr Kerne belegt werden
        als vorgesehen.
        """
        from concurrent.futures import ThreadPoolExecutor, as_completed

        count = max(1, len(prepared))
        engines = [self.engines.stt] + [self.engines.new_stt() for _ in range(count - 1)]
        results: list[list[TranscriptSegment] | None] = [None] * count

        def _work(index: int, item: PreparedTrack) -> tuple[int, list[TranscriptSegment]]:
            engine = engines[index]
            segments = engine.transcribe(
                item.wav,
                language=language,
                word_timestamps=word_flags.get(str(item.track["id"]), False),
                on_language=(detected.append if detected is not None else None),
                options=stt_options,
                thread_divisor=count,
            )
            return index, segments

        with ThreadPoolExecutor(max_workers=count, thread_name_prefix="smemo-stt") as pool:
            futures = [pool.submit(_work, index, item) for index, item in enumerate(prepared)]
            for future in as_completed(futures):
                try:
                    index, segments = future.result()
                except EngineError as exc:
                    raise PipelineError(f"Spracherkennung fehlgeschlagen: {exc}") from exc
                except Exception as exc:  # noqa: BLE001
                    logger.exception("Unerwarteter STT-Fehler (parallel) bei %s", session_id)
                    raise PipelineError(
                        f"Spracherkennung fehlgeschlagen ({type(exc).__name__}): {exc}"
                    ) from exc
                results[index] = segments
        return [(item, results[index] or []) for index, item in enumerate(prepared)]

    def _stt_progress_callback(
        self,
        session_id: str,
        *,
        base: int,
        span: int,
        total_seconds: float,
        min_interval: float = 0.3,
    ):
        """Callback, der den echten Transkriptions-Fortschritt (Whisper-Zeitstempel) speichert."""
        state = {"last": base, "at": 0.0}

        def _callback(segment: TranscriptSegment) -> None:
            if session_id in self._cancelled:
                # Abgebrochene Aufnahme: kein Fortschritt mehr schreiben.
                return
            try:
                end = float(segment.end)
            except (TypeError, ValueError):
                return
            fraction = max(0.0, min(1.0, end / max(0.1, total_seconds)))
            value = base + int(span * fraction)
            value = max(base, min(base + span, value))
            now = time.monotonic()
            if value <= state["last"] or (now - state["at"]) < min_interval:
                return
            state["last"] = value
            state["at"] = now
            try:
                repo.update_session(self.db, session_id, progress=value)
            except Exception:  # noqa: BLE001 - Fortschritt darf die Pipeline nie stoppen
                logger.debug("Fortschritt konnte nicht gespeichert werden", exc_info=True)

        return _callback

    def _identify_speakers(
        self, groups: list[SpeakerGroup], profiles: list[dict[str, Any]]
    ) -> list[dict | None]:
        """Verhindert auch, dass zwei getrennte Stimmen denselben Namen bekommen."""
        matches: list[dict | None] = []
        claims: dict[str, list[dict]] = {}
        for group in groups:
            group.embedding = combine_embeddings([draft.embedding for draft in group.drafts])
            match = None
            if group.embedding is not None and profiles:
                match = best_profile_match(
                    group.embedding, profiles, self.settings.speaker_match_threshold,
                    sample_ms=group.voice_sample_ms, include_suggestions=True,
                )
                if match and not match["suggestion"]:
                    claims.setdefault(match["id"], []).append(match)
            matches.append(match)
        for candidates in claims.values():
            if len(candidates) < 2:
                continue
            candidates.sort(key=lambda item: item["score"], reverse=True)
            clear = candidates[0]["score"] - candidates[1]["score"] >= PROFILE_MIN_MARGIN
            for item in candidates[1 if clear else 0:]:
                item["suggestion"] = True
        return matches

    def _group_speakers(
        self, drafts: list[ClusterDraft], *, preserve_tracks: bool = False
    ) -> list[SpeakerGroup]:
        """Cluster zu Personen bündeln (gleiche Stimme) und kurze Cluster glätten."""
        if not drafts:
            return []
        groups = merge_drafts(
            drafts, threshold=self.settings.speaker_merge_threshold, preserve_tracks=preserve_tracks
        )
        if not preserve_tracks:
            groups = smooth_groups(groups, min_duration_ms=self.settings.min_speaker_segment_ms)
        groups = [group for group in groups if group.assignments]
        groups.sort(key=lambda group: (group.first_start, -group.duration_ms))
        return groups

    def _track_speaker_hint(
        self,
        speaker_hint: int,
        transcribed: list[tuple[PreparedTrack, list[TranscriptSegment]]],
    ) -> int | None:
        """Leitet aus der Gesamt-Vorgabe die erwartete Clusterzahl der Fremdspur ab.

        Die Mikrofon-Spur gehört der aufnehmenden Person; wird sie mit
        aufgenommen, ist sie in der Gesamtzahl enthalten und wird für die
        verbleibende Fremdspur abgezogen.
        """
        if speaker_hint <= 0:
            return None
        diarized_tracks = sum(
            1 for item, _ in transcribed if str(item.track["role"]) in DIARIZED_ROLES
        )
        if diarized_tracks == 0:
            return None
        has_owner = any(str(item.track["role"]) == "microphone" for item, _ in transcribed)
        if has_owner and diarized_tracks == 1:
            return max(1, speaker_hint - 1)
        return max(1, speaker_hint)

    def _diarize_track(
        self,
        session_id: str,
        prepared: PreparedTrack,
        segments: list[TranscriptSegment],
        role: str,
        diarization_ready: bool,
        num_speakers: int | None = None,
    ) -> tuple[list[DiarizationTurn], np.ndarray | None]:
        """Diarization je Spur; Fehler werden protokolliert, nicht fatal behandelt."""
        if role not in DIARIZED_ROLES or not segments or not diarization_ready:
            return [], None
        try:
            samples = load_mono_16k(prepared.wav)
            turns = self.engines.diarization.diarize(
                samples, SAMPLE_RATE, num_speakers=num_speakers
            )
            return turns, samples
        except (EngineError, ValueError) as exc:
            repo.add_event(
                self.db,
                session_id,
                f"Sprechertrennung fehlgeschlagen ({role}): {exc}",
                "warning",
            )
            return [], None
        except Exception as exc:  # noqa: BLE001
            logger.exception("Diarization-Fehler")
            repo.add_event(
                self.db, session_id, f"Sprechertrennung fehlgeschlagen: {exc}", "warning"
            )
            return [], None

