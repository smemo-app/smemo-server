"""Selbst-Registrierung: Konto anlegen nur mit gültigem Zugangs-Token (Gate)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

TOKEN = "RegistrierungsToken-123456"
PASSWORD = "BenutzerPasswort123"


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        data_dir=tmp_path / "data",
        models_dir=tmp_path / "models",
        stt_engine="mock",
        diarization_engine="mock",
        llm_backend="mock",
        api_token=TOKEN,
        multi_user=True,
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture()
def client(tmp_path: Path):
    with TestClient(create_app(_settings(tmp_path))) as test_client:
        yield test_client


def _gate(client: TestClient) -> None:
    response = client.post("/api/auth/gate", json={"token": TOKEN})
    assert response.status_code == 200, response.text


def _register(client: TestClient, username: str, password: str = PASSWORD):
    return client.post(
        "/api/auth/register",
        json={"username": username, "password": password},
        headers={"X-API-Token": TOKEN},
    )


def test_registration_requires_gate_token(client: TestClient) -> None:
    denied = client.post(
        "/api/auth/register", json={"username": "anna", "password": PASSWORD}
    )
    assert denied.status_code == 403
    assert "Zugangs-Token" in denied.text

    _gate(client)
    created = client.post(
        "/api/auth/register", json={"username": "anna", "password": PASSWORD}
    )
    assert created.status_code == 200, created.text


def test_registration_creates_user_and_logs_in(client: TestClient) -> None:
    _gate(client)
    response = client.post(
        "/api/auth/register", json={"username": "anna", "password": PASSWORD}
    )
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["registered"] is True
    assert payload["user"]["username"] == "anna"
    assert payload["user"]["role"] == "user"
    assert payload["csrf_token"]

    # Direkt angemeldet (Cookie gesetzt)
    assert client.get("/api/auth/me").json()["authenticated"] is True
    assert client.get("/api/sessions").status_code == 200

    # Später erneut anmelden
    client.post("/api/auth/logout")
    login = client.post(
        "/api/auth/login", json={"username": "anna", "password": PASSWORD}
    )
    assert login.status_code == 200, login.text


def test_registration_rejects_weak_password_and_duplicates(
    client: TestClient,
) -> None:
    _gate(client)
    weak = client.post(
        "/api/auth/register", json={"username": "weak", "password": "kurz1234"}
    )
    assert weak.status_code == 400
    assert "mindestens 10" in weak.text

    assert _register(client, "anna").status_code == 200
    duplicate = _register(client, "anna")
    assert duplicate.status_code == 400
    assert "vergeben" in duplicate.text

    reserved = _register(client, "admin")
    assert reserved.status_code == 400


def test_registration_can_be_disabled(tmp_path: Path) -> None:
    with TestClient(
        create_app(_settings(tmp_path, allow_registration=False))
    ) as client:
        _gate(client)
        response = client.post(
            "/api/auth/register", json={"username": "anna", "password": PASSWORD}
        )
        assert response.status_code == 403
        assert "deaktiviert" in response.text
        assert client.get("/api/auth/status").json()["registration"] is False


def test_register_page_requires_gate_and_renders(client: TestClient) -> None:
    page = client.get("/register", follow_redirects=False)
    assert page.status_code == 303
    assert page.headers["location"] == "/gate?next=/register"

    _gate(client)
    rendered = client.get("/register")
    assert rendered.status_code == 200
    assert 'id="register-form"' in rendered.text
    assert "/static/page-register.js" in rendered.text
    assert client.get("/api/auth/status").json()["registration"] is True


def test_login_page_shows_registration_button(client: TestClient) -> None:
    _gate(client)
    page = client.get("/login")

    assert page.status_code == 200
    assert 'id="register-link"' in page.text
    assert 'href="/register"' in page.text
    assert "Konto erstellen" in page.text
    assert "button primary" in page.text


def test_login_page_hides_registration_button_when_disabled(
    tmp_path: Path,
) -> None:
    with TestClient(
        create_app(_settings(tmp_path, allow_registration=False))
    ) as client:
        _gate(client)
        page = client.get("/login")

    assert page.status_code == 200
    assert 'id="register-link"' not in page.text
    assert "Konto erstellen" not in page.text
