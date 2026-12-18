"""Dashboard (Plan 08) und Control Panel (Plan 10)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

ADMIN_PASSWORD = "AdminPasswort123"
USER_PASSWORD = "BenutzerPasswort123"


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        data_dir=tmp_path / "data",
        models_dir=tmp_path / "models",
        stt_engine="mock",
        diarization_engine="mock",
        llm_backend="mock",
        multi_user=False,
        certs_dir=tmp_path / "certs",
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture()
def panel_client(tmp_path: Path):
    with TestClient(create_app(_settings(tmp_path))) as client:
        yield client


@pytest.fixture()
def users_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    with TestClient(create_app(_settings(tmp_path, multi_user=True))) as client:
        yield client


def test_dashboard_reports_fields(panel_client: TestClient) -> None:
    response = panel_client.get("/api/dashboard")
    assert response.status_code == 200, response.text
    data = response.json()
    assert {"sessions", "analyses", "chats", "storage_bytes", "models", "events"} <= set(data)
    assert "total" in data["sessions"]
    assert "raw" in data["storage_bytes"]


def test_share_token_endpoints_are_gone(panel_client: TestClient) -> None:
    """Der frühere Share-/Zugangs-Token wurde vollständig entfernt."""
    assert panel_client.get("/api/system/share-token").status_code == 404
    assert panel_client.post("/api/system/share-token/rotate").status_code == 404


def test_tls_renew_creates_certificate(panel_client: TestClient, tmp_path: Path) -> None:
    result = panel_client.post("/api/system/tls/renew")
    assert result.status_code == 200, result.text
    data = result.json()
    assert data["renewed"] is True
    assert data["not_after"]
    assert (tmp_path / "certs" / "server.crt").is_file()


def test_dashboard_is_admin_only_in_multi_user(users_client: TestClient) -> None:
    login = users_client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    )
    assert login.status_code == 200, login.text
    csrf = {"X-CSRF-Token": users_client.cookies.get("smemo_csrf") or ""}
    created = users_client.post(
        "/api/users",
        json={"username": "anna", "password": USER_PASSWORD, "role": "user"},
        headers=csrf,
    )
    assert created.status_code == 201, created.text
    assert users_client.get("/api/dashboard").status_code == 200

    users_client.post("/api/auth/logout")
    users_client.post("/api/auth/login", json={"username": "anna", "password": USER_PASSWORD})
    assert users_client.get("/api/dashboard").status_code == 403
