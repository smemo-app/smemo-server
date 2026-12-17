"""Logdatei und Admin-Logansicht (filterbar, nur Web).

Die Anwendung schreibt ihre Logs wie bisher auf stdout **und** zusätzlich in
eine rotierende Datei (Standard: ``<data>/logs/smemo.log``). Administratoren
sehen sie unter ``/logs`` und können nach Stufe, Text, Logger, Datei und
Zeitraum filtern – vor allem zur Diagnose von Zeitüberschreitungen
(z. B. LLM-Timeout nach ``SMEMO_OLLAMA_TIMEOUT_SECONDS``).

Sicherheit: gelesen werden ausschließlich Dateien aus dem Log-Ordner; ein
Dateiname aus der Anfrage muss exakt einem bekannten Logfile entsprechen
(kein Pfad-Wechsel). Zugriff nur über Admin-Dependencies der API.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from logging.handlers import RotatingFileHandler
from pathlib import Path

from .config import Settings

#: Format wie bisher (stdout) – dieselben Zeilen landen in der Datei.
LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"

#: Markierung am Handler, damit Neukonfiguration ihn sicher wiederfindet.
FILE_HANDLER_MARKER = "_smemo_log_file_handler"

#: Zusätzlich zur Anwendung: Uvicorn-Logger (eigene Handler, propagate=False).
_FILE_LOGGERS = ("uvicorn", "uvicorn.access")

_LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "WARN": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}

#: Zeilenformat aus ``LOG_FORMAT`` (mehrzeilige Tracebacks folgen darunter).
_LINE_RE = re.compile(
    r"^(?P<at>\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2},\d{3})\s+"
    r"(?P<level>[A-Z]+)\s+"
    r"(?P<logger>[^:]+):\s?(?P<message>.*)$"
)
_TIME_FORMAT = "%Y-%m-%d %H:%M:%S,%f"

#: Pro Datei werden höchstens so viele Bytes gelesen (Rest = ältere Zeilen).
MAX_READ_BYTES = 2 * 1024 * 1024

#: Bereits konfigurierter Pfad (verhindert doppelte „Logdatei aktiv“-Zeilen).
_ACTIVE_PATH = ""


def _level_value(value: str) -> int:
    return _LEVELS.get((value or "").strip().upper(), logging.INFO)


def configure_logging(settings: Settings) -> str:
    """stdout-Handler sicherstellen und (falls aktiv) die Logdatei anhängen.

    Idempotent: ein früherer Datei-Handler wird entfernt und geschlossen, damit
    ein neuer Pfad (Tests, anderer Datenordner) keine doppelten Zeilen erzeugt.
    Rückgabe: Pfad der Logdatei oder ``""`` (deaktiviert/nicht schreibbar).
    """
    level = _level_value(settings.log_level)
    root = logging.getLogger()
    root.setLevel(level)
    # httpx/httpcore protokollieren jede Anfrage auf INFO – das würde die
    # Logdatei fluten (jede Ollama-Anfrage). Nur Warnungen behalten.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    if not root.handlers:
        # Wie bisher: ohne uvicorn-Konfiguration landen App-Logs auf stderr.
        console = logging.StreamHandler()
        console.setFormatter(logging.Formatter(LOG_FORMAT))
        root.addHandler(console)

    _detach_file_handlers()
    if not settings.log_file_enabled:
        return ""

    path = settings.log_file_path
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            path,
            maxBytes=max(64 * 1024, int(settings.log_file_max_bytes)),
            backupCount=max(0, int(settings.log_file_backups)),
            encoding="utf-8",
        )
    except OSError as exc:
        logging.getLogger(__name__).warning(
            "Logdatei %s nicht schreibbar (%s) – Logs nur auf stdout.", path, exc
        )
        return ""

    handler.setLevel(level)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    setattr(handler, FILE_HANDLER_MARKER, True)
    root.addHandler(handler)
    # Uvicorn setzt seine Logger beim Start neu; ein zweiter Aufruf aus dem
    # Lifespan hängt die Datei dort erneut an.
    for name in _FILE_LOGGERS:
        logging.getLogger(name).addHandler(handler)
    global _ACTIVE_PATH
    if str(path) != _ACTIVE_PATH:
        logging.getLogger(__name__).info("Logdatei aktiv: %s", path)
        _ACTIVE_PATH = str(path)
    return str(path)


def _detach_file_handlers() -> None:
    """Frühere Datei-Handler von Root und Uvicorn-Loggern entfernen."""
    targets = [logging.getLogger(), *(logging.getLogger(name) for name in _FILE_LOGGERS)]
    for target in targets:
        for handler in list(target.handlers):
            if getattr(handler, FILE_HANDLER_MARKER, False):
                target.removeHandler(handler)
                try:
                    handler.close()
                except OSError:  # pragma: no cover - best effort
                    pass


def log_files(settings: Settings) -> list[Path]:
    """Vorhandene Logdateien: aktuelle zuerst, dann Backups (neueste zuerst)."""
    path = settings.log_file_path
    folder = path.parent
    if not path.name or not folder.is_dir():
        return []
    files: list[Path] = []
    current = folder / path.name
    if current.is_file():
        files.append(current)
    backups: list[tuple[int, Path]] = []
    for candidate in folder.glob(path.name + ".*"):
        suffix = candidate.name[len(path.name) + 1 :]
        if suffix.isdigit() and candidate.is_file():
            backups.append((int(suffix), candidate))
    files.extend(candidate for _, candidate in sorted(backups))
    return files


def resolve_log_file(settings: Settings, name: str) -> Path:
    """Dateiname aus der Anfrage auf eine bekannte Logdatei abbilden."""
    text = (name or "").strip()
    if not text:
        raise ValueError("Logdatei fehlt.")
    for path in log_files(settings):
        if path.name == text:
            return path
    raise ValueError(f"Unbekannte Logdatei: {text}")


def _tail_bytes(path: Path, limit: int) -> bytes:
    """Letzte ``limit`` Bytes lesen (angefangene Zeile verwerfen)."""
    size = path.stat().st_size
    with path.open("rb") as handle:
        if size <= limit:
            return handle.read()
        handle.seek(size - limit)
        data = handle.read()
    cut = data.find(b"\n")
    return data[cut + 1 :] if cut >= 0 else b""


def _parse_file(path: Path) -> list[dict[str, str]]:
    """Logdatei in Einträge zerlegen; Folgezeilen (Traceback) anhängen."""
    try:
        payload = _tail_bytes(path, MAX_READ_BYTES)
    except OSError:
        return []
    entries: list[dict[str, str]] = []
    current: dict[str, str] | None = None
    for line in payload.decode("utf-8", errors="replace").splitlines():
        match = _LINE_RE.match(line)
        if match:
            current = {
                "at": match.group("at"),
                "level": match.group("level").strip().upper(),
                "logger": match.group("logger").strip(),
                "message": match.group("message"),
                "file": path.name,
            }
            entries.append(current)
        elif current is not None:
            # Traceback/Stacktrace gehört zum vorherigen Eintrag.
            current["message"] += "\n" + line
    return entries


def _matches(
    entry: dict[str, str],
    *,
    minimum: int,
    query: str,
    logger_name: str,
    cutoff: datetime | None,
) -> bool:
    if _LEVELS.get(entry["level"], logging.INFO) < minimum:
        return False
    if logger_name and not entry["logger"].lower().startswith(logger_name.lower()):
        return False
    if query:
        needle = query.lower()
        if needle not in entry["message"].lower() and needle not in entry["logger"].lower():
            return False
    if cutoff is not None:
        try:
            at = datetime.strptime(entry["at"], _TIME_FORMAT)
        except ValueError:
            at = None
        if at is not None and at < cutoff:
            return False
    return True


def read_entries(
    settings: Settings,
    *,
    level: str = "INFO",
    query: str = "",
    logger_name: str = "",
    filename: str = "",
    minutes: int = 0,
    limit: int = 300,
) -> dict:
    """Gefilterte Log-Einträge (neueste zuerst) plus Dateiliste liefern.

    Raises:
        ValueError: ``filename`` ist keine bekannte Logdatei.
    """
    files = log_files(settings)
    selected = [resolve_log_file(settings, filename)] if (filename or "").strip() else files
    minimum = _level_value(level)
    normalized_level = (level or "").strip().upper() or "INFO"
    if normalized_level == "WARN":
        normalized_level = "WARNING"
    cutoff = datetime.now() - timedelta(minutes=minutes) if minutes > 0 else None
    wanted = max(1, int(limit))

    entries: list[dict[str, str]] = []
    scanned = 0
    truncated = False
    for path in selected:
        for entry in reversed(_parse_file(path)):
            scanned += 1
            if _matches(
                entry,
                minimum=minimum,
                query=(query or "").strip(),
                logger_name=(logger_name or "").strip(),
                cutoff=cutoff,
            ):
                entries.append(entry)
                if len(entries) >= wanted:
                    truncated = True
                    break
        if len(entries) >= wanted:
            break

    meta: list[dict[str, object]] = []
    for path in files:
        try:
            stat = path.stat()
        except OSError:  # pragma: no cover - Datei gerade rotiert
            continue
        meta.append(
            {
                "name": path.name,
                "size": int(stat.st_size),
                "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(
                    timespec="seconds"
                ),
            }
        )

    return {
        "entries": entries,
        "files": meta,
        "log_enabled": settings.log_file_enabled,
        "log_path": str(settings.log_file_path),
        "level": normalized_level,
        "query": (query or "").strip(),
        "logger": (logger_name or "").strip(),
        "file": (filename or "").strip(),
        "minutes": int(minutes),
        "limit": wanted,
        "scanned": scanned,
        "truncated": truncated,
    }


__all__ = [
    "FILE_HANDLER_MARKER",
    "LOG_FORMAT",
    "MAX_READ_BYTES",
    "configure_logging",
    "log_files",
    "read_entries",
    "resolve_log_file",
]

