"""Geräte-Anmeldung (RFC 8628): Code starten, im Browser bestätigen, Sitzung holen."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

ADMIN_PASSWORD = "AdminPasswort123"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        models_dir=tmp_path / "models",
        stt_engine="mock",
        diarization_engine="mock",
        llm_backend="mock",
        multi_user=True,
        max_upload_mb=8,
        max_chunk_mb=4,
    )


@pytest.fixture()
def device_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        yield client


def _login(client: TestClient) -> None:
    response = client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    )
    assert response.status_code == 200, response.text


def _csrf(client: TestClient) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies.get("smemo_csrf") or ""}


def test_full_device_flow(device_client: TestClient) -> None:
    started = device_client.post("/api/auth/device/start", json={"client_name": "Smemo Aufnahme"})
    assert started.status_code == 200, started.text
    info = started.json()
    assert info["device_code"]
    assert len(info["user_code"]) == 9  # XXXX-XXXX
    assert info["verification_uri"].endswith("/device")
    assert info["user_code"] in info["verification_uri_complete"]

    # App fragt ab: noch nicht bestätigt.
    pending = device_client.post(
        "/api/auth/device/token", json={"device_code": info["device_code"]}
    ).json()
    assert pending["status"] == "pending"

    # Zweite Abfrage zu schnell -> slow_down (RFC 8628).
    slow = device_client.post(
        "/api/auth/device/token", json={"device_code": info["device_code"]}
    ).json()
    assert slow["status"] == "slow_down"

    # Bestätigung ohne Anmeldung ist nicht erlaubt.
    assert (
        device_client.post(
            "/api/auth/device/approve",
            json={"user_code": info["user_code"], "approve": True},
        ).status_code
        == 401
    )

    _login(device_client)
    approved = device_client.post(
        "/api/auth/device/approve",
        json={"user_code": info["user_code"], "approve": True},
        headers=_csrf(device_client),
    )
    assert approved.status_code == 200, approved.text
    assert approved.json()["status"] == "approved"

    # App erhält die Sitzung (auch direkt nach der Bestätigung, kein slow_down).
    token_response = device_client.post(
        "/api/auth/device/token", json={"device_code": info["device_code"]}
    )
    assert token_response.status_code == 200
    payload = token_response.json()
    assert payload["status"] == "approved"
    assert payload["token"]
    assert payload["user"]["username"] == "admin"

    # Das Token funktioniert als Bearer (wie ein normaler Login).
    sessions = device_client.get(
        "/api/sessions", headers={"Authorization": f"Bearer {payload['token']}"}
    )
    assert sessions.status_code == 200

    # Einmalig: eine erneute Abfrage liefert keinen zweiten Token mehr.
    again = device_client.post(
        "/api/auth/device/token", json={"device_code": info["device_code"]}
    ).json()
    assert again["status"] == "expired"


def test_device_deny(device_client: TestClient) -> None:
    info = device_client.post("/api/auth/device/start", json={}).json()
    _login(device_client)
    denied = device_client.post(
        "/api/auth/device/approve",
        json={"user_code": info["user_code"], "approve": False},
        headers=_csrf(device_client),
    )
    assert denied.json()["status"] == "denied"
    result = device_client.post(
        "/api/auth/device/token", json={"device_code": info["device_code"]}
    ).json()
    assert result["status"] == "denied"


def test_device_unknown_codes(device_client: TestClient) -> None:
    unknown = device_client.post(
        "/api/auth/device/token", json={"device_code": "gibts-nicht"}
    ).json()
    assert unknown["status"] == "expired"

    _login(device_client)
    bad = device_client.post(
        "/api/auth/device/approve",
        json={"user_code": "ZZZZ-ZZZZ", "approve": True},
        headers=_csrf(device_client),
    )
    assert bad.status_code == 400
    assert "unbekannt" in bad.json()["detail"]


def test_device_user_code_is_normalized(device_client: TestClient) -> None:
    """Kleinschreibung und fehlender Bindestrich sind erlaubt."""
    info = device_client.post("/api/auth/device/start", json={}).json()
    _login(device_client)
    compact = info["user_code"].replace("-", "").lower()
    approved = device_client.post(
        "/api/auth/device/approve",
        json={"user_code": compact, "approve": True},
        headers=_csrf(device_client),
    )
    assert approved.status_code == 200, approved.text


def test_device_page_requires_login(device_client: TestClient) -> None:
    page = device_client.get("/device", follow_redirects=False)
    assert page.status_code == 303
    assert "/login" in page.headers["location"]


def test_device_page_renders_for_user(device_client: TestClient) -> None:
    _login(device_client)
    page = device_client.get("/device?code=ABCD-EFGH")
    assert page.status_code == 200
    assert 'id="device-code-input"' in page.text
    assert "ABCD-EFGH" in page.text


def test_device_page_is_never_collapsed(device_client: TestClient) -> None:
    """Die Gerätebestätigung darf kein einklappbarer Abschnitt sein.

    Wird sie wie andere Panels behandelt, liegt das Formular im eingeklappten
    Body und der Toggle darin – im Browser ist dann nichts mehr zu sehen.
    """
    _login(device_client)
    page = device_client.get("/device?code=ABCD-EFGH")
    assert "panel login-panel" in page.text
    script = device_client.get("/static/page-device.js")
    assert script.status_code == 200
    assert "collapsed" in script.text
    app_js = device_client.get("/static/app.js")
    assert 'classList.contains("login-panel")' in app_js.text


def test_device_success_hides_form(device_client: TestClient) -> None:
    """Nach Bestätigung/Ablehnung verschwinden Code-Feld und Buttons."""
    script = device_client.get("/static/page-device.js")
    assert script.status_code == 200
    assert 'form.classList.add("hidden")' in script.text
