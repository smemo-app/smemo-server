"""Ollama-Modell-Download: Pull-Client, Validierung und Admin-Zugriff."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api.routes_analysis import validate_model_name
from app.config import Settings
from app.llm import LLMError
from app.llm.ollama import OllamaClient
from app.main import create_app

ADMIN_PASSWORD = "AdminPasswort123"
USER_PASSWORD = "BenutzerPasswort123"


class FakeResponse:
    def __init__(self, lines: list[str], *, status_code: int = 200, body: bytes = b"") -> None:
        self._lines = lines
        self.status_code = status_code
        self._body = body

    async def aread(self) -> bytes:
        return self._body

    async def aiter_lines(self):
        for line in self._lines:
            yield line


class FakeStream:
    def __init__(self, response: FakeResponse) -> None:
        self._response = response

    async def __aenter__(self) -> FakeResponse:
        return self._response

    async def __aexit__(self, *args: object) -> bool:
        return False


class FakeHTTP:
    def __init__(self, response: FakeResponse) -> None:
        self.response = response
        self.calls: list[tuple[str, str, dict]] = []

    def stream(self, method: str, url: str, **kwargs: object) -> FakeStream:
        self.calls.append((method, url, dict(kwargs)))
        return FakeStream(self.response)


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "data_dir": tmp_path / "data",
        "models_dir": tmp_path / "models",
        "stt_engine": "mock",
        "diarization_engine": "mock",
        "llm_backend": "ollama",
        "ollama_url": "http://127.0.0.1:9",
        "api_token": "",
        "multi_user": False,
        "allow_insecure": True,
        "log_file": "off",
    }
    values.update(overrides)
    return Settings(**values)


def test_validate_model_name() -> None:
    assert validate_model_name(" llama3.2:1b ") == "llama3.2:1b"
    assert validate_model_name("qwen2.5:7b-instruct-q4_K_M") == "qwen2.5:7b-instruct-q4_K_M"
    assert validate_model_name("hf.co/user/model:Q4") == "hf.co/user/model:Q4"

    for bad in ("", "  ", "mo del", "../etc/passwd", "model;rm -rf /"):
        with pytest.raises(HTTPException) as info:
            validate_model_name(bad)
        assert info.value.status_code == 400


def test_pull_model_reports_progress_and_payload(tmp_path: Path) -> None:
    fake = FakeHTTP(
        FakeResponse(
            [
                '{"status": "pulling manifest"}',
                '{"status": "downloading", "completed": 50, "total": 100}',
                '{"status": "success"}',
            ]
        )
    )
    client = OllamaClient(_settings(tmp_path), client=fake)
    events: list[dict] = []

    asyncio.run(client.pull_model("llama3.2:1b", progress=events.append))

    assert [event["status"] for event in events] == [
        "pulling manifest",
        "downloading",
        "success",
    ]
    assert events[1]["completed"] == 50
    assert events[1]["total"] == 100
    method, url, kwargs = fake.calls[0]
    assert (method, url) == ("POST", "/api/pull")
    assert kwargs["json"]["name"] == "llama3.2:1b"
    assert kwargs["timeout"] is not None


def test_pull_model_raises_on_ollama_error_line(tmp_path: Path) -> None:
    fake = FakeHTTP(
        FakeResponse(['{"error": "pull model manifest: file does not exist"}'])
    )
    client = OllamaClient(_settings(tmp_path), client=fake)

    with pytest.raises(LLMError, match="file does not exist"):
        asyncio.run(client.pull_model("gibtsnicht:1b"))


def test_pull_model_raises_on_http_error(tmp_path: Path) -> None:
    fake = FakeHTTP(FakeResponse([], status_code=404, body=b"model not found"))
    client = OllamaClient(_settings(tmp_path), client=fake)

    with pytest.raises(LLMError, match="Ollama-Fehler 404"):
        asyncio.run(client.pull_model("unbekannt:1b"))


def test_pull_endpoint_rejects_non_ollama_provider(tmp_path: Path) -> None:
    settings = _settings(tmp_path, llm_backend="mock")

    with TestClient(create_app(settings)) as client:
        response = client.post("/api/llm/models/pull", json={"model": "llama3.2:1b"})

    assert response.status_code == 400
    assert "Ollama" in response.json()["detail"]


def test_settings_page_shows_model_download(tmp_path: Path) -> None:
    settings = _settings(tmp_path, llm_backend="mock")

    with TestClient(create_app(settings)) as client:
        page = client.get("/settings")

    assert page.status_code == 200
    assert "Ollama-Modell herunterladen" in page.text
    assert "ollama.com/library" in page.text
    assert "/static/page-settings.js" in page.text


def test_pull_endpoint_is_admin_only_and_runs_job(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    settings = _settings(tmp_path, multi_user=True)

    with TestClient(create_app(settings)) as client:
        # Ohne Anmeldung kein Zugriff.
        assert client.post(
            "/api/llm/models/pull", json={"model": "llama3.2:1b"}
        ).status_code in {401, 403}
        assert client.get("/api/llm/models/pull").status_code in {401, 403}

        login = client.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )
        assert login.status_code == 200, login.text
        headers = {"X-CSRF-Token": client.cookies.get("smemo_csrf") or ""}

        started = client.post(
            "/api/llm/models/pull", json={"model": "llama3.2:1b"}, headers=headers
        )
        assert started.status_code == 202, started.text
        job = started.json()["job"]
        assert job["status"] == "running"
        assert job["model"] == "llama3.2:1b"

        # Ollama ist hier nicht erreichbar (Port 9) – der Job endet mit Fehler.
        status = job
        deadline = time.time() + 10
        while time.time() < deadline:
            status = client.get("/api/llm/models/pull").json()["job"]
            if status["status"] in {"done", "error"}:
                break
            time.sleep(0.1)
        assert status["status"] == "error"
        assert "Ollama" in status["detail"]

        # Ein normales Konto darf weder starten noch den Status sehen.
        created = client.post(
            "/api/users",
            json={"username": "benutzer1", "password": USER_PASSWORD, "role": "user"},
            headers=headers,
        )
        assert created.status_code == 201, created.text
        client.post("/api/auth/logout")
        login = client.post(
            "/api/auth/login",
            json={"username": "benutzer1", "password": USER_PASSWORD},
        )
        assert login.status_code == 200, login.text
        user_headers = {"X-CSRF-Token": client.cookies.get("smemo_csrf") or ""}
        assert client.post(
            "/api/llm/models/pull", json={"model": "llama3.2:1b"}, headers=user_headers
        ).status_code == 403
        assert client.get("/api/llm/models/pull").status_code == 403
