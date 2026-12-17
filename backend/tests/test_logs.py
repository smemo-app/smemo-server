"""Admin-Logansicht: Datei-Rotation, Filter und Zugriffsschutz."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.logs import FILE_HANDLER_MARKER, configure_logging, log_files, read_entries
from app.main import create_app

ADMIN_PASSWORD = "AdminPasswort123"
USER_PASSWORD = "BenutzerPasswort123"


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "data_dir": tmp_path / "data",
        "models_dir": tmp_path / "models",
        "stt_engine": "mock",
        "diarization_engine": "mock",
        "llm_backend": "mock",
        "api_token": "",
        "multi_user": False,
        "allow_insecure": True,
        "log_level": "INFO",
        "log_file": str(tmp_path / "data" / "logs" / "smemo.log"),
    }
    values.update(overrides)
    return Settings(**values)


@pytest.fixture(autouse=True)
def _close_log_handlers() -> Iterator[None]:
    """Datei-Handler schließen – sonst sperrt Windows die temporären Dateien."""
    yield
    targets = [
        logging.getLogger(),
        logging.getLogger("uvicorn"),
        logging.getLogger("uvicorn.access"),
    ]
    for target in targets:
        for handler in list(target.handlers):
            if getattr(handler, FILE_HANDLER_MARKER, False):
                target.removeHandler(handler)
                handler.close()


def _flush_handlers() -> None:
    for handler in logging.getLogger().handlers:
        flush = getattr(handler, "flush", None)
        if callable(flush):
            flush()


def test_configure_logging_writes_filtered_file(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    path = configure_logging(settings)

    assert path == str(settings.log_file_path)
    logging.getLogger("app.test").warning("KI-Auswertung Timeout (Testeintrag)")
    _flush_handlers()

    data = read_entries(settings, level="WARNING", query="Timeout", limit=50)
    assert data["log_enabled"] is True
    assert any("Timeout (Testeintrag)" in entry["message"] for entry in data["entries"])
    assert data["files"][0]["name"] == "smemo.log"


def test_read_entries_filters_and_keeps_tracebacks(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    path = settings.log_file_path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "2026-12-17 10:00:00,000 INFO     app.main: Start\n"
        "2026-12-17 10:01:00,000 WARNING  app.pipeline.analysis: "
        "KI-Auswertung fehlgeschlagen: Timeout\n"
        "2026-12-17 10:02:00,000 ERROR    app.llm.ollama: "
        "ReadTimeout: Ollama antwortete nicht innerhalb von 3600 s\n"
        "Traceback (most recent call last):\n"
        '  File "x.py", line 1, in run\n'
        "2026-12-17 10:03:00,000 INFO     uvicorn.access: "
        "127.0.0.1 GET /api/health 200\n",
        encoding="utf-8",
    )

    everything = read_entries(settings, level="INFO", limit=50)
    assert [entry["at"] for entry in everything["entries"]][0] == (
        "2026-12-17 10:03:00,000"
    )
    assert len(everything["entries"]) == 4

    warnings = read_entries(settings, level="WARNING", limit=50)
    assert [entry["level"] for entry in warnings["entries"]] == [
        "ERROR",
        "WARNING",
    ]
    assert "Traceback" in warnings["entries"][0]["message"]

    search = read_entries(settings, query="timeout", limit=50)
    assert len(search["entries"]) == 2

    only_llm = read_entries(settings, logger_name="app.llm", limit=50)
    assert [entry["logger"] for entry in only_llm["entries"]] == ["app.llm.ollama"]

    limited = read_entries(settings, limit=1)
    assert len(limited["entries"]) == 1
    assert limited["truncated"] is True


def test_read_entries_rejects_unknown_file_and_lists_rotation(
    tmp_path: Path,
) -> None:
    settings = _settings(tmp_path)
    folder = settings.log_file_path.parent
    folder.mkdir(parents=True, exist_ok=True)
    for name in ("smemo.log.2", "smemo.log.1", "smemo.log"):
        (folder / name).write_text(
            "2026-12-17 10:00:00,000 INFO     app.main: Start\n", encoding="utf-8"
        )

    assert [path.name for path in log_files(settings)] == [
        "smemo.log",
        "smemo.log.1",
        "smemo.log.2",
    ]
    assert read_entries(settings, filename="smemo.log.1")["file"] == "smemo.log.1"

    with pytest.raises(ValueError):
        read_entries(settings, filename="../smemo.log")


def test_logs_endpoint_returns_filtered_entries(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        logging.getLogger("app.test").error("Timeout Testeintrag (API)")
        _flush_handlers()

        response = client.get("/api/system/logs?level=ERROR&q=Timeout")
        assert response.status_code == 200, response.text
        payload = response.json()
        assert payload["log_enabled"] is True
        assert any(
            "Timeout Testeintrag (API)" in entry["message"]
            for entry in payload["entries"]
        )
        assert payload["files"]

        assert client.get("/api/system/logs?file=../smemo.log").status_code == 400


def test_logs_api_and_page_are_admin_only(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    settings = _settings(tmp_path, multi_user=True)
    with TestClient(create_app(settings)) as client:
        assert client.get("/api/system/logs").status_code in {401, 403}

        login = client.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )
        assert login.status_code == 200, login.text
        assert client.get("/api/system/logs").status_code == 200
        assert client.get("/logs", follow_redirects=False).status_code == 200

        headers = {"X-CSRF-Token": client.cookies.get("smemo_csrf") or ""}
        created = client.post(
            "/api/users",
            json={
                "username": "benutzer1",
                "password": USER_PASSWORD,
                "role": "user",
            },
            headers=headers,
        )
        assert created.status_code == 201, created.text

        client.post("/api/auth/logout")
        login = client.post(
            "/api/auth/login",
            json={"username": "benutzer1", "password": USER_PASSWORD},
        )
        assert login.status_code == 200, login.text
        assert client.get("/api/system/logs").status_code == 403
        assert client.get("/logs", follow_redirects=False).status_code == 303
