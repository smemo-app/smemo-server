"""Speech-to-Text über faster-whisper (lokal, CPU oder CUDA).

Wichtig: Wir übergeben **numpy-Arrays** an ``model.transcribe``. faster-whisper
dekodiert Dateipfade intern mit PyAV; PyAV hat in neueren Versionen den Parameter
``metadata_errors`` entfernt, den faster-whisper 1.2.x noch übergibt
(``TypeError: open() got an unexpected keyword argument 'metadata_errors'``).
Da unsere Pipeline ohnehin 16-kHz-mono-WAVs erzeugt, dekodieren wir selbst
(``load_mono_16k``) und umgehen PyAV vollständig.

Zusätzlich kann je Aufruf eine :class:`~app.stt.SttOptions` übergeben werden
(Modell/Gerät/Berechnung/Qualität). Das ist primär für Debug- und Testzwecke
gedacht; die Modelle werden je Konfiguration zwischengespeichert, damit ein
Wechsel von Modell oder Gerät keine bereits geladenen Modelle verwirft.
"""

from __future__ import annotations

import logging
import os
import threading
from collections.abc import Callable
from pathlib import Path

import numpy as np

from ..audio import load_mono_16k
from ..config import Settings
from ..languages import initial_prompt, normalize_language, whisper_language
from ..stt import SttOptions, describe, resolve_options
from .base import EngineError, EngineStatus, TranscriptSegment, Word

logger = logging.getLogger(__name__)


def _extract_words(raw: object) -> list[Word]:
    items = getattr(raw, "words", None) or ()
    words: list[Word] = []
    for item in items:
        text = str(getattr(item, "word", "") or "").strip()
        if not text:
            continue
        try:
            start = float(getattr(item, "start", 0.0) or 0.0)
            end = float(getattr(item, "end", 0.0) or 0.0)
        except (TypeError, ValueError):
            continue
        if end <= start:
            continue
        words.append(Word(start=start, end=end, text=text))
    return words


def _raw_float(raw: object, name: str) -> float | None:
    """Numerisches Attribut robust lesen (z. B. ``avg_logprob``)."""
    value = getattr(raw, name, None)
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _info_language(info: object) -> str:
    """Erkannte Sprache aus dem ``info``-Objekt lesen (Objekt oder Dict)."""
    if info is None:
        return ""
    value = info.get("language") if isinstance(info, dict) else getattr(info, "language", None)
    return str(value or "").strip().lower()


