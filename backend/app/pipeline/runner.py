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
from ..languages import build_report, describe_report, normalize_language
from ..profiles import normalize_voice
from ..storage import Storage
from ..utils import utcnow_iso
from .analysis import AnalysisService
from .rag import RAGService
from .speaker_groups import (
    ClusterDraft,
    SpeakerGroup,
    combine_embeddings,
    merge_drafts,
    smooth_groups,
)
from .speakers import (
    PROFILE_MIN_MARGIN,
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
    ) -> None:
        self.settings = settings
        self.storage = storage
        self.db = db
        self.engines = engines
        self.analysis = analysis
        self.rag = rag
        # CPU-intensive Schritte laufen in einem eigenen, gedrosselten Thread,
        # damit Event-Loop und Web-UI während der Verarbeitung bedienbar bleiben.
        self._owns_worker = worker is None
        self.worker = worker or PipelineWorker(
            keep_free_cores=settings.pipeline_cpu_cores_reserved,
            low_priority=settings.pipeline_low_priority,
        )
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task] = set()

    # -- Öffentliche API -----------------------------------------------------
    def start(self, session_id: str) -> asyncio.Task:
        """Startet die Pipeline im Hintergrund (serialisiert über einen Lock)."""
        task = asyncio.create_task(self.run(session_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    def shutdown(self) -> None:
        """Gibt den Arbeits-Thread frei (nur, wenn der Runner ihn selbst erzeugt hat)."""
        if self._owns_worker:
            self.worker.shutdown()

    async def run(self, session_id: str) -> None:
        completed = False
        async with self._lock:
            try:
                await self._run(session_id)
                completed = True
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

    # -- Schritte ------------------------------------------------------------
    async def _run(self, session_id: str) -> None:
        session = repo.get_session(self.db, session_id)
        if session is None:
            return
        language = normalize_language(session.get("language") or "") or None
        speaker_hint = max(0, int(session.get("speaker_count") or 0))
        repo.add_event(self.db, session_id, "Pipeline gestartet.")
        repo.update_session(
            self.db,
            session_id,
            status="preparing",
            stage_message="Audio wird vorbereitet ...",
            progress=3,
            error="",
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

        transcribed: list[tuple[PreparedTrack, list[TranscriptSegment]]] = []
        track_count = max(1, len(prepared))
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
            try:
                segments = await self.worker.run(
                    self.engines.stt.transcribe,
                    item.wav,
                    language=language,
                    on_segment=on_segment,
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

        repo.update_session(
            self.db,
            session_id,
            stage_message="Sprache wird erkannt ...",
            progress=69,
        )
        await self.worker.run(self._language_report, session_id, transcribed, language or "")

        repo.update_session(
            self.db,
            session_id,
            status="diarizing",
            stage_message="Sprecher werden erkannt und zugeordnet ...",
            progress=70,
        )
        rows, diarization_used = await self.worker.run(
            self._build_rows, session_id, transcribed, speaker_hint
        )

        repo.update_session(
            self.db, session_id, progress=92, stage_message="Ergebnisse werden gespeichert ..."
        )
        repo.delete_segments(self.db, session_id)
        repo.insert_segments(self.db, session_id, rows)
        repo.update_session(
            self.db,
            session_id,
            status="completed",
            stage_message="",
            error="",
            progress=100,
            duration_ms=total_ms,
            diarization_used=int(diarization_used),
            completed_at=utcnow_iso(),
        )
        repo.add_event(
            self.db,
            session_id,
            f"Fertig: {len(rows)} Segmente"
            + (" (mit Sprechertrennung)." if diarization_used else "."),
        )

        if self.settings.auto_analyze_template:
            try:
                await self.analysis.create(session_id, self.settings.auto_analyze_template)
            except KeyError as exc:
                repo.add_event(
                    self.db, session_id, f"Auto-Analyse nicht gestartet: {exc}", "warning"
                )

    def _language_report(
        self,
        session_id: str,
        transcribed: list[tuple[PreparedTrack, list[TranscriptSegment]]],
        requested: str,
    ) -> dict[str, Any]:
        """Sprachen je Spur erkennen, Dialekt einschätzen und speichern.

        Die Audio-Erkennung (Whisper) liefert Sprachwahrscheinlichkeiten; die
        Mundart-Einschätzung (Deutsch vs. Schweizerdeutsch) läuft zusätzlich über
        typische Wortmarker im Transkript. Fehler sind nie fatal.
        """
        probabilities: dict[str, float] = {}
        per_track: dict[str, dict[str, float]] = {}
        for item, segments in transcribed:
            if not segments:
                continue
            role = str(item.track["role"])
            try:
                values = self.engines.stt.detect_languages(item.wav)
            except Exception as exc:  # noqa: BLE001 - Erkennung ist optional
                logger.warning("Spracherkennung (%s) fehlgeschlagen: %s", role, exc)
                continue
            if not values:
                continue
            per_track[role] = {str(code): float(value) for code, value in values.items()}
            for code, value in per_track[role].items():
                probabilities[code] = max(probabilities.get(code, 0.0), value)

        texts = [segment.text for _item, segments in transcribed for segment in segments]
        report = build_report(
            requested=requested,
            probabilities=probabilities,
            texts=texts,
            tracks=per_track,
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
    ) -> tuple[list[dict[str, Any]], bool]:
        """Sprecher erkennen, gruppieren und DB-Zeilen für Segmente/Cluster bauen.

        Ablauf: Diarization je Spur -> Cluster-Embeddings -> Cluster zu Personen
        zusammenführen (gleiche Stimme = gleicher Sprecher) -> kurze Cluster
        glätten -> Namen/Profile zuordnen -> persistieren.

        ``speaker_hint`` ist die vom Nutzer vorgegebene Gesamtzahl der Sprecher
        (0 = automatisch). Bei getrennten Spuren (Mikrofon + System) zählt die
        Mikrofon-Spur als „Ich“, daher wird die Vorgabe für die Fremdspur um
        eins reduziert.
        """
        rows: list[dict[str, Any]] = []
        drafts: list[ClusterDraft] = []
        diarization_used = False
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
                        }
                    )

        rows.sort(key=lambda row: (row["start_ms"], row["end_ms"]))
        return rows, diarization_used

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

