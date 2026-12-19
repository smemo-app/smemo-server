"""Eine Quelle für die ``SMEMO_*``-Schlüssel der ``.env``.

Drei Wege schreiben dieselbe Datei: der GUI-Setup-Assistent
(``launcher/wizard.py``), das CLI-Setup (``setup.py``) und das Headless-Setup
(``smemo-docker/smemo_setup``, eigene Kopie). Damit die Schlüssel nicht
auseinanderlaufen, steht die Liste hier zentral – Tests prüfen die Wege und
``.env.example`` gegen dieses Schema.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

from .paths import project_root

EXAMPLE_FILE = ".env.example"


@dataclass(frozen=True, slots=True)
class EnvKey:
    """Ein Schlüssel in der ``.env`` mit Gruppe und Kurzbeschreibung."""

    name: str
    group: str
    description: str = ""
    secret: bool = False


ENV_KEYS: tuple[EnvKey, ...] = (
    # -- Betrieb -------------------------------------------------------------
    EnvKey("SMEMO_HOST", "Betrieb", "Host-Bindung im Container"),
    EnvKey("SMEMO_PORT", "Betrieb", "Port der Oberfläche (Host)"),
    EnvKey("SMEMO_BIND_ADDRESS", "Betrieb", "Nur Debug: Bindungsadresse der API"),
    EnvKey("SMEMO_CONFIG_DIR", "Betrieb", "Ordner mit config.json/.env im Container"),
    EnvKey("SMEMO_LOG_LEVEL", "Betrieb", "DEBUG | INFO | WARNING | ERROR"),
    EnvKey(
        "SMEMO_LOG_FILE",
        "Betrieb",
        "Logdatei für die Admin-Seite /logs (leer = <data>/logs, off = aus)",
    ),
    EnvKey("SMEMO_LOG_FILE_MAX_BYTES", "Betrieb", "Maximale Größe der Logdatei"),
    EnvKey("SMEMO_LOG_FILE_BACKUPS", "Betrieb", "Anzahl rotierter Logdateien"),
    EnvKey("SMEMO_ENABLE_DOCS", "Betrieb", "/api/docs einschalten"),
    EnvKey("SMEMO_MULTI_USER", "Betrieb", "Benutzerkonten statt gemeinsamem Token"),
    EnvKey("SMEMO_ENCRYPT_FILES", "Betrieb", "Audio/Embeddings verschlüsseln"),
    EnvKey("SMEMO_MASTER_KEY_FILE", "Betrieb", "Master-Key (z. B. Docker-Secret)"),
    EnvKey("SMEMO_ADMIN_KEY_FILE", "Sicherheit", "Separater Admin-KEK (Recovery)"),
    EnvKey("SMEMO_REMOTE_LLM_API_KEY", "Betrieb", "API-Key Remote-LLM", True),
    # -- Container -----------------------------------------------------------
    EnvKey("SMEMO_RUN_UID", "Container", "UID des Container-Benutzers"),
    EnvKey("SMEMO_RUN_GID", "Container", "GID des Container-Benutzers"),
    # -- Zugang --------------------------------------------------------------
    EnvKey("SMEMO_ADMIN_INITIAL_PASSWORD", "Zugang", "Startpasswort admin", True),
    # -- Netzwerk/TLS --------------------------------------------------------
    EnvKey("SMEMO_LAN_BIND", "Netzwerk", "127.0.0.1 lokal / 0.0.0.0 LAN"),
    EnvKey("SMEMO_TLS_PORT", "Netzwerk", "TLS-Port des Caddy-Containers"),
    EnvKey("SMEMO_PUBLIC_HOST", "Netzwerk", "Hostname im LAN"),
    EnvKey("SMEMO_PUBLIC_ORIGIN", "Netzwerk", "Öffentliche Adresse (https://…)"),
    EnvKey("SMEMO_ALLOWED_HOSTS", "Netzwerk", "Zusätzliche erlaubte Host-Header"),
    EnvKey("SMEMO_COOKIE_SECURE", "Netzwerk", "auto | always"),
    EnvKey("SMEMO_HSTS_SECONDS", "Netzwerk", "HSTS-Dauer in Sekunden (0 = aus)"),
    # -- Sicherheit ----------------------------------------------------------
    EnvKey(
        "SMEMO_ALLOW_DEFAULT_ADMIN",
        "Sicherheit",
        "Nur Entwicklung: Standard-Login admin/admin erlauben",
    ),
    EnvKey("SMEMO_AUTH_RATE_LIMIT_ATTEMPTS", "Sicherheit", "Fehlversuche je IP/Fenster"),
    EnvKey(
        "SMEMO_AUTH_RATE_LIMIT_WINDOW_SECONDS",
        "Sicherheit",
        "Zeitfenster des Login-Rate-Limits",
    ),
    EnvKey(
        "SMEMO_LOGIN_MAX_FAILED_ATTEMPTS",
        "Sicherheit",
        "Fehlversuche bis zur Kontosperre",
    ),
    EnvKey("SMEMO_LOGIN_LOCK_MINUTES", "Sicherheit", "Dauer der Kontosperre in Minuten"),
    EnvKey(
        "SMEMO_REQUEST_RATE_LIMIT_ATTEMPTS",
        "Sicherheit",
        "Anfragen je Client-IP im Zeitfenster (0 = aus)",
    ),
    EnvKey(
        "SMEMO_REQUEST_RATE_LIMIT_WINDOW_SECONDS",
        "Sicherheit",
        "Zeitfenster des globalen Anfrage-Limits",
    ),
    # -- Datenbank (vorbereitet) --------------------------------------------
    EnvKey("SMEMO_DB_ENGINE", "Datenbank", "sqlite | postgresql | mariadb | mssql"),
    EnvKey("SMEMO_DB_HOST", "Datenbank", "Host der Server-Datenbank"),
    EnvKey("SMEMO_DB_PORT", "Datenbank", "Port der Server-Datenbank"),
    EnvKey("SMEMO_DB_NAME", "Datenbank", "Datenbankname"),
    EnvKey("SMEMO_DB_USER", "Datenbank", "Benutzer"),
    EnvKey("SMEMO_DB_PASSWORD", "Datenbank", "Passwort", True),
    # -- Modelle (Headless; im Launcher meist config.json) -------------------
    EnvKey("SMEMO_WHISPER_MODEL", "Modelle", "Whisper-Modell oder Pfad (Override)"),
    EnvKey("SMEMO_OLLAMA_MODEL", "Modelle", "LLM-Modell (Override)"),
    EnvKey("SMEMO_LLM_BACKEND", "Modelle", "ollama | mock"),
    EnvKey("SMEMO_OLLAMA_URL", "Modelle", "Ollama-URL im Compose-Netz"),
    EnvKey(
        "SMEMO_SPEAKER_WORD_ALIGNMENT",
        "Sprecher",
        "Wort-genaue Zuordnung: auto | always | never",
    ),
    EnvKey(
        "SMEMO_SPEAKER_WORD_ALIGNMENT_MAX_MINUTES",
        "Sprecher",
        "Ab dieser Länge nutzt auto den schnellen Modus",
    ),
    EnvKey(
        "SMEMO_LANGUAGE_MULTILINGUAL_MAX_MINUTES",
        "Sprecher",
        "Obergrenze der mehrsprachigen Erkennung (je Abschnitt), in Minuten",
    ),
)


def known_keys() -> frozenset[str]:
    """Alle Schlüssel des Schemas."""
    return frozenset(key.name for key in ENV_KEYS)


def secret_keys() -> frozenset[str]:
    """Schlüssel mit Geheimnis-Charakter (nicht loggen/ausgeben)."""
    return frozenset(key.name for key in ENV_KEYS if key.secret)


def keys_by_group() -> dict[str, tuple[str, ...]]:
    """Schlüssel nach Gruppe (Reihenfolge wie im Schema)."""
    groups: dict[str, list[str]] = {}
    for key in ENV_KEYS:
        groups.setdefault(key.group, []).append(key.name)
    return {group: tuple(names) for group, names in groups.items()}


def unknown_keys(values: Mapping[str, str] | Iterable[str]) -> list[str]:
    """Schlüssel, die nicht im Schema stehen (sortiert)."""
    names = values.keys() if isinstance(values, Mapping) else list(values)
    known = known_keys()
    return sorted(str(name) for name in names if str(name) not in known)


def example_path(root: Path | None = None) -> Path:
    base = Path(root) if root is not None else project_root()
    return base / EXAMPLE_FILE


def missing_in_example(root: Path | None = None) -> list[str]:
    """Schema-Schlüssel, die in der ``.env.example`` fehlen (kommentiert zählt)."""
    target = example_path(root)
    text = target.read_text(encoding="utf-8", errors="ignore")
    return [key.name for key in ENV_KEYS if f"{key.name}=" not in text]


__all__ = [
    "ENV_KEYS",
    "EXAMPLE_FILE",
    "EnvKey",
    "example_path",
    "keys_by_group",
    "known_keys",
    "missing_in_example",
    "secret_keys",
    "unknown_keys",
]
