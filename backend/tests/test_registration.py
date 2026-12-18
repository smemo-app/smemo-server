"""Konten werden ausschließlich vom Admin angelegt – keine Selbstregistrierung.

Die frühere Selbst-Registrierung (``/api/auth/register``, Seite ``/register``)
wurde entfernt. Benutzer legt nur ein Administrator über ``POST /api/users`` an.
"""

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
        multi_user=True,
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    with TestClient(create_app(_settings(tmp_path))) as test_client:
        yield test_client


def _login_admin(client: TestClient) -> dict[str, str]:
    response = client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    )
    assert response.status_code == 200, response.text
    return {"X-CSRF-Token": client.cookies.get("smemo_csrf") or ""}


def test_registration_endpoint_is_gone(client: TestClient) -> None:
    response = client.post(
        "/api/auth/register", json={"username": "anna", "password": USER_PASSWORD}
    )
    assert response.status_code == 404


def test_register_page_is_gone(client: TestClient) -> None:
    assert client.get("/register").status_code == 404


def test_auth_status_has_no_registration_flag(client: TestClient) -> None:
    assert "registration" not in client.get("/api/auth/status").json()


def test_login_page_has_no_registration_button(client: TestClient) -> None:
    page = client.get("/login")
    assert page.status_code == 200
    assert 'id="register-link"' not in page.text
    assert 'href="/register"' not in page.text
    assert "Konto erstellen" not in page.text


def test_login_displays_logo_before_authentication(client: TestClient) -> None:
    page = client.get("/login")
    assert 'class="login-logo" src="/static/logo.png?' in page.text
    assert 'id="login-form"' in page.text
    assert 'id="login-link"' not in page.text
    assert 'id="status-badge"' not in page.text
    assert 'id="lang-select"' in page.text
    assert 'data-submitting="Anmelden …"' in page.text
    english = client.get("/login", headers={"Accept-Language": "en"})
    assert 'data-submitting="Signing in …"' in english.text
    logo = client.get("/static/logo.png")
    assert logo.status_code == 200 and logo.headers["content-type"] == "image/png"


def test_admin_creates_user_who_can_log_in(client: TestClient) -> None:
    csrf = _login_admin(client)
    created = client.post(
        "/api/users",
        json={"username": "anna", "password": USER_PASSWORD, "role": "user"},
        headers=csrf,
    )
    assert created.status_code == 201, created.text
    assert created.json()["username"] == "anna"
    assert created.json()["role"] == "user"

    # Abmelden, dann als der neu angelegte Benutzer anmelden.
    client.post("/api/auth/logout")
    login = client.post(
        "/api/auth/login", json={"username": "anna", "password": USER_PASSWORD}
    )
    assert login.status_code == 200, login.text
    assert client.get("/api/auth/me").json()["authenticated"] is True
