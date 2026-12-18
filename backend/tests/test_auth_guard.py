"""Zugriffsschutz ohne Pre-Secret: Login-Pflicht, Härtung, Rate-Limits.

Es gibt keinen gemeinsamen Zugangs-/API-Token mehr – jede Instanz mit
Benutzerkonten verlangt eine Anmeldung. Zusätzlich schützen ein Rate-Limit
je Client-IP (Login) und ein globales DDoS-Limit den Server.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

ADMIN_PASSWORD = "AdminPasswort123"


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        data_dir=tmp_path / "data",
        models_dir=tmp_path / "models",
        stt_engine="mock",
        diarization_engine="mock",
        llm_backend="mock",
        multi_user=True,
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture()
def guard_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    with TestClient(create_app(_settings(tmp_path))) as client:
        yield client


def test_ui_requires_login(guard_client: TestClient) -> None:
    for path in ("/", "/users", "/settings", "/chat"):
        response = guard_client.get(path, follow_redirects=False)
        assert response.status_code == 303, path
        assert response.headers["location"].startswith("/login?next=")


def test_gate_page_is_gone(guard_client: TestClient) -> None:
    assert guard_client.get("/gate").status_code == 404
    assert guard_client.post("/api/auth/gate", json={"token": "x"}).status_code == 404


def test_api_requires_login(guard_client: TestClient) -> None:
    guard_client.cookies.clear()
    assert guard_client.get("/api/sessions").status_code == 401
    assert guard_client.get("/api/system/info").status_code == 401
    # Healthcheck bleibt öffentlich.
    assert guard_client.get("/api/health").status_code == 200


def test_login_then_data(guard_client: TestClient) -> None:
    assert guard_client.get("/api/sessions").status_code == 401
    login = guard_client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    )
    assert login.status_code == 200, login.text
    assert guard_client.get("/api/sessions").status_code == 200
    assert guard_client.get("/", follow_redirects=False).status_code == 200


def test_auth_status_reports_multi_user(guard_client: TestClient) -> None:
    status = guard_client.get("/api/auth/status").json()
    assert status["multi_user"] is True
    # Keine Spuren des früheren Gate-/Token-Konzepts.
    assert "token_required" not in status
    assert "gate_required" not in status


def test_foreign_host_header_is_rejected(guard_client: TestClient) -> None:
    response = guard_client.get("/api/health", headers={"host": "evil.example"})
    assert response.status_code == 400


def test_cross_origin_write_is_rejected(guard_client: TestClient) -> None:
    response = guard_client.post(
        "/api/auth/login",
        json={"username": "admin", "password": ADMIN_PASSWORD},
        headers={"origin": "https://evil.example"},
    )
    assert response.status_code == 403


def test_login_is_rate_limited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Wiederholte Fehlversuche je Client-IP enden mit 429 + Retry-After."""
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    app = create_app(
        _settings(
            tmp_path,
            auth_rate_limit_attempts=2,
            auth_rate_limit_window_seconds=60,
        )
    )
    with TestClient(app) as client:
        payload = {"username": "admin", "password": "definitiv-falsch"}
        assert client.post("/api/auth/login", json=payload).status_code == 401
        assert client.post("/api/auth/login", json=payload).status_code == 401
        blocked = client.post("/api/auth/login", json=payload)
        assert blocked.status_code == 429
        assert blocked.headers["retry-after"]


def test_account_lockout_after_failed_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nach N Fehlversuchen ist das Konto gesperrt – auch mit richtigem Passwort."""
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    app = create_app(
        _settings(
            tmp_path,
            login_max_failed_attempts=2,
            login_lock_minutes=10,
            # Genügend Luft, damit der IP-Zähler nicht zuerst greift.
            auth_rate_limit_attempts=100,
        )
    )
    with TestClient(app) as client:
        wrong = {"username": "admin", "password": "falsch12345"}
        assert client.post("/api/auth/login", json=wrong).status_code == 401
        assert client.post("/api/auth/login", json=wrong).status_code == 401
        # Konto ist jetzt gesperrt: selbst das korrekte Passwort scheitert.
        still_locked = client.post(
            "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
        )
        assert still_locked.status_code == 401


def test_global_request_rate_limit(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Zu viele Anfragen je IP in kurzer Zeit -> 429 (DDoS-Schutz)."""
    app = create_app(
        _settings(
            tmp_path,
            request_rate_limit_attempts=3,
            request_rate_limit_window_seconds=60,
        )
    )
    with TestClient(app) as client:
        # Statik bleibt ausgenommen.
        assert client.get("/static/app.css").status_code == 200
        codes = [client.get("/api/auth/status").status_code for _ in range(5)]
        assert 429 in codes
        assert codes[0] == 200
