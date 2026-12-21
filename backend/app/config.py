"""Zentrale Konfiguration.

Alle Werte kommen aus Umgebungsvariablen mit Prefix ``SMEMO_`` oder aus einer
``.env``-Datei. Es gibt bewusst **keine** hartcodierten Secrets.
"""

from __future__ import annotations

import json
import logging
import os
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from pydantic import field_validator
from pydantic_settings import (
    BaseSettings,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

logger = logging.getLogger(__name__)

__version__ = "0.4.0"

# Einstellungen liegen in config.json (kein Secret). Pfad überschreibbar über
# SMEMO_CONFIG_FILE; ein leerer Wert deaktiviert die Datei (z. B. in Tests).
CONFIG_FILE_ENV = "SMEMO_CONFIG_FILE"
CONFIG_DIR_ENV = "SMEMO_CONFIG_DIR"
DEFAULT_CONFIG_FILE = "config.json"


def resolve_config_file() -> Path | None:
    """Pfad zur ``config.json`` (oder ``None``, wenn nicht vorhanden/gewünscht).

    Reihenfolge:
    1. ``SMEMO_CONFIG_DIR`` – Ordner, der ``config.json`` (und ``.env``) enthält
       (z. B. per Docker-Volume gebunden); hat Vorrang, wenn die Datei existiert.
    2. ``SMEMO_CONFIG_FILE`` – expliziter Dateipfad (leerer Wert = deaktiviert).
    3. ``config.json`` im aktuellen Arbeitsverzeichnis.
    """
    config_dir = os.environ.get(CONFIG_DIR_ENV, "").strip()
    if config_dir:
        candidate = Path(config_dir).expanduser() / DEFAULT_CONFIG_FILE
        if not candidate.is_absolute():
            candidate = Path.cwd() / candidate
        if candidate.is_file():
            return candidate
    raw = os.environ.get(CONFIG_FILE_ENV)
    if raw is not None and not raw.strip():
        return None
    candidate = Path(raw.strip()) if raw and raw.strip() else Path(DEFAULT_CONFIG_FILE)
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    return candidate if candidate.is_file() else None


def persist_config_values(values: dict[str, Any]) -> Path | None:
    """Geänderte Einstellungen in die vorhandene ``config.json`` schreiben.

    Die Werte werden mit dem bestehenden Inhalt zusammengeführt (Merge), damit
    Kommentare/Reihenfolge-fremde Schlüssel erhalten bleiben. Existiert keine
    ``config.json``, passiert nichts – dann bleiben die Werte nur im Speicher
    (bzw. müssen über ``.env``/Launcher gesetzt werden).
    """
    target = resolve_config_file()
    if target is None:
        return None
    try:
        payload = json.loads(target.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        payload = {}
    if not isinstance(payload, dict):
        payload = {}
    payload.update({key: value for key, value in values.items() if value is not None})
    try:
        target.write_text(
            json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
    except OSError as exc:
        logger.warning("config.json konnte nicht geschrieben werden (%s): %s", target, exc)
        return None
    return target


class JsonConfigSource(PydanticBaseSettingsSource):
    """Liest Einstellungen aus ``config.json`` (flache Schlüssel = Feldnamen).

    Präzedenz: Init-Argumente > Umgebungsvariablen > ``.env`` > ``config.json``
    > Defaults. So bleiben Port/Token/Secrets in der Umgebung und Einstellungen
    in der JSON-Datei.
    """

    def __init__(self, settings_cls: type[BaseSettings], path: Path) -> None:
        super().__init__(settings_cls)
        self.path = path

    def get_field_value(self, field: Any, field_name: str) -> tuple[Any, str, bool]:
        # Die Datei wird komplett in __call__ gelesen.
        return None, field_name, False

    def __call__(self) -> dict[str, Any]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8-sig"))
        except (OSError, ValueError) as exc:
            logger.warning("config.json nicht lesbar (%s): %s", self.path, exc)
            return {}
        if not isinstance(payload, dict):
            logger.warning("config.json muss ein JSON-Objekt sein: %s", self.path)
            return {}
        allowed = set(self.settings_cls.model_fields)
        values: dict[str, Any] = {}
        for key, value in payload.items():
            name = str(key).strip()
            if name.upper().startswith("SMEMO_"):
                name = name[6:]
            name = name.lower()
            if name in allowed:
                values[name] = value
        return values


DEFAULT_AUDIO_EXTENSIONS: tuple[str, ...] = (
    "wav",
    "mp3",
    "m4a",
    "flac",
    "ogg",
    "oga",
    "opus",
    "webm",
    "aac",
    "wma",
    "mp4",
    "aiff",
)


def _empty_to_none(value: object) -> object:
    if isinstance(value, str) and not value.strip():
        return None
    return value


def _current_ids() -> tuple[str, str]:
    """UID/GID des laufenden Prozesses (unter Windows nicht verfügbar)."""
    getuid = getattr(os, "getuid", None)
    getgid = getattr(os, "getgid", None)
    uid = str(getuid()) if callable(getuid) else "?"
    gid = str(getgid()) if callable(getgid) else "?"
    return uid, gid


def describe_directory_problem(directory: Path, exc: OSError) -> str:
    """Aus einem Rechtefehler eine verständliche Anleitung machen.

    Typischer Fall: ``./data`` ist ein Bind-Mount vom Host und gehört dem
    Benutzer am Desktop, der Container läuft aber als UID 10001 – dann scheitert
    ``mkdir`` mit „Permission denied“ und das Backend startet nicht.
    """
    uid, gid = _current_ids()
    lines = [
        "Smemo kann die Datenordner nicht anlegen – das Backend startet deshalb nicht.",
        f"Ordner:  {directory}",
        f"Fehler:  {exc.strerror or exc} (errno {exc.errno})",
        f"Prozess: UID {uid}, GID {gid}",
    ]
    # Nächstes vorhandenes Verzeichnis zeigt, wem der Mount gehört.
    probe = directory
    for _ in range(6):
        try:
            info = probe.stat()
        except OSError:
            if probe.parent == probe:
                break
            probe = probe.parent
            continue
        lines.append(
            f"Vorhanden: {probe} (UID {info.st_uid}, GID {info.st_gid}, "
            f"Modus {oct(info.st_mode & 0o777)})"
        )
        break
    lines.extend(
        [
            "",
            "Lösung (empfohlen): Container mit dem Host-Benutzer starten –",
            "  SMEMO_RUN_UID/SMEMO_RUN_GID in .env setzen (macht ./scripts/pre-install.sh",
            "  automatisch) und danach:  docker compose up -d --force-recreate",
            "Alternative: Ordner übereignen:",
            "  sudo chown -R $(id -u):$(id -g) data models",
        ]
    )
    return "\n".join(lines)


class Settings(BaseSettings):
    """Laufzeitkonfiguration (einmal pro Prozess ausgewertet)."""

    model_config = SettingsConfigDict(
        env_prefix="SMEMO_",
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- Netzwerk -----------------------------------------------------------
    host: str = "127.0.0.1"
    port: int = 8080
    enable_docs: bool = False
    # Erlaubt den dokumentierten Standard-Login ``admin``/``admin``. Ohne diese
    # Option wird beim ersten Start ein ZUFÄLLIGES Startpasswort erzeugt und in
    # ``<data>/initial-admin-password.txt`` (Rechte 0600) abgelegt.
    allow_default_admin: bool = False
    # Brute-Force-Schutz (Kontosperre): nach N Fehlversuchen wird das Konto für
    # X Minuten gesperrt (serverseitig erzwungen).
    login_max_failed_attempts: int = 5
    login_lock_minutes: int = 10
    # Rate-Limit für Login-/Auth-Endpunkte (pro Client-IP/Zeitfenster).
    auth_rate_limit_attempts: int = 10
    auth_rate_limit_window_seconds: int = 300
    # Globales DDoS-Rate-Limit: erlaubte Anfragen je Client-IP im Zeitfenster
    # (0 = aus). Statik und Healthcheck sind ausgenommen.
    request_rate_limit_attempts: int = 300
    request_rate_limit_window_seconds: int = 60

    # --- Control Panel (Plan 10) --------------------------------------------
    # Zertifikat über die Web-Steuerung erneuern erlauben.
    allow_tls_renew: bool = True
    # Ablage der TLS-Zertifikate (Caddy liest daraus).
    certs_dir: Path = Path("certs")
    # Optionaler Befehl, der nach der Zertifikatserneuerung den Proxy neu lädt
    # (z. B. "docker compose restart caddy"). Leer = nur Hinweis zurückgeben.
    tls_reload_command: str = ""

    # --- RAG-Chat über Transkripte (Plan 03) --------------------------------
    # Aktiviert die Kontextnutzung im Chat (Retrieval über Transkripte).
    rag_enabled: bool = False
    # Embedding-Modell (Ollama), z. B. nomic-embed-text.
    rag_embedding_model: str = "nomic-embed-text"
    # Anzahl der einbezogenen Transkript-Stellen.
    rag_top_k: int = 10
    # Obergrenze für den eingebetteten Kontext (Zeichen).
    rag_max_context_chars: int = 12_000
    # Chunk-Größe beim Einbetten (Zeichen).
    rag_chunk_chars: int = 500
    # Kontext-Modus für den Chat:
    #  * ``auto``      – Retrieval (Embeddings), wenn aktiv/verfügbar, sonst Volltext
    #  * ``retrieval`` – nur Embedding-Retrieval (braucht ein Embedding-Modell)
    #  * ``full``      – immer den ganzen Transkript-Text der Aufnahmen mitgeben
    # Volltext braucht KEIN Embedding-Modell und funktioniert mit jedem Chat-Modell.
    rag_mode: str = "auto"

    # --- Netzwerk/TLS (LAN-Betrieb) -----------------------------------------
    # Öffentliche Adresse hinter TLS, z. B. ``https://smemo.lan:8443``.
    # Leer = reiner Loopback-Betrieb (http://127.0.0.1:8080).
    public_origin: str = ""
    # Zusätzlich erlaubte ``Host``-Header (kommagetrennt), z. B.
    # ``smemo.lan,192.168.1.20``. Der Host aus ``public_origin`` gilt immer.
    allowed_hosts: str = ""
    # Cookies immer mit ``Secure``-Flag (''auto'' = nur bei HTTPS).
    cookie_secure: str = "auto"  # auto | always
    # HSTS in Sekunden (0 = aus). Nur mit TLS sinnvoll.
    hsts_seconds: int = 0

    # --- Storage ------------------------------------------------------------
    data_dir: Path = Path("data")
    models_dir: Path = Path("models")
    max_upload_mb: int = 500
    max_chunk_mb: int = 8
    allowed_audio_extensions: str = ",".join(DEFAULT_AUDIO_EXTENSIONS)
    capture_session_ttl_minutes: int = 180
    temp_ttl_minutes: int = 60
    ffmpeg_binary: str = "ffmpeg"
    ffprobe_binary: str = "ffprobe"

    # --- Speech-to-Text -----------------------------------------------------
    stt_engine: str = "faster_whisper"  # faster_whisper | mock
    whisper_model: str = "small"
    whisper_device: str = "cpu"
    whisper_compute_type: str = "int8"
    whisper_language: str = ""
    whisper_beam_size: int = 1
    # Eigener Startprompt (Eigennamen/Fachbegriffe). Leer = nur Mundart-Prompt.
    whisper_initial_prompt: str = ""
    whisper_download_root: Path | None = None
    # CPU-Threads für CTranslate2. 0 = automatisch (alle Kerne minus der für den
    # Server reservierten), damit die Web-UI während der Transkription bedienbar bleibt.
    whisper_cpu_threads: int = 0
    # Qualitätsmodus für die Transkription (auto|fast|balanced|accurate).
    # ``auto`` nutzt die übrigen Einstellungen; die Modi setzen Beam-Size,
    # Kontextnutzung und Wort-Zeitstempel als Paket (siehe ``app/stt.py``).
    stt_quality_mode: str = "auto"
    # Kontext vorheriger Segmente mitrechnen: etwas langsamer, dafür konsistenter
    # (weniger Wiederholungen/Halluzinationen). Nur im Modus ``accurate`` automatisch an.
    whisper_condition_on_previous_text: bool = False
    # VAD: Stille erst ab dieser Dauer als Trenner werten und Sprache etwas
    # „auffüllen“, damit Wortanfänge nicht abgeschnitten werden.
    whisper_vad_min_silence_ms: int = 500
    whisper_vad_speech_pad_ms: int = 200
    # Getrennte Spuren (Mikrofon + System) parallel transkribieren. Nur sinnvoll
    # mit mehreren Kernen/GPU; standardmässig aus (Ressourcen-schonend).
    whisper_parallel_tracks: bool = False
    # Modell nur für die Live-Vorschau (leer = Hauptmodell). Kleiner = flüssiger.
    whisper_live_model: str = ""
    # Zweiter Durchgang: unsichere Abschnitte (niedrige avg_logprob) mit höherem
    # Beam neu transkribieren. Etwas langsamer, dafür genauer. Standard: aus.
    stt_refine: bool = False
    stt_refine_min_logprob: float = -1.0
    # Transkript nach der Erkennung per LLM nachbearbeiten (Zeichensetzung,
    # Füllwörter, offensichtliche ASR-Fehler). Standard: an (pro Aufnahme
    # abwählbar); kostet Zeit und benötigt ein erreichbares Modell.
    stt_postprocess: bool = True
    stt_postprocess_batch_size: int = 20
    stt_postprocess_max_segments: int = 200
    stt_postprocess_prompt: str = ""
    # KI-Nachbearbeitung der Sprecher: Namen/Rollen erkennen und gleiche Stimmen
    # zusammenführen. Läuft nach der Sprecher-Erkennung (eigener Durchlauf,
    # Standard: an, pro Aufnahme abwählbar).
    stt_postprocess_speakers: bool = True
    # Modell/Provider für die Nachbearbeitung (leer = Standard-Provider/-Modell).
    # Das Modell wird im Web-Admin-Panel aus den bereits geladenen Modellen gewählt.
    stt_postprocess_model: str = ""
    stt_postprocess_provider: str = ""
    # Ab dieser Sicherheit (Prozent) übernimmt die KI Vorschläge automatisch,
    # darunter werden sie nur als Vorschlag gespeichert.
    stt_postprocess_min_confidence: int = 80
    # Zusammenführen von Stimmen ist heikler als Umbenennen: hier gilt eine
    # höhere Schwelle, damit nur sehr sichere Merges automatisch angewendet
    # werden. Zusätzlich wird nie unter die vom Nutzer angegebene Personenzahl
    # zusammengeführt (sonst würde aus „3 Personen" am Ende „2").
    stt_postprocess_merge_min_confidence: int = 92
    # Eigene Anweisung für die Sprecher-Nachbearbeitung (leer = Standard).
    stt_postprocess_speaker_prompt: str = ""

    # --- Sprechererkennung --------------------------------------------------
    diarization_engine: str = "sherpa_onnx"  # sherpa_onnx | none | mock
    diarization_model_dir: Path | None = None
    diarization_num_speakers: int = -1
    diarization_threshold: float = 0.5
    speaker_match_threshold: float = 0.62
    # Cluster mit ähnlichen Embeddings werden zu einer Person zusammengeführt
    # (gleiche Stimme in mehreren Abschnitten/Spuren -> ein Sprecher).
    speaker_merge_threshold: float = 0.72
    # Sehr kurze Cluster (Räuspern, einzelnes Wort) werden dem zeitlich nächsten
    # Sprecher derselben Spur zugeschlagen.
    min_speaker_segment_ms: int = 800
    owner_label: str = "Ich"
    # Wort-genaue Sprecherzuordnung („wer sagt was“): ``auto`` = bei kurzen
    # Aufnahmen wort-genau, ``always`` = immer, ``never`` = nie (schnell).
    # Wort-Zeitstempel kosten ~15–30 % STT-Zeit und greifen nur bei diarisierten
    # Spuren mit verfügbarem Diarization-Modell.
    speaker_word_alignment: str = "auto"
    # Ab dieser Aufnahmelänge schaltet ``auto`` auf den schnellen Modus um.
    speaker_word_alignment_max_minutes: int = 30
    # Obergrenze für die mehrsprachige Erkennung (Sprache je Abschnitt). Darüber
    # wird die Erkennung abgebrochen und die restlichen Abschnitte fallen auf die
    # dominante Sprache zurück. Default: 3 Stunden.
    language_multilingual_max_minutes: int = 180

    # --- LLM ----------------------------------------------------------------
    llm_backend: str = "ollama"  # ollama | openai | mock (Default-Provider-Typ)
    llm_provider: str = "local"  # Name des Standard-Providers
    ollama_url: str = "http://127.0.0.1:11434"
    ollama_model: str = "llama3.1:8b"
    # Zeitlimit je LLM-Anfrage (Sekunden). Standard: 1 Stunde – große Modelle
    # und lange Transkripte brauchen oft deutlich länger als 5 Minuten.
    # Änderbar in config.json (``ollama_timeout_seconds``). Die Umgebung
    # ``SMEMO_OLLAMA_TIMEOUT_SECONDS`` wirkt nur, wenn sie im Container ankommt
    # (z. B. eigener Compose-Eintrag) – so bleibt config.json maßgeblich.
    ollama_timeout_seconds: float = 3600.0
    ollama_num_ctx: int = 8192
    ollama_temperature: float = 0.2
    # Zweiter, OpenAI-kompatibler Provider (z. B. OpenRouter, LM Studio, vLLM).
    # API-Key ausschließlich über Umgebung/.env – nie im Code.
    remote_llm_url: str = ""
    remote_llm_model: str = ""
    remote_llm_api_key: str = ""
    remote_llm_name: str = "remote"
    remote_llm_timeout_seconds: float = 180.0
    allow_remote_llm: bool = False
    transcript_max_chars: int = 60_000

    # --- Task-Modell-Zuordnung (on the fly änderbar) ------------------------
    # Welches Modell erledigt welche Aufgabe? Pro Aufgabe lässt sich
    # Provider + Modell festlegen (z. B. tagging -> llama3.1:8b).
    # Geändert per PATCH /api/llm/tasks, sofort wirksam, in config.json
    # persistiert. Leer = falls-back auf ollama_model.
    task_model_map: str = "{}"
    # Defaults pro Standort/Ort. admin wählt über location, welche Map gilt.
    task_defaults: str = "{}"
    # Aktiver Standort, dessen task_defaults als Basis gelten (leer = globale
    # task_model_map ohne Standort-Defaults).
    task_location: str = ""
    # Modelle, die im Chat auswählbar sind (JSON-Liste von Modellnamen).
    # Leer = es gilt das für die Aufgabe "chat" gewählte Modell.
    chat_models: str = "[]"

    # --- Betrieb ------------------------------------------------------------
    log_level: str = "INFO"
    # Zusätzliche Logdatei für die Admin-Ansicht (/logs). Leer = Standard
    # <data>/logs/smemo.log; "off"/"none" = nur stdout (z. B. für Tests).
    log_file: str = ""
    log_file_max_bytes: int = 5_000_000
    log_file_backups: int = 2
    mock_pipeline: bool = False
    # Verarbeitung läuft in einem eigenen, gedrosselten Thread (pipeline/worker.py).
    # So viele Kerne bleiben für Server/Web-UI frei (0 = keinen freihalten).
    pipeline_cpu_cores_reserved: int = 1
    # Arbeits-Thread mit niedriger Priorität betreiben (Windows/Linux, best effort).
    pipeline_low_priority: bool = True
    # Warteschlange: Nach so vielen Sekunden Wartezeit steigt die effektive
    # Priorität einer Aufgabe um eine Stufe (Aging gegen Starvation).
    queue_aging_seconds: float = 180.0

    # --- Benutzer & Verschlüsselung -----------------------------------------
    # True: Anmeldung mit Benutzerkonten (Admin + Benutzer). False: alter
    # Shared-Token-Betrieb ohne Konten (v. a. für Tests/Kompatibilität).
    multi_user: bool = True
    # Master-Key für die Envelope-Verschlüsselung. Leer = <data>/keys/master.key.
    # Für Container empfohlen: Docker-Secret, z. B. /run/secrets/smemo_mk
    master_key_file: Path | None = None
    # Separater Admin-KEK (Recovery/Support): Leer = <data>/keys/admin-kek.key.
    # Getrennt vom Master-Key sichern – ohne ihn ist der Admin-Notzugang nicht
    # möglich; mit ihm (und dem Datenbestand) kann ein Admin fremde Daten öffnen.
    admin_key_file: Path | None = None
    # Stufe 2: Audio-Dateien, Embeddings und Sprecherprofile auf der Platte
    # verschlüsseln (AES-256-GCM, Schlüssel aus dem Master-Key abgeleitet).
    encrypt_files: bool = True
    # Stufe 3: inhaltliche DB-Texte (Transkripte, Analysen, Titel, Labels …)
    # verschlüsseln. Altbestand bleibt lesbar.
    encrypt_fields: bool = True
    # Lebensdauer einer Anmeldung (absolut / Untätigkeit).
    session_ttl_hours: int = 12
    session_idle_minutes: int = 60

    # --- Validierung --------------------------------------------------------
    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        sources: list[PydanticBaseSettingsSource] = [
            init_settings,
            env_settings,
            dotenv_settings,
        ]
        config_file = resolve_config_file()
        if config_file is not None:
            sources.append(JsonConfigSource(settings_cls, config_file))
        sources.append(file_secret_settings)
        return tuple(sources)

    @field_validator(
        "whisper_download_root",
        "diarization_model_dir",
        "master_key_file",
        "admin_key_file",
        mode="before",
    )
    @classmethod
    def _blank_to_none(cls, value: object) -> object:
        return _empty_to_none(value)

    @field_validator("stt_engine", "diarization_engine", "llm_backend", "stt_quality_mode")
    @classmethod
    def _normalize_engine_name(cls, value: str) -> str:
        return value.strip().lower()

    @field_validator("whisper_device")
    @classmethod
    def _normalize_whisper_device(cls, value: str) -> str:
        key = (value or "").strip().lower()
        if key in {"cpu", "cuda"}:
            return key
        if key in {"gpu", "nvidia"}:
            return "cuda"
        return "auto"

    @field_validator("whisper_compute_type")
    @classmethod
    def _normalize_whisper_compute(cls, value: str) -> str:
        key = (value or "").strip().lower()
        allowed = {"int8", "int8_float16", "float16", "float32"}
        return key if key in allowed else "auto"

    @field_validator("speaker_word_alignment")
    @classmethod
    def _validate_word_alignment(cls, value: str) -> str:
        mode = (value or "").strip().lower()
        if mode not in {"auto", "always", "never"}:
            raise ValueError("speaker_word_alignment muss 'auto', 'always' oder 'never' sein.")
        return mode

    @field_validator("cookie_secure")
    @classmethod
    def _validate_cookie_secure(cls, value: str) -> str:
        mode = (value or "").strip().lower()
        if mode not in {"auto", "always"}:
            raise ValueError("cookie_secure muss 'auto' oder 'always' sein.")
        return mode

    @field_validator("public_origin")
    @classmethod
    def _validate_public_origin(cls, value: str) -> str:
        origin = (value or "").strip().rstrip("/")
        if not origin:
            return ""
        parsed = urlparse(origin)
        if parsed.scheme not in {"http", "https"} or not parsed.hostname:
            raise ValueError(
                "public_origin muss eine vollständige URL sein, z. B. https://smemo.lan:8443"
            )
        if parsed.path not in {"", "/"} or parsed.query or parsed.fragment:
            raise ValueError("public_origin darf keinen Pfad enthalten.")
        return origin

    # --- Abgeleitete Pfade --------------------------------------------------
    @property
    def data_root(self) -> Path:
        return Path(self.data_dir).expanduser()

    @property
    def models_root(self) -> Path:
        return Path(self.models_dir).expanduser()

    @property
    def raw_dir(self) -> Path:
        return self.data_root / "raw"

    @property
    def work_dir(self) -> Path:
        return self.data_root / "work"

    @property
    def exports_root(self) -> Path:
        return self.data_root / "exports"

    @property
    def profiles_dir(self) -> Path:
        return self.data_root / "profiles"

    @property
    def tmp_dir(self) -> Path:
        return self.data_root / "tmp"

    @property
    def db_path(self) -> Path:
        return self.data_root / "smemo.sqlite3"

    @property
    def keyring_path(self) -> Path:
        """Ablage des Master-Keys (Docker-Secret überschreibt den Default)."""
        if self.master_key_file:
            return Path(self.master_key_file).expanduser()
        return self.data_root / "keys" / "master.key"

    @property
    def log_file_enabled(self) -> bool:
        """Logdatei aktiv? ``SMEMO_LOG_FILE=off``/``none`` schaltet sie ab."""
        value = (self.log_file or "").strip().lower()
        return value not in {"off", "none", "-", "0", "false"}

    @property
    def log_file_path(self) -> Path:
        """Pfad der Logdatei (leer = ``<data>/logs/smemo.log``)."""
        value = (self.log_file or "").strip()
        if value and self.log_file_enabled:
            return Path(value).expanduser()
        return self.data_root / "logs" / "smemo.log"

    @property
    def admin_key_path(self) -> Path:
        """Ablage des Admin-KEKs (separater Recovery-Schlüssel)."""
        if self.admin_key_file:
            return Path(self.admin_key_file).expanduser()
        return self.data_root / "keys" / "admin-kek.key"

    @property
    def initial_admin_password_file(self) -> Path:
        """Startpasswort des Admin-Kontos (nur wenn keines vorgegeben wurde).

        Die Datei entsteht beim ersten Start mit zufälligem Passwort, hat die
        Rechte 0600 und wird nach dem ersten Passwortwechsel gelöscht.
        """
        return self.data_root / "initial-admin-password.txt"

    @property
    def whisper_dir(self) -> Path:
        if self.whisper_download_root:
            return Path(self.whisper_download_root).expanduser()
        return self.models_root / "whisper"

    @property
    def diarization_dir(self) -> Path:
        if self.diarization_model_dir:
            return Path(self.diarization_model_dir).expanduser()
        return self.models_root / "sherpa"

    @property
    def ollama_base_url(self) -> str:
        return self.ollama_url.rstrip("/")

    @property
    def remote_llm_base_url(self) -> str:
        return self.remote_llm_url.rstrip("/")

    @property
    def remote_llm_enabled(self) -> bool:
        return bool(self.remote_llm_url.strip())

    @property
    def max_upload_bytes(self) -> int:
        return max(1, self.max_upload_mb) * 1024 * 1024

    @property
    def max_chunk_bytes(self) -> int:
        return max(1, self.max_chunk_mb) * 1024 * 1024

    @property
    def audio_extensions(self) -> frozenset[str]:
        return frozenset(
            ext.strip().lower().lstrip(".")
            for ext in self.allowed_audio_extensions.split(",")
            if ext.strip()
        )

    def word_alignment_for(self, duration_ms: int) -> bool:
        """Wort-genaue Zuordnung für eine Aufnahme dieser Länge nutzen?

        ``always``/``never`` gewinnen; ``auto`` nutzt Wort-Zeitstempel nur bis
        ``speaker_word_alignment_max_minutes``. Die Verfügbarkeit des
        Diarization-Modells prüft der Aufrufer (Runner).
        """
        mode = (self.speaker_word_alignment or "auto").strip().lower()
        if mode == "always":
            return True
        if mode == "never":
            return False
        limit_ms = max(0, int(self.speaker_word_alignment_max_minutes)) * 60_000
        return int(duration_ms or 0) <= limit_ms

    def multilingual_limit_ms(self) -> int:
        """Obergrenze (ms) für die mehrsprachige Erkennung je Abschnitt."""
        return max(0, int(self.language_multilingual_max_minutes)) * 60_000

    @property
    def public_origin_url(self) -> str:
        """Öffentliche Basis-URL (ohne abschließenden Schrägstrich)."""
        return self.public_origin.rstrip("/")

    @property
    def https_enabled(self) -> bool:
        return self.public_origin_url.lower().startswith("https://")

    @property
    def cookie_secure_always(self) -> bool:
        return self.cookie_secure == "always"

    @property
    def allowed_host_list(self) -> tuple[str, ...]:
        """Erlaubte ``Host``-Header (Loopback, public_origin und Extras)."""
        hosts = {"localhost", "127.0.0.1", "::1", "testserver"}
        for item in (self.allowed_hosts or "").split(","):
            name = item.strip().lower()
            if name:
                hosts.add(name)
        if self.public_origin:
            hostname = urlparse(self.public_origin_url).hostname
            if hostname:
                hosts.add(hostname.lower())
        return tuple(sorted(hosts))

    @property
    def config_file(self) -> Path | None:
        """Aktive Einstellungsdatei (für Diagnose/UI)."""
        return resolve_config_file()

    def ensure_directories(self) -> None:
        """Daten-/Modellordner anlegen – mit verständlicher Meldung bei Fehlern.

        Die Ordner sind Bind-Mounts vom Host; der Container läuft als eigener
        Benutzer. Ohne diesen Hinweis endet der Start nur mit einem Traceback
        und „Permission denied“.
        """
        for directory in (
            self.data_root,
            self.raw_dir,
            self.work_dir,
            self.exports_root,
            self.profiles_dir,
            self.tmp_dir,
            self.models_root,
        ):
            try:
                directory.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                raise RuntimeError(describe_directory_problem(directory, exc)) from exc


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Einstellungen laden – optional aus ``SMEMO_CONFIG_DIR`` (config.json + .env).

    Ist ``SMEMO_CONFIG_DIR`` gesetzt und enthält eine ``.env``, liest die App sie
    beim Start mit (Präzedenz: echte Umgebungsvariablen > ``.env`` > ``config.json``).
    Ein Container-Neustart (``restart``) startet den Prozess neu und liest die Datei
    dadurch erneut ein.
    """
    config_dir = os.environ.get(CONFIG_DIR_ENV, "").strip()
    if config_dir:
        env_file = Path(config_dir).expanduser() / ".env"
        if not env_file.is_absolute():
            env_file = Path.cwd() / env_file
        if env_file.is_file():
            try:
                return Settings(_env_file=str(env_file))
            except OSError as exc:
                # Die Datei ist optional. Ein falscher Eigentümer (z. B. root
                # 0600 bei Container-UID 10001) darf den Serverstart nicht
                # verhindern; die echten Umgebungsvariablen haben Vorrang.
                logger.warning(
                    "Konfigurationsdatei %s nicht lesbar (%s) – nutze Umgebung/config.json. "
                    "Rechte prüfen: chown 10001:10001 %s",
                    env_file,
                    exc,
                    env_file,
                )
    return Settings()
