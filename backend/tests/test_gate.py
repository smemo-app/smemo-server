"""Zugangs-Token (Gate): ohne Token kein Login, ohne Login keine Daten."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

TOKEN = "ZugangsToken-123456"
ADMIN_PASSWORD = "AdminPasswort123"


@pytest.fixture()
def gate_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            models_dir=tmp_path / "models",
            stt_engine="mock",
            diarization_engine="mock",
            llm_backend="mock",
            api_token=TOKEN,
            multi_user=True,
            # Bewusst aktiv: dieser Block prüft den Token als Break-Glass-Zugang.
            break_glass=True,
        )
    )
    with TestClient(app) as client:
        yield client


def test_ui_requires_gate_token(gate_client: TestClient) -> None:
    for path, target in (("/", "/"), ("/login", "/login"), ("/users", "/users")):
        response = gate_client.get(path, follow_redirects=False)
        assert response.status_code == 303, path
        assert response.headers["location"] == f"/gate?next={target}"
    page = gate_client.get("/gate")
    assert page.status_code == 200
    assert 'id="gate-form"' in page.text
    assert "/static/page-gate.js" in page.text


def test_wrong_gate_token_is_rejected(gate_client: TestClient) -> None:
    response = gate_client.post("/api/auth/gate", json={"token": "falsch"})
    assert response.status_code == 401
    assert gate_client.get("/login", follow_redirects=False).status_code == 303


def test_login_without_gate_is_forbidden(gate_client: TestClient) -> None:
    response = gate_client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    )
    assert response.status_code == 403
    assert "Zugangs-Token" in response.text


def test_gate_then_login_then_data(gate_client: TestClient) -> None:
    accepted = gate_client.post("/api/auth/gate", json={"token": TOKEN})
    assert accepted.status_code == 200
    assert accepted.json()["gate_required"] is True

    # Gate-Cookie allein reicht NICHT für Daten -> Login ist Pflicht.
    assert gate_client.get("/api/sessions").status_code == 401
    assert gate_client.get("/login", follow_redirects=False).status_code == 200

    login = gate_client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    )
    assert login.status_code == 200, login.text
    assert gate_client.get("/api/sessions").status_code == 200
    assert gate_client.get("/", follow_redirects=False).status_code == 200


def test_gate_status_reports_state(gate_client: TestClient) -> None:
    before = gate_client.get("/api/auth/status").json()
    assert before["gate_required"] is True
    assert before["gate_ok"] is False
    gate_client.post("/api/auth/gate", json={"token": TOKEN})
    after = gate_client.get("/api/auth/status").json()
    assert after["gate_ok"] is True


def test_header_token_covers_gate_and_break_glass(gate_client: TestClient) -> None:
    """CLI/Aufnahme-Client: ``X-API-Token`` erfüllt das Gate und bleibt Break-Glass."""
    headers = {"X-API-Token": TOKEN}
    assert gate_client.get("/login", headers=headers, follow_redirects=False).status_code == 200
    assert gate_client.get("/api/sessions", headers=headers).status_code == 200


def test_gate_is_inactive_without_configured_token(client) -> None:
    """``allow_insecure=True`` (Tests) startet ohne Gate – bewusst, nicht still."""
    assert client.get("/", follow_redirects=False).status_code == 200
    assert client.get("/api/auth/status").json()["gate_required"] is False


# --- Pre-Secret ist Pflicht (Fail-closed) -----------------------------------
def test_start_without_pre_secret_fails(tmp_path: Path) -> None:
    """Ohne ``SMEMO_API_TOKEN`` und ohne ``allow_insecure`` startet nichts."""
    with pytest.raises(RuntimeError) as excinfo:
        create_app(
            Settings(
                data_dir=tmp_path / "data",
                models_dir=tmp_path / "models",
                stt_engine="mock",
                diarization_engine="mock",
                llm_backend="mock",
                api_token="",
            )
        )
    assert "SMEMO_API_TOKEN" in str(excinfo.value)


@pytest.fixture()
def drop_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    app = create_app(
        Settings(
            data_dir=tmp_path / "data-drop",
            models_dir=tmp_path / "models-drop",
            stt_engine="mock",
            diarization_engine="mock",
            llm_backend="mock",
            api_token=TOKEN,
            multi_user=True,
            break_glass=True,
            gate_mode="drop",
        )
    )
    with TestClient(app) as client:
        yield client


def test_drop_mode_returns_empty_404(drop_client: TestClient) -> None:
    for path in ("/api/sessions", "/users", "/", "/api/system/info"):
        response = drop_client.get(path, follow_redirects=False)
        assert response.status_code == 404, path
        assert response.text == "", path
    # Die Zugangsseite selbst bleibt erreichbar.
    assert drop_client.get("/gate").status_code == 200
    assert drop_client.get("/static/app.css").status_code == 200


def test_drop_mode_gate_then_login(drop_client: TestClient) -> None:
    accepted = drop_client.post("/api/auth/gate", json={"token": TOKEN})
    assert accepted.status_code == 200
    login = drop_client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    )
    assert login.status_code == 200, login.text
    assert drop_client.get("/api/sessions").status_code == 200


def test_break_glass_can_be_disabled(tmp_path: Path) -> None:
    """Mit ``break_glass=false`` gewährt das Pre-Secret keine Adminrechte."""
    app = create_app(
        Settings(
            data_dir=tmp_path / "data-bg",
            models_dir=tmp_path / "models-bg",
            stt_engine="mock",
            diarization_engine="mock",
            llm_backend="mock",
            api_token=TOKEN,
            multi_user=True,
            break_glass=False,
        )
    )
    with TestClient(app) as client:
        response = client.get("/api/sessions", headers={"X-API-Token": TOKEN})
        assert response.status_code == 401


def test_token_cookie_stores_only_digest(tmp_path: Path) -> None:
    """Altbetrieb: der Roh-Token liegt nicht im Cookie, nur sein SHA-256-Digest."""
    import hashlib

    app = create_app(
        Settings(
            data_dir=tmp_path / "data-cookie",
            models_dir=tmp_path / "models-cookie",
            stt_engine="mock",
            diarization_engine="mock",
            llm_backend="mock",
            api_token=TOKEN,
            multi_user=False,
        )
    )
    with TestClient(app) as client:
        response = client.post("/api/auth/login", json={"token": TOKEN})
        assert response.status_code == 200
        cookie = client.cookies.get("smemo_token")
        assert cookie and cookie != TOKEN
        assert cookie == hashlib.sha256(TOKEN.encode()).hexdigest()
        # Der Digest-Cookie authentifiziert weiterhin (Altbetrieb/Browser).
        assert client.get("/api/sessions").status_code == 200


def test_foreign_host_header_is_rejected(gate_client: TestClient) -> None:
    response = gate_client.get("/api/health", headers={"host": "evil.example"})
    assert response.status_code == 400


def test_login_is_rate_limited(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Wiederholte Fehlversuche je Client-IP enden mit 429 + Retry-After."""
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    app = create_app(
        Settings(
            data_dir=tmp_path / "data-rate",
            models_dir=tmp_path / "models-rate",
            stt_engine="mock",
            diarization_engine="mock",
            llm_backend="mock",
            api_token="",
            multi_user=True,
            allow_insecure=True,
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
        # Auch der Token-Login (Altbetrieb) nutzt denselben Zähler.
        assert client.post("/api/auth/login", json={"token": "falsch"}).status_code == 429


def test_cross_origin_write_is_rejected(gate_client: TestClient) -> None:
    response = gate_client.post(
        "/api/auth/gate",
        json={"token": TOKEN},
        headers={"origin": "https://evil.example"},
    )
    assert response.status_code == 403

