"""``.env``-Verwaltung: lesen, anlegen und Basis-URL bilden."""

from __future__ import annotations

import os
import re
from pathlib import Path

from .paths import project_root

_LINE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$")


def env_path() -> Path:
    return project_root() / ".env"


def example_path() -> Path:
    return project_root() / ".env.example"


def read_env(path: Path | None = None) -> dict[str, str]:
    """``KEY=WERT``-Datei lesen (Kommentare und Leerzeilen ignorieren)."""
    target = Path(path) if path is not None else env_path()
    settings: dict[str, str] = {}
    if not target.is_file():
        return settings
    for line in target.read_text(encoding="utf-8", errors="ignore").splitlines():
        match = _LINE.match(line)
        if not match:
            continue
        key, value = match.group(1), match.group(2).strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        settings[key] = value
    return settings


def _remove_quietly(path: Path) -> None:
    """Temp-Datei entfernen – ein Fehler dabei darf den Aufruf nicht kippen."""
    try:
        path.unlink()
    except OSError:
        pass


def _write_atomic(target: Path, text: str) -> None:
    """Datei über eine Temp-Datei ersetzen (kein halb geschriebenes ``.env``)."""
    temp = target.with_name(target.name + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, target)
    except OSError:
        _remove_quietly(temp)
        raise


def _backup_env(target: Path) -> Path | None:
    """Bisherige Datei als ``.env.bak`` sichern (``None``, wenn es keine gab)."""
    if not target.is_file():
        return None
    backup = target.with_name(target.name + ".bak")
    try:
        backup.write_text(
            target.read_text(encoding="utf-8", errors="ignore"), encoding="utf-8"
        )
    except OSError:  # pragma: no cover - Dateisystem voll/gesperrt
        return None
    return backup


def _render(settings: dict[str, str]) -> str:
    return "\n".join(f"{key}={value}" for key, value in settings.items()) + "\n"


def write_env(
    settings: dict[str, str], path: Path | None = None, *, backup: bool = False
) -> Path:
    """Komplette ``.env`` schreiben (atomar, optional mit ``.env.bak``).

    Achtung: Kommentare und Leerzeilen gehen verloren – für einzelne Werte
    ``update_env()`` verwenden.
    """
    target = Path(path) if path is not None else env_path()
    text = _render(settings)
    current = (
        target.read_text(encoding="utf-8", errors="ignore") if target.is_file() else None
    )
    if current == text:
        return target
    if backup and current is not None:
        _backup_env(target)
    _write_atomic(target, text)
    return target


def update_env(
    values: dict[str, str], path: Path | None = None, *, backup: bool = True
) -> Path:
    """Nur die übergebenen Schlüssel setzen – Kommentare und Reihenfolge bleiben.

    Fehlende Schlüssel werden am Ende ergänzt. Vor dem Schreiben entsteht
    ``.env.bak`` (``backup=False`` unterdrückt das), damit sich ein Fehlgriff
    zurücknehmen lässt.
    """
    target = Path(path) if path is not None else env_path()
    pending = {str(key): str(value) for key, value in values.items()}
    if not target.is_file():
        return write_env(pending, target)
    original = target.read_text(encoding="utf-8", errors="ignore")
    lines = original.splitlines()
    for index, line in enumerate(lines):
        match = _LINE.match(line)
        if not match or match.group(1) not in pending:
            continue
        key = match.group(1)
        lines[index] = f"{key}={pending.pop(key)}"
    if pending:
        if lines and lines[-1].strip():
            lines.append("")
        lines.extend(f"{key}={value}" for key, value in pending.items())
    text = "\n".join(lines) + "\n"
    if text == original:
        return target
    if backup:
        _backup_env(target)
    _write_atomic(target, text)
    return target


def ensure_env(
    path: Path | None = None, example: Path | None = None
) -> tuple[dict[str, str], list[str]]:
    """``.env`` anlegen (aus ``.env.example``), falls sie fehlt.

    Rückgabe: ``(settings, meldungen)`` – Meldungen sind Klartext für das Protokoll.
    """
    target = Path(path) if path is not None else env_path()
    messages: list[str] = []
    if not target.is_file():
        source = Path(example) if example is not None else example_path()
        if source.is_file():
            target.write_text(source.read_text(encoding="utf-8"), encoding="utf-8")
            messages.append(".env aus .env.example erstellt")
        else:
            target.write_text("", encoding="utf-8")
            messages.append(".env neu angelegt (.env.example fehlt)")
    settings = read_env(target)
    return settings, messages


def base_url(settings: dict[str, str] | None = None) -> str:
    values = settings if settings is not None else read_env()
    port = (values.get("SMEMO_PORT") or "").strip() or "8080"
    return f"http://127.0.0.1:{port}"
