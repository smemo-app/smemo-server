"""STT-Optionen: Modell, Gerät, Berechnung und Qualität auflösen und prüfen.

Hintergrund: Standardmässig arbeitet Smemo mit ``auto`` – das Modell, das Gerät
(CPU/GPU) und die Berechnung (int8/float16) werden aus der Konfiguration bzw.
der erkannten Hardware abgeleitet. Für **Debug- und Testzwecke** kann pro
Aufnahme (oder als globale Vorgabe) erzwungen werden, mit welchem Modell auf
welchem Gerät gerechnet wird. So ist jederzeit klar, „was mit welchem und
welchem starken Modell“ läuft.

Die Auflösung ist bewusst an einer Stelle gebündelt (:func:`resolve_options`),
damit Pipeline, Engine, API und UI dieselbe Logik nutzen.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from .config import Settings

#: Unterstützte Whisper-Modelle (faster-whisper / CTranslate2).
STT_MODELS: tuple[str, ...] = ("tiny", "base", "small", "medium", "large-v3")
#: ``auto`` leitet das Gerät aus der Hardware ab (CUDA, sonst CPU).
STT_DEVICES: tuple[str, ...] = ("auto", "cpu", "cuda")
#: CTranslate2-Rechenarten. ``auto`` wählt int8 (CPU) bzw. float16 (GPU).
STT_COMPUTE_TYPES: tuple[str, ...] = ("auto", "int8", "int8_float16", "float16", "float32")
#: Vorgefertigte Kombinationen aus Genauigkeit und Geschwindigkeit.
STT_QUALITY_MODES: tuple[str, ...] = ("auto", "fast", "balanced", "accurate")

#: Voreinstellungen je Qualitätsmodus. ``None`` = nicht überschreiben
#: (dann entscheidet die Konfiguration bzw. der Aufrufer).
_QUALITY_PRESETS: dict[str, dict[str, Any]] = {
    "fast": {
        "beam_size": 1,
        "condition_on_previous_text": False,
        "word_timestamps": False,
    },
    "balanced": {
        "beam_size": 3,
        "condition_on_previous_text": False,
        "word_timestamps": None,
    },
    "accurate": {
        "beam_size": 5,
        "condition_on_previous_text": True,
        "word_timestamps": None,
    },
}


@lru_cache(maxsize=1)
def cuda_available() -> bool:
    """Ist eine nutzbare NVIDIA-GPU (CUDA) vorhanden?

    Fragt CTranslate2 (die Laufzeit von faster-whisper). Fehlt das Paket oder
    gibt es keinen Treiber, ist das Ergebnis ``False`` – kein Fehler.

    Hinweis: Das prüft nur, ob der **Treiber** eine GPU meldet – nicht, ob die
    CUDA-Bibliotheken (cuBLAS/cuDNN) vorhanden sind. Dafür :func:`cuda_usable`.
    """
    try:
        import ctranslate2

        return int(ctranslate2.get_cuda_device_count()) > 0
    except Exception:  # noqa: BLE001 - fehlende GPU ist kein Fehlerfall
        return False


def cuda_compute_types() -> tuple[str, ...]:
    """Von CTranslate2 auf der GPU unterstützte Rechenarten (z. B. ``float16``).

    Leer, wenn keine GPU **oder** die CUDA-Bibliotheken (cuBLAS/cuDNN) fehlen.
    Anders als :func:`cuda_available` (nur Treiber) zeigt das, ob Whisper die
    GPU wirklich nutzen kann – der häufigste Grund für einen CPU-Fallback,
    obwohl „CUDA verfügbar“ gemeldet wird.
    """
    try:
        import ctranslate2

        values = ctranslate2.get_supported_compute_types("cuda")
    except Exception:  # noqa: BLE001 - fehlende GPU/Bibliotheken sind kein Fehler
        return ()
    return tuple(sorted(str(value) for value in values))


def cuda_usable() -> bool:
    """Kann Whisper die GPU wirklich nutzen? (CUDA-Bibliotheken vorhanden)"""
    return bool(cuda_compute_types())



def normalize_model(value: str | None, default: str = "small") -> str:
    """Modellname prüfen (``auto``/unbekannt -> ``default``)."""
    key = (value or "").strip().lower()
    if key in STT_MODELS:
        return key
    if key in {"", "auto", "default"}:
        base = (default or "").strip().lower()
        return base if base in STT_MODELS else "small"
    return default if default in STT_MODELS else "small"


def normalize_device(value: str | None, *, cuda: bool | None = None) -> str:
    """Gerät prüfen; ``auto`` -> ``cuda`` wenn verfügbar, sonst ``cpu``."""
    key = (value or "").strip().lower()
    if key in {"cpu", "cuda"}:
        return key
    if key in {"gpu", "nvidia"}:
        key = "cuda"
    if key in {"", "auto", "default"}:
        available = cuda_available() if cuda is None else bool(cuda)
        return "cuda" if available else "cpu"
    return "cpu"


def normalize_compute_type(value: str | None, device: str) -> str:
    """Rechenart prüfen; ``auto`` -> ``float16`` (GPU) bzw. ``int8`` (CPU)."""
    key = (value or "").strip().lower()
    if key in STT_COMPUTE_TYPES and key != "auto":
        return key
    if key in {"", "auto", "default"}:
        return "float16" if device == "cuda" else "int8"
    return "int8"


def normalize_quality(value: str | None, default: str = "auto") -> str:
    key = (value or "").strip().lower()
    if key in STT_QUALITY_MODES:
        return key
    return default if default in STT_QUALITY_MODES else "auto"


@dataclass(slots=True, frozen=True)
class SttOptions:
    """Aufgelöste, sofort nutzbare STT-Parameter einer Aufnahme."""

    model: str = "small"
    device: str = "cpu"
    compute_type: str = "int8"
    beam_size: int = 1
    condition_on_previous_text: bool = False
    # ``None`` = der Aufrufer entscheidet (z. B. nur bei kurzen Aufnahmen).
    word_timestamps: bool | None = None
    vad_min_silence_ms: int = 500
    vad_speech_pad_ms: int = 200
    quality: str = "auto"
    parallel_tracks: bool = False
    #: Zweiter Durchgang: unsichere Abschnitte mit höherem Beam neu transkribieren.
    refine: bool = False
    #: Transkript nach der Erkennung per LLM nachbearbeiten (Zeichensetzung …).
    postprocess: bool = False
    #: Sprecher per LLM nachbearbeiten (Namen/Rollen erkennen, Stimmen zusammenführen).
    postprocess_speakers: bool = False
    #: Modell/Provider der Nachbearbeitung (leer = Standard-Provider/-Modell).
    postprocess_model: str = ""
    postprocess_provider: str = ""
    #: Sicherheit (Prozent) ab der Vorschläge automatisch übernommen werden.
    postprocess_min_confidence: int = 80
    #: ``True``, wenn die Werte nicht aus einer expliziten Nutzer-Vorgabe kamen.
    automatic: bool = True

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _as_bool(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    text = str(value).strip().lower()
    if text in {"1", "true", "yes", "on", "an", "ja"}:
        return True
    if text in {"0", "false", "no", "off", "aus", "nein"}:
        return False
    return default


def _as_int(value: Any, default: int, *, minimum: int = 0, maximum: int = 10_000) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, number))


def parse_overrides(raw: Any) -> dict[str, Any]:
    """Rohe Vorgabe (JSON-String oder Dict) in ein sauberes Dict wandeln.

    Unbekannte Schlüssel werden verworfen; ``None``-Werte gelten als „nicht
    gesetzt“ und fallen auf den ``auto``-Pfad zurück.
    """
    data: Any = raw
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return {}
        try:
            data = json.loads(text)
        except (TypeError, ValueError):
            return {}
    if not isinstance(data, dict):
        return {}
    allowed = {
        "model",
        "device",
        "compute_type",
        "beam_size",
        "condition_on_previous_text",
        "word_timestamps",
        "vad_min_silence_ms",
        "vad_speech_pad_ms",
        "quality",
        "parallel_tracks",
        "refine",
        "postprocess",
        "postprocess_speakers",
        "postprocess_model",
        "postprocess_provider",
        "postprocess_min_confidence",
    }
    return {
        key: value
        for key, value in data.items()
        if key in allowed and value is not None and value != ""
    }


def resolve_options(settings: Settings, overrides: Any = None) -> SttOptions:
    """Vorgaben + ``auto``-Logik zu konkreten :class:`SttOptions` auflösen.

    Reihenfolge je Wert: explizite Vorgabe > Qualitäts-Voreinstellung >
    Konfiguration (``config.json``/``.env``) > Hardware-Empfehlung.
    """
    raw = parse_overrides(overrides)
    automatic = not raw

    device = normalize_device(raw.get("device", settings.whisper_device))
    compute = normalize_compute_type(
        raw.get("compute_type", settings.whisper_compute_type), device
    )
    model = normalize_model(raw.get("model", settings.whisper_model), settings.whisper_model)

    quality = normalize_quality(raw.get("quality", settings.stt_quality_mode))
    preset = _QUALITY_PRESETS.get(quality, {})

    if "beam_size" in raw:
        beam = _as_int(raw["beam_size"], settings.whisper_beam_size, minimum=1, maximum=10)
    elif preset.get("beam_size") is not None:
        beam = int(preset["beam_size"])
    else:
        beam = max(1, int(settings.whisper_beam_size))

    if "condition_on_previous_text" in raw:
        condition = _as_bool(
            raw["condition_on_previous_text"], settings.whisper_condition_on_previous_text
        )
    elif preset.get("condition_on_previous_text") is not None:
        condition = bool(preset["condition_on_previous_text"])
    else:
        condition = bool(settings.whisper_condition_on_previous_text)

    if "word_timestamps" in raw:
        word_ts: bool | None = _as_bool(raw["word_timestamps"], True)
    else:
        word_ts = preset.get("word_timestamps")  # None = Aufrufer entscheidet

    vad_min = _as_int(
        raw.get("vad_min_silence_ms", settings.whisper_vad_min_silence_ms),
        settings.whisper_vad_min_silence_ms,
        minimum=0,
        maximum=10_000,
    )
    vad_pad = _as_int(
        raw.get("vad_speech_pad_ms", settings.whisper_vad_speech_pad_ms),
        settings.whisper_vad_speech_pad_ms,
        minimum=0,
        maximum=2_000,
    )
    parallel = _as_bool(
        raw.get("parallel_tracks"), bool(settings.whisper_parallel_tracks)
    )
    refine = _as_bool(raw.get("refine"), bool(settings.stt_refine))
    postprocess = _as_bool(raw.get("postprocess"), bool(settings.stt_postprocess))
    postprocess_speakers = _as_bool(
        raw.get("postprocess_speakers"), bool(settings.stt_postprocess_speakers)
    )
    postprocess_model = str(
        raw.get("postprocess_model", settings.stt_postprocess_model) or ""
    ).strip()
    postprocess_provider = str(
        raw.get("postprocess_provider", settings.stt_postprocess_provider) or ""
    ).strip()
    postprocess_min_confidence = _as_int(
        raw.get("postprocess_min_confidence", settings.stt_postprocess_min_confidence),
        settings.stt_postprocess_min_confidence,
        minimum=0,
        maximum=100,
    )

    return SttOptions(
        model=model,
        device=device,
        compute_type=compute,
        beam_size=beam,
        condition_on_previous_text=condition,
        word_timestamps=word_ts,
        vad_min_silence_ms=vad_min,
        vad_speech_pad_ms=vad_pad,
        quality=quality,
        parallel_tracks=parallel,
        refine=refine,
        postprocess=postprocess,
        postprocess_speakers=postprocess_speakers,
        postprocess_model=postprocess_model,
        postprocess_provider=postprocess_provider,
        postprocess_min_confidence=postprocess_min_confidence,
        automatic=automatic,
    )


def describe(options: SttOptions) -> str:
    """Kurztext für Log/Anzeige, z. B. ``small · cuda/float16 · beam 3 · genau``."""
    parts = [options.model, f"{options.device}/{options.compute_type}"]
    if options.beam_size > 1:
        parts.append(f"beam {options.beam_size}")
    if options.condition_on_previous_text:
        parts.append("Kontext")
    if options.quality != "auto":
        parts.append(options.quality)
    if options.refine:
        parts.append("2. Durchgang")
    if options.postprocess:
        parts.append("KI-Nachbearbeitung")
    if options.postprocess_speakers:
        parts.append("Sprecher-Nachbearbeitung")
    if options.automatic:
        parts.append("auto")
    return " · ".join(parts)


def installed_models(settings: Settings) -> list[str]:
    """Bereits vorhandene Whisper-Modelle im Modellordner (für die UI)."""
    root = Path(settings.whisper_dir)
    found: list[str] = []
    for name in STT_MODELS:
        if (root / name).is_dir() or any(root.glob(f"*{name}*")):
            found.append(name)
    return found


def recommended_model(settings: Settings) -> str:
    """Hardware-basiert empfohlenes Whisper-Modell (nur Anzeige).

    Berücksichtigt RAM/VRAM (:mod:`app.hardware`) und ob die GPU (CUDA)
    tatsächlich nutzbar ist. Die Empfehlung ändert **nichts** von selbst –
    der Admin wählt das Modell; hier wird nur die passende Wahl vorgeschlagen.
    Fehler werden still ignoriert (die Anzeige ist optional).
    """
    try:
        from .hardware import detect, stt_recommendation

        return str(stt_recommendation(detect(), cuda=cuda_usable())["model"])
    except Exception:  # noqa: BLE001 - Empfehlung ist optional
        return ""


def catalog(settings: Settings) -> dict[str, Any]:
    """Auswahllisten + Vorgaben für die Web-UI (Debug/Test)."""
    default = resolve_options(settings)
    return {
        "models": list(STT_MODELS),
        "devices": list(STT_DEVICES),
        "compute_types": list(STT_COMPUTE_TYPES),
        "quality_modes": list(STT_QUALITY_MODES),
        "cuda_available": cuda_available(),
        "cuda_compute_types": list(cuda_compute_types()),
        "cuda_usable": cuda_usable(),
        "installed_models": installed_models(settings),
        "recommended_model": recommended_model(settings),
        "configured_model": normalize_model(settings.whisper_model, settings.whisper_model),
        "default": default.as_dict(),
        "default_label": describe(default),
    }


__all__ = [
    "STT_COMPUTE_TYPES",
    "STT_DEVICES",
    "STT_MODELS",
    "STT_QUALITY_MODES",
    "SttOptions",
    "catalog",
    "cuda_available",
    "cuda_compute_types",
    "cuda_usable",
    "describe",
    "installed_models",
    "normalize_compute_type",
    "normalize_device",
    "normalize_model",
    "normalize_quality",
    "parse_overrides",
    "recommended_model",
    "resolve_options",
]
