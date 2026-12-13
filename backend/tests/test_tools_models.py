"""Modell-Downloads: Container-Pfade aus der Umgebung und read-only-Fehler."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.tools import fetch_models, fetch_whisper


def test_fetch_models_default_dir_uses_container_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SMEMO_DIARIZATION_MODEL_DIR", "/models/sherpa")
    assert fetch_models.default_dir() == "/models/sherpa"


def test_fetch_models_default_dir_falls_back_to_project(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SMEMO_DIARIZATION_MODEL_DIR", raising=False)
    assert fetch_models.default_dir() == "models/sherpa"


def test_fetch_whisper_default_dir_uses_container_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SMEMO_WHISPER_MODEL", "/models/whisper/small")
    assert fetch_whisper.default_dir() == "/models/whisper/small"
    monkeypatch.delenv("SMEMO_WHISPER_MODEL", raising=False)
    monkeypatch.setenv("SMEMO_WHISPER_DOWNLOAD_ROOT", "/models/whisper")
    assert fetch_whisper.default_dir() == str(Path("/models/whisper") / "small")


def test_fetch_models_reports_unwritable_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("kein Verzeichnis", encoding="utf-8")

    assert fetch_models.main(["--dir", str(blocked)]) == 1
    error = capsys.readouterr().err.lower()
    assert "nicht beschreibbar" in error
    assert "/models/sherpa" in error


def test_fetch_whisper_reports_unwritable_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    blocked = tmp_path / "blocked"
    blocked.write_text("kein Verzeichnis", encoding="utf-8")

    with pytest.raises(SystemExit) as excinfo:
        fetch_whisper.main(["--dir", str(blocked)])
    assert excinfo.value.code == 1
    error = capsys.readouterr().err.lower()
    assert "nicht beschreibbar" in error
    assert "/models/whisper/small" in error
