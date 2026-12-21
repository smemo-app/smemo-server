"""Einstellungen (``config.json``): Schema, Laden, Prüfen, Speichern.

Die Datei enthält **keine Secrets** – Token und API-Keys bleiben in ``.env``.
Der Launcher zeigt diese Felder als Formular (Button „Einstellungen“).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .paths import project_root

CONFIG_FILENAME = "config.json"


@dataclass(frozen=True, slots=True)
class SettingField:
    key: str
    label: str
    group: str
    kind: str = "text"  # text | int | float | bool | choice
    default: Any = ""
    choices: tuple[str, ...] = ()
    minimum: float | None = None
    maximum: float | None = None
    help: str = ""


GROUPS: tuple[str, ...] = ("Modelle", "Sprecher", "KI-Auswertung", "Limits", "System")

FIELDS: tuple[SettingField, ...] = (
    # -- Modelle -------------------------------------------------------------
    SettingField(
        "stt_engine",
        "Transkription",
        "Modelle",
        "choice",
        "faster_whisper",
        ("faster_whisper", "mock"),
        help="faster_whisper = echte Transkription, mock = Platzhalter (Tests).",
    ),
    SettingField(
        "whisper_model",
        "Whisper-Modell",
        "Modelle",
        "choice",
        "small",
        ("tiny", "base", "small", "medium", "large-v3"),
        help="Größer = genauer, aber langsamer und mehr Speicher.",
    ),
    SettingField(
        "whisper_device",
        "Gerät",
        "Modelle",
        "choice",
        "cpu",
        ("cpu", "cuda"),
        help="cuda nur mit NVIDIA-GPU und passendem Docker-Support.",
    ),
    SettingField(
        "whisper_compute_type",
        "Rechen-Typ",
        "Modelle",
        "choice",
        "int8",
        ("int8", "int8_float16", "float16", "float32"),
        help="int8 = schnell/CPU, float16/float32 = genauer (GPU).",
    ),
    SettingField(
        "whisper_language",
        "Sprache",
        "Modelle",
        "choice",
        "",
        ("", "de", "gsw", "en", "fr", "it", "es"),
        help="Leer = automatisch erkennen. gsw = Schweizerdeutsch (Mundart).",
    ),
    SettingField(
        "whisper_beam_size",
        "Beam-Size",
        "Modelle",
        "int",
        1,
        minimum=1,
        maximum=10,
        help="1 = schnell, höher = etwas genauer.",
    ),
    SettingField(
        "stt_quality_mode",
        "Qualitätsmodus",
        "Modelle",
        "choice",
        "auto",
        ("auto", "fast", "balanced", "accurate"),
        help=(
            "Paket aus Genauigkeit/Geschwindigkeit: fast = schnell, "
            "accurate = Beam 5 + Kontext. auto = übrige Einstellungen."
        ),
    ),
    SettingField(
        "whisper_condition_on_previous_text",
        "Kontext vorheriger Segmente",
        "Modelle",
        "bool",
        False,
        help="Etwas langsamer, dafür konsistenter (weniger Wiederholungen).",
    ),
    SettingField(
        "whisper_initial_prompt",
        "Startprompt",
        "Modelle",
        "text",
        "",
        help="Eigennamen/Fachbegriffe, die Whisper kennen soll (leer = aus).",
    ),
    SettingField(
        "whisper_vad_min_silence_ms",
        "VAD Stille ab (ms)",
        "Modelle",
        "int",
        500,
        minimum=0,
        maximum=10000,
        help="Ab dieser Stillenlänge wird getrennt (VAD).",
    ),
    SettingField(
        "whisper_vad_speech_pad_ms",
        "VAD Sprache-Puffer (ms)",
        "Modelle",
        "int",
        200,
        minimum=0,
        maximum=2000,
        help="Füllt Wortanfänge etwas auf, damit nichts abgeschnitten wird.",
    ),
    SettingField(
        "whisper_parallel_tracks",
        "Spuren parallel",
        "Modelle",
        "bool",
        False,
        help=(
            "Mikrofon- und Systemspur gleichzeitig transkribieren "
            "(mehrere Kerne/GPU; mehr Speicher)."
        ),
    ),
    SettingField(
        "whisper_live_model",
        "Modell für Live-Vorschau",
        "Modelle",
        "choice",
        "",
        ("", "tiny", "base", "small", "medium", "large-v3"),
        help="Leer = Hauptmodell. Kleiner = flüssigere Vorschau während der Aufnahme.",
    ),
    SettingField(
        "stt_refine",
        "Zweiter Durchgang",
        "Modelle",
        "bool",
        False,
        help=(
            "Unsichere Abschnitte (niedrige Konfidenz) mit höherem Beam neu "
            "transkribieren. Genauer, etwas langsamer."
        ),
    ),
    SettingField(
        "stt_refine_min_logprob",
        "Zweiter Durchgang ab Logprob",
        "Modelle",
        "float",
        -1.0,
        minimum=-10.0,
        maximum=0.0,
        help="Abschnitte unter diesem Wert gelten als unsicher (Standard -1.0).",
    ),
    SettingField(
        "stt_postprocess",
        "KI-Nachbearbeitung",
        "Modelle",
        "bool",
        True,
        help=(
            "Transkript per LLM nachbearbeiten (Zeichensetzung, offensichtliche "
            "Fehler). Standard: an (pro Aufnahme abwählbar). Kostet Zeit; benötigt "
            "ein erreichbares Modell."
        ),
    ),
    SettingField(
        "stt_postprocess_batch_size",
        "Nachbearbeitung: Abschnitte je Aufruf",
        "Modelle",
        "int",
        20,
        minimum=1,
        maximum=200,
    ),
    SettingField(
        "stt_postprocess_max_segments",
        "Nachbearbeitung: max. Abschnitte",
        "Modelle",
        "int",
        200,
        minimum=1,
        maximum=100000,
    ),
    SettingField(
        "stt_postprocess_prompt",
        "Nachbearbeitung: Zusatz-Prompt",
        "Modelle",
        "text",
        "",
        help="Eigene Anweisung an das LLM (leer = Standard).",
    ),
    SettingField(
        "stt_postprocess_speakers",
        "Sprecher-Nachbearbeitung (KI)",
        "Modelle",
        "bool",
        True,
        help=(
            "Nach der Sprecher-Erkennung Namen/Rollen bestimmen und gleiche Stimmen "
            "zusammenführen. Standard: an (pro Aufnahme abwählbar). Kostet Zeit; "
            "benötigt ein erreichbares Modell."
        ),
    ),
    SettingField(
        "stt_postprocess_model",
        "Nachbearbeitung: Modell",
        "Modelle",
        "text",
        "",
        help="LLM-Modell nur für die Nachbearbeitung (leer = Standard-Modell). Im Web-Admin-Panel als Liste wählbar.",
    ),
    SettingField(
        "stt_postprocess_provider",
        "Nachbearbeitung: Provider",
        "Modelle",
        "text",
        "",
        help="LLM-Provider nur für die Nachbearbeitung (leer = Standard-Provider).",
    ),
    SettingField(
        "stt_postprocess_min_confidence",
        "Nachbearbeitung: Auto-Übernahme ab (%)",
        "Modelle",
        "int",
        80,
        minimum=0,
        maximum=100,
        help="Ab dieser Sicherheit übernimmt die KI Vorschläge automatisch, sonst werden sie nur vorgeschlagen.",
    ),
    SettingField(
        "stt_postprocess_merge_min_confidence",
        "Nachbearbeitung: Stimmen zusammenführen ab (%)",
        "Modelle",
        "int",
        92,
        minimum=0,
        maximum=100,
        help=(
            "Höhere Schwelle nur fürs Zusammenführen gleicher Stimmen. Zusätzlich "
            "wird nie unter die vom Nutzer angegebene Personenzahl zusammengeführt."
        ),
    ),
    SettingField(
        "stt_postprocess_speaker_prompt",
        "Nachbearbeitung: Sprecher-Prompt",
        "Modelle",
        "text",
        "",
        help="Eigene Anweisung für die Sprecher-Nachbearbeitung (leer = Standard).",
    ),
    # -- Sprecher ------------------------------------------------------------
    SettingField(
        "diarization_engine",
        "Sprechertrennung",
        "Sprecher",
        "choice",
        "sherpa_onnx",
        ("sherpa_onnx", "none", "mock"),
        help="none = aus, sherpa_onnx = Modelle aus models/sherpa.",
    ),
    SettingField(
        "diarization_num_speakers",
        "Erwartete Sprecher",
        "Sprecher",
        "int",
        -1,
        minimum=-1,
        maximum=20,
        help="-1 = automatisch; sonst feste Zahl (inkl. dir).",
    ),
    SettingField(
        "diarization_threshold",
        "Segment-Schwelle",
        "Sprecher",
        "float",
        0.5,
        minimum=0.05,
        maximum=0.95,
        help="Empfindlichkeit der Sprach-/Sprecher-Segmentierung.",
    ),
    SettingField(
        "speaker_match_threshold",
        "Profil-Schwelle",
        "Sprecher",
        "float",
        0.62,
        minimum=0.0,
        maximum=1.0,
        help="Ab wann eine Stimme einem gemerkten Profil zugeordnet wird.",
    ),
    SettingField(
        "speaker_merge_threshold",
        "Zusammenführen",
        "Sprecher",
        "float",
        0.72,
        minimum=0.0,
        maximum=1.0,
        help="Niedriger = eher gleiche Person, höher = strenger.",
    ),
    SettingField(
        "min_speaker_segment_ms",
        "Mindestlänge (ms)",
        "Sprecher",
        "int",
        800,
        minimum=0,
        maximum=10000,
        help="Kürzere Abschnitte werden dem nächsten Sprecher zugeordnet.",
    ),
    SettingField(
        "owner_label",
        "Name der aufnehmenden Person",
        "Sprecher",
        "text",
        "Ich",
        help="Label für die Mikrofon-Spur.",
    ),
    SettingField(
        "speaker_word_alignment",
        "Wort-genaue Zuordnung",
        "Sprecher",
        "choice",
        "auto",
        ("auto", "always", "never"),
        help=(
            "auto = nur kurze Aufnahmen wort-genau (wer sagt was), "
            "always = immer, never = immer schnell."
        ),
    ),
    SettingField(
        "speaker_word_alignment_max_minutes",
        "Wort-genau bis (min)",
        "Sprecher",
        "int",
        30,
        minimum=1,
        maximum=1440,
        help="Ab dieser Aufnahmelänge nutzt auto den schnellen Modus.",
    ),
    SettingField(
        "language_multilingual_max_minutes",
        "Mehrsprachig bis (min)",
        "Sprecher",
        "int",
        180,
        minimum=1,
        maximum=1440,
        help=(
            "Obergrenze der mehrsprachigen Erkennung (Sprache je Abschnitt). "
            "Danach fallen restliche Abschnitte auf die dominante Sprache zurück."
        ),
    ),
    # -- KI-Auswertung -------------------------------------------------------
    SettingField(
        "llm_backend",
        "LLM-Backend",
        "KI-Auswertung",
        "choice",
        "ollama",
        ("ollama", "openai", "mock"),
        help="ollama = lokal, openai = OpenAI-kompatibel, mock = ohne KI.",
    ),
    SettingField(
        "llm_provider",
        "Standard-Provider",
        "KI-Auswertung",
        "text",
        "local",
        help="local = Ollama, sonst der Name des Remote-Providers.",
    ),
    SettingField(
        "ollama_model",
        "Ollama-Modell",
        "KI-Auswertung",
        "text",
        "llama3.1:8b",
        help="Wird beim Einrichten automatisch geladen.",
    ),
    SettingField(
        "ollama_timeout_seconds",
        "Ollama-Timeout (s)",
        "KI-Auswertung",
        "float",
        3600.0,
        minimum=10.0,
        maximum=86400.0,
        help="Zeitlimit je Anfrage; Standard 3600 s = 1 Stunde.",
    ),
    SettingField(
        "ollama_num_ctx",
        "Kontextgröße",
        "KI-Auswertung",
        "int",
        8192,
        minimum=512,
        maximum=131072,
        help="Größer = mehr Text pro Anfrage, mehr RAM.",
    ),
    SettingField(
        "ollama_temperature",
        "Temperatur",
        "KI-Auswertung",
        "float",
        0.2,
        minimum=0.0,
        maximum=2.0,
        help="0 = sachlich, höher = kreativer.",
    ),
    SettingField(
        "remote_llm_name",
        "Remote-Name",
        "KI-Auswertung",
        "text",
        "remote",
    ),
    SettingField(
        "remote_llm_url",
        "Remote-URL",
        "KI-Auswertung",
        "text",
        "",
        help="OpenAI-kompatibel, z. B. https://openrouter.ai/api/v1",
    ),
    SettingField(
        "remote_llm_model",
        "Remote-Modell",
        "KI-Auswertung",
        "text",
        "",
    ),
    SettingField(
        "remote_llm_timeout_seconds",
        "Remote-Timeout (s)",
        "KI-Auswertung",
        "float",
        180.0,
        minimum=10.0,
        maximum=3600.0,
    ),
    SettingField(
        "allow_remote_llm",
        "Remote-LLM erlauben",
        "KI-Auswertung",
        "bool",
        False,
        help="Transkripte würden den Rechner verlassen – nur bewusst aktivieren.",
    ),
    SettingField(
        "transcript_max_chars",
        "Max. Transkript-Zeichen",
        "KI-Auswertung",
        "int",
        60000,
        minimum=1000,
        maximum=1000000,
    ),
    # -- Limits --------------------------------------------------------------
    SettingField(
        "max_upload_mb",
        "Max. Upload (MB)",
        "Limits",
        "int",
        500,
        minimum=1,
        maximum=10000,
    ),
    SettingField(
        "max_chunk_mb",
        "Max. Chunk (MB)",
        "Limits",
        "int",
        8,
        minimum=1,
        maximum=64,
    ),
    SettingField(
        "allowed_audio_extensions",
        "Erlaubte Endungen",
        "Limits",
        "text",
        "wav,mp3,m4a,flac,ogg,oga,opus,webm,aac,wma,mp4,aiff",
        help="Kommagetrennt, ohne Punkt.",
    ),
    SettingField(
        "capture_session_ttl_minutes",
        "Aufnahme-TTL (min)",
        "Limits",
        "int",
        180,
        minimum=1,
        maximum=10080,
    ),
    SettingField(
        "temp_ttl_minutes",
        "Temp-TTL (min)",
        "Limits",
        "int",
        60,
        minimum=1,
        maximum=10080,
    ),
    SettingField(
        "encrypt_fields",
        "DB-Texte verschlüsseln",
        "Limits",
        "bool",
        True,
        help=(
            "Transkripte, Analysen, Titel und Sprecher-Labels in SQLite versiegeln "
            "(Stufe 3). Altbestand bleibt lesbar."
        ),
    ),
    SettingField(
        "mock_pipeline",
        "Demo-Modus (mock)",
        "Limits",
        "bool",
        False,
        help="Erzeugt Platzhalter-Transkripte ohne Modelle – nur zum Testen.",
    ),
    # -- System --------------------------------------------------------------
    SettingField(
        "pipeline_cpu_cores_reserved",
        "Freie CPU-Kerne",
        "System",
        "int",
        1,
        minimum=0,
        maximum=64,
        help=(
            "So viele Kerne bleiben für Oberfläche/Server frei, während Audio "
            "verarbeitet wird. Zu hoch = langsamere Transkription."
        ),
    ),
    SettingField(
        "pipeline_low_priority",
        "Verarbeitung mit niedriger Priorität",
        "System",
        "bool",
        True,
        help="Hält die Oberfläche auch bei voller Auslastung bedienbar (Windows/Linux).",
    ),
    SettingField(
        "whisper_cpu_threads",
        "Whisper-Threads",
        "System",
        "int",
        0,
        minimum=0,
        maximum=128,
        help="0 = automatisch (alle Kerne minus der freien).",
    ),
)

DEFAULTS: dict[str, Any] = {field.key: field.default for field in FIELDS}
FIELDS_BY_KEY: dict[str, SettingField] = {field.key: field for field in FIELDS}


def config_path(root: Path | None = None) -> Path:
    base = Path(root) if root is not None else project_root()
    return base / CONFIG_FILENAME


def field_groups() -> dict[str, list[SettingField]]:
    grouped: dict[str, list[SettingField]] = {group: [] for group in GROUPS}
    for field in FIELDS:
        grouped.setdefault(field.group, []).append(field)
    return grouped


def read_raw(path: Path | None = None, root: Path | None = None) -> dict[str, Any]:
    """``config.json`` roh lesen; Fehler als ``ValueError`` mit Klartext."""
    target = Path(path) if path is not None else config_path(root)
    if not target.is_file():
        return {}
    try:
        payload = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"{target.name} ist kein gültiges JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"{target.name} muss ein JSON-Objekt sein.")
    return payload


def load_config(root: Path | None = None) -> dict[str, Any]:
    """Defaults + Werte aus der Datei (ungültige Werte fallen auf Defaults)."""
    values: dict[str, Any] = dict(DEFAULTS)
    try:
        raw = read_raw(root=root)
    except ValueError:
        return values
    for key, value in raw.items():
        name = str(key).strip().lower()
        field = FIELDS_BY_KEY.get(name)
        if field is None:
            continue
        try:
            values[name] = coerce(field, value)
        except ValueError:
            values[name] = field.default
    return values


def coerce(field: SettingField, raw: Any) -> Any:
    """Wert prüfen/umwandeln; wirft ``ValueError`` mit verständlichem Text."""
    if field.kind == "bool":
        if isinstance(raw, bool):
            return raw
        if isinstance(raw, (int, float)):
            return bool(raw)
        text = str(raw).strip().lower()
        if text in {"true", "1", "ja", "yes", "on"}:
            return True
        if text in {"false", "0", "nein", "no", "off", ""}:
            return False
        raise ValueError("Bitte Ja/Nein wählen.")
    if field.kind == "int":
        try:
            number: float = float(str(raw).strip().replace(",", "."))
        except (TypeError, ValueError):
            raise ValueError("Bitte eine ganze Zahl eingeben.") from None
        _check_range(field, number)
        return int(number)
    if field.kind == "float":
        try:
            number = float(str(raw).strip().replace(",", "."))
        except (TypeError, ValueError):
            raise ValueError("Bitte eine Zahl eingeben.") from None
        _check_range(field, number)
        return number
    text = "" if raw is None else str(raw).strip()
    if field.kind == "choice" and text and text not in field.choices:
        raise ValueError("Erlaubt: " + ", ".join(field.choices))
    return text


def _check_range(field: SettingField, number: float) -> None:
    if field.minimum is not None and number < field.minimum:
        raise ValueError(f"Mindestens {field.minimum:g}.")
    if field.maximum is not None and number > field.maximum:
        raise ValueError(f"Höchstens {field.maximum:g}.")


def save_config(values: dict[str, Any], root: Path | None = None) -> Path:
    """Alle Felder prüfen und als ``config.json`` schreiben."""
    target = config_path(root)
    cleaned = {
        field.key: coerce(field, values.get(field.key, field.default)) for field in FIELDS
    }
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(cleaned, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return target


def ensure_config(root: Path | None = None) -> tuple[Path, bool]:
    """``config.json`` mit Defaults anlegen, falls sie fehlt."""
    target = config_path(root)
    if target.is_file():
        return target, False
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(DEFAULTS, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return target, True


def read_value(config: dict[str, Any], key: str) -> Any:
    """Einzelwert aus einem geladenen Konfig-Dict (mit Default-Fallback)."""
    return config.get(key, DEFAULTS.get(key))


__all__ = [
    "CONFIG_FILENAME",
    "DEFAULTS",
    "FIELDS",
    "FIELDS_BY_KEY",
    "GROUPS",
    "SettingField",
    "coerce",
    "config_path",
    "ensure_config",
    "field_groups",
    "load_config",
    "read_raw",
    "read_value",
    "save_config",
]