class FasterWhisperSTT:
    """Kapselt faster-whisper inkl. Lazy-Loading und Modell-Cache.

    Das Modell wird erst beim ersten Transkript geladen (Startzeit!) und liegt
    im gemounteten Modell-Volume (``SMEMO_WHISPER_DOWNLOAD_ROOT``). Modelle
    werden je (Modell, Gerät, Berechnung, Threads) zwischengespeichert.
    """

    name = "faster_whisper"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        # Test-Seam / Einzelmodell: ist ``_model`` gesetzt, wird es bevorzugt.
        self._model = None
        self._models: dict[tuple[str, str, str, int], object] = {}
        self._model_lock = threading.Lock()
        self._transcribe_lock = threading.Lock()
        # Tatsächlich genutztes Gerät (kann bei cuda-Fehler auf cpu zurückfallen).
        self._effective_device = ""
        self._effective_compute = ""
        self._fallback_reason = ""

    @property
    def effective_device(self) -> str:
        return self._effective_device or resolve_options(self.settings).device

    @property
    def effective_compute(self) -> str:
        return self._effective_compute or resolve_options(self.settings).compute_type

    @property
    def fallback_reason(self) -> str:
        """Grund, warum von CUDA auf CPU zurückgefallen wurde (leer = keiner)."""
        return self._fallback_reason

    def status(self) -> EngineStatus:
        try:
            import faster_whisper  # noqa: F401
        except Exception as exc:  # noqa: BLE001
            return EngineStatus(
                self.name,
                False,
                f"faster-whisper nicht installiert ({exc.__class__.__name__}).",
                "stt",
            )
        options = resolve_options(self.settings)
        detail = (
            f"Modell '{options.model}' "
            f"({self.effective_device}/{self.effective_compute}, "
            f"{self.cpu_threads()} Threads)"
        )
        if self._fallback_reason:
            detail += f" – GPU nicht verfügbar, Fallback auf CPU ({self._fallback_reason})"
        return EngineStatus(self.name, True, detail, "stt")

    def cpu_threads(self, divisor: int = 1) -> int:
        """CPU-Threads für CTranslate2 – lässt Platz für Server/Web-UI.

        ``whisper_cpu_threads`` > 0 gewinnt. Sonst bleiben die für den Server
        reservierten Kerne (``pipeline_cpu_cores_reserved``) unberührt; ohne
        diese Drosselung würde Whisper alle Kerne belegen und die Oberfläche
        wäre während der Transkription nicht mehr erreichbar.

        ``divisor`` teilt die Threads auf, wenn mehrere Modelle parallel laufen
        (getrennte Spuren, ``whisper_parallel_tracks``).
        """
        divisor = max(1, int(divisor))
        configured = int(self.settings.whisper_cpu_threads or 0)
        if configured > 0:
            return max(1, configured // divisor)
        total = int(os.cpu_count() or 1)
        reserved = max(0, int(self.settings.pipeline_cpu_cores_reserved))
        return max(1, (total - reserved) // divisor)

    def _build_model(self, options: SttOptions, threads: int, device: str, compute: str):
        from faster_whisper import WhisperModel

        return WhisperModel(
            options.model,
            device=device,
            compute_type=compute,
            cpu_threads=threads,
            download_root=str(self.settings.whisper_dir),
        )

    def _load_model(self, options: SttOptions | None = None, *, divisor: int = 1):
        opts = options or resolve_options(self.settings)
        # Test-Seam: ein fest injiziertes Modell gewinnt immer.
        if self._model is not None:
            return self._model
        threads = self.cpu_threads(divisor)
        key = (opts.model, opts.device, opts.compute_type, threads)
        with self._model_lock:
            cached = self._models.get(key)
            if cached is not None:
                self._effective_device = opts.device
                self._effective_compute = opts.compute_type
                return cached
            try:
                model = self._build_model(opts, threads, opts.device, opts.compute_type)
            except Exception as exc:  # noqa: BLE001
                if opts.device != "cuda":
                    raise EngineError(
                        f"Whisper-Modell '{opts.model}' konnte "
                        f"nicht geladen werden: {exc}"
                    ) from exc
                # GPU angefordert, aber (noch) nicht nutzbar: lieber weiter mit
                # CPU arbeiten als den gesamten Dienst zu blockieren.
                logger.warning("CUDA nicht verfügbar (%s) – Fallback auf CPU/int8.", exc)
                self._fallback_reason = str(exc)
                fallback_key = (opts.model, "cpu", "int8", threads)
                cached_fallback = self._models.get(fallback_key)
                if cached_fallback is not None:
                    self._effective_device = "cpu"
                    self._effective_compute = "int8"
                    return cached_fallback
                try:
                    model = self._build_model(opts, threads, "cpu", "int8")
                except Exception as fallback_exc:  # noqa: BLE001
                    raise EngineError(
                        f"Whisper-Modell '{opts.model}' konnte "
                        f"nicht geladen werden: {exc} / Fallback CPU: {fallback_exc}"
                    ) from fallback_exc
                self._models[fallback_key] = model
                self._effective_device = "cpu"
                self._effective_compute = "int8"
                return model
            self._models[key] = model
            self._effective_device = opts.device
            self._effective_compute = opts.compute_type
            return model

    def transcribe(
        self,
        wav_path: Path,
        *,
        language: str | None = None,
        on_segment: Callable[[TranscriptSegment], None] | None = None,
        word_timestamps: bool = False,
        on_language: Callable[[str], None] | None = None,
        options: SttOptions | None = None,
        thread_divisor: int = 1,
    ) -> list[TranscriptSegment]:
        opts = options or resolve_options(self.settings)
        model = self._load_model(opts, divisor=thread_divisor)
        requested_language = normalize_language(language or self.settings.whisper_language or "")
        whisper_code = whisper_language(requested_language)
        prompt = initial_prompt(requested_language, self.settings.whisper_initial_prompt)

        try:
            audio = load_mono_16k(Path(wav_path))
        except ValueError as exc:
            raise EngineError(f"Audio konnte nicht gelesen werden: {exc}") from exc
        if audio.size == 0:
            raise EngineError(f"Audiodatei enthält keine Samples: {Path(wav_path).name}")

        # Wort-Zeitstempel: die Vorgabe der Option gewinnt, sonst entscheidet
        # der Aufrufer (z. B. nur bei kurzen Aufnahmen).
        want_words = opts.word_timestamps if opts.word_timestamps is not None else bool(word_timestamps)

        segments: list[TranscriptSegment] = []
        # faster-whisper-Objekte sind nicht threadsicher -> Aufrufe serialisieren.
        with self._transcribe_lock:
            try:
                iterator, info = model.transcribe(
                    audio,
                    language=whisper_code,
                    initial_prompt=prompt,
                    beam_size=max(1, int(opts.beam_size)),
                    vad_filter=True,
                    vad_parameters={
                        "min_silence_duration_ms": int(opts.vad_min_silence_ms),
                        "speech_pad_ms": int(opts.vad_speech_pad_ms),
                    },
                    condition_on_previous_text=bool(opts.condition_on_previous_text),
                    word_timestamps=bool(want_words),
                )
                # Kostenlose Sprach-Erkennung: Whisper bestimmt die Sprache ohnehin.
                if whisper_code is None and on_language is not None:
                    detected = _info_language(info)
                    if detected:
                        on_language(detected)
                for raw in iterator:
                    text = (raw.text or "").strip()
                    if not text:
                        continue
                    words = _extract_words(raw) if want_words else []
                    segment = TranscriptSegment(float(raw.start), float(raw.end), text, words)
                    segment.avg_logprob = _raw_float(raw, "avg_logprob")
                    segment.no_speech_prob = _raw_float(raw, "no_speech_prob")
                    segments.append(segment)
                    if on_segment is not None:
                        on_segment(segment)
                # Zweiter Durchgang: unsichere Abschnitte gezielt verbessern.
                if opts.refine and segments:
                    self._refine(
                        model, audio, segments, whisper_code, prompt, want_words, opts
                    )
            except TypeError as exc:  # z. B. inkompatible faster-whisper-Version
                raise EngineError(
                    "faster-whisper akzeptiert kein numpy-Array mehr – bitte "
                    f"'faster-whisper>=1.0,<1.3' installieren ({exc})."
                ) from exc
            except Exception as exc:  # noqa: BLE001 - Fehler mit Kontext weiterreichen
                logger.exception("faster-whisper-Transkription fehlgeschlagen")
                raise EngineError(f"Transkription fehlgeschlagen: {exc}") from exc
        return segments

    def _refine(
        self,
        model,
        audio: np.ndarray,
        segments: list[TranscriptSegment],
        whisper_code: str | None,
        prompt: str | None,
        want_words: bool,
        opts: SttOptions,
    ) -> None:
        """Unsichere Abschnitte mit höherem Beam erneut transkribieren.

        Läuft **innerhalb** des Transkriptions-Locks (das Modell ist nicht
        threadsicher). Ein Abschnitt gilt als unsicher, wenn ``avg_logprob``
        unter ``stt_refine_min_logprob`` liegt oder der Stille-Anteil hoch ist.
        Nur ein *besserer* neuer Wert ersetzt den alten Text.
        """
        rate = 16_000
        threshold = float(self.settings.stt_refine_min_logprob)
        improved = 0
        for segment in segments:
            if segment.avg_logprob is None:
                continue
            if segment.avg_logprob >= threshold and (segment.no_speech_prob or 0.0) <= 0.6:
                continue
            start = max(0, int(segment.start * rate))
            end = min(int(audio.size), int(segment.end * rate))
            if end - start < int(0.3 * rate):
                continue
            try:
                iterator, _info = model.transcribe(
                    audio[start:end],
                    language=whisper_code,
                    initial_prompt=prompt,
                    beam_size=max(int(opts.beam_size), 5),
                    vad_filter=True,
                    condition_on_previous_text=True,
                    word_timestamps=bool(want_words),
                )
                candidates = [item for item in iterator if (item.text or "").strip()]
            except Exception as exc:  # noqa: BLE001 - Verfeinerung ist optional
                logger.warning("Zweiter Durchgang fehlgeschlagen: %s", exc)
                continue
            if not candidates:
                continue
            best = max(
                candidates, key=lambda item: _raw_float(item, "avg_logprob") or -9.9
            )
            best_score = _raw_float(best, "avg_logprob")
            if best_score is not None and best_score > (segment.avg_logprob or -9.9):
                segment.text = (best.text or "").strip()
                if want_words:
                    segment.words = _extract_words(best)
                segment.avg_logprob = best_score
                segment.no_speech_prob = _raw_float(best, "no_speech_prob")
                improved += 1
        if improved:
            logger.info("Zweiter Durchgang: %d Abschnitt(e) verbessert.", improved)

    # -- Spracherkennung -----------------------------------------------------
    def detect_language(self, samples: np.ndarray, sample_rate: int) -> str:
        """Sprache eines kurzen Audioabschnitts (für den mehrsprachigen Modus).

        Nutzt höchstens die ersten 30 s des Abschnitts – das entspricht dem
        Fenster, das Whisper für seine eigene Erkennung verwendet.
        """
        audio = np.asarray(samples, dtype=np.float32)
        if audio.size == 0:
            return ""
        window = 30 * int(sample_rate or 16_000)
        if window > 0 and audio.size > window:
            audio = audio[:window]
        model = self._load_model(resolve_options(self.settings))
        with self._transcribe_lock:
            try:
                values = self._detect_window(model, audio)
            except Exception as exc:  # noqa: BLE001 - Erkennung ist optional
                logger.warning("Sprach-Erkennung (Abschnitt) fehlgeschlagen: %s", exc)
                return ""
        if not values:
            return ""
        return max(values, key=values.__getitem__)

    def detect_languages(self, wav_path: Path) -> dict[str, float]:
        """Sprachwahrscheinlichkeiten über bis zu drei 30-s-Fenster.

        Whisper liefert je Fenster den wahrscheinlichsten Code; pro Code wird das
        Maximum über alle Fenster genommen. Fehler sind hier nie fatal – die
        Transkription bleibt das Wichtigste.
        """
        try:
            audio = load_mono_16k(Path(wav_path))
        except ValueError as exc:
            logger.warning("Spracherkennung: Audio nicht lesbar (%s)", exc)
            return {}
        if audio.size == 0:
            return {}
        model = self._load_model(resolve_options(self.settings))
        probabilities: dict[str, float] = {}
        with self._transcribe_lock:
            for chunk in self._language_windows(audio):
                try:
                    values = self._detect_window(model, chunk)
                except Exception as exc:  # noqa: BLE001 - Erkennung ist optional
                    logger.warning("Spracherkennung fehlgeschlagen: %s", exc)
                    return probabilities
                for code, probability in values.items():
                    probabilities[code] = max(
                        probabilities.get(code, 0.0), float(probability)
                    )
        return probabilities

    @staticmethod
    def _language_windows(audio: np.ndarray, window_seconds: int = 30) -> list[np.ndarray]:
        """Anfang, Mitte und Ende der Aufnahme (max. 3 Fenster à 30 s)."""
        window = window_seconds * 16_000
        if audio.size <= window:
            return [audio]
        starts = [0, max(0, (audio.size - window) // 2), audio.size - window]
        return [audio[start : start + window] for start in dict.fromkeys(starts)]

    def _detect_window(self, model, chunk: np.ndarray) -> dict[str, float]:
        detect = getattr(model, "detect_language", None)
        if detect is not None:
            try:
                return self._unpack_detection(detect(audio=chunk, vad_filter=True))
            except TypeError:
                return self._unpack_detection(detect(chunk))
        _segments, info = model.transcribe(
            chunk,
            language=None,
            beam_size=1,
            vad_filter=True,
            condition_on_previous_text=False,
        )
        code = str(getattr(info, "language", "") or "")
        probability = float(getattr(info, "language_probability", 0.0) or 0.0)
        return {code: probability} if code else {}

    @staticmethod
    def _unpack_detection(result: object) -> dict[str, float]:
        """Verschiedene Rückgabeformen von ``detect_language`` vereinheitlichen."""
        if isinstance(result, dict):
            return {str(code): float(value) for code, value in result.items()}
        if isinstance(result, (tuple, list)):
            if len(result) >= 3 and isinstance(result[2], (dict, list, tuple)):
                entries = result[2]
                if isinstance(entries, dict):
                    return {str(code): float(value) for code, value in entries.items()}
                return {str(code): float(probability) for code, probability in entries}
            if len(result) >= 2 and isinstance(result[0], str):
                return {str(result[0]): float(result[1])}
        return {}

    # -- Diagnose ------------------------------------------------------------
    def describe_current(self, options: SttOptions | None = None) -> str:
        """Kurztext der aktiven Konfiguration (für Log/Status)."""
        return describe(options or resolve_options(self.settings))
