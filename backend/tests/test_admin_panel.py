"""Dashboard (Plan 08) und Control Panel (Plan 10)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

ADMIN_PASSWORD = "AdminPasswort123"
USER_PASSWORD = "BenutzerPasswort123"


def utc_now_minus(seconds: int) -> str:
    """ISO-Zeitstempel ``seconds`` Sekunden in der Vergangenheit (UTC)."""
    return (datetime.now(timezone.utc) - timedelta(seconds=seconds)).isoformat(timespec="seconds")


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


def test_dashboard_survives_deleted_session_events(
    users_client: TestClient, wav_bytes, wait_for
) -> None:
    """Gelöschte Aufnahmen dürfen das Dashboard nicht mehr sprengen.

    Früher blieben die versiegelten ``events`` einer gelöschten Session als
    Waisen zurück. Ohne Session ließ sich die Meldung keinem Besitzer-Schlüssel
    mehr zuordnen, die Entschlüsselung schlug fehl und das Dashboard antwortete
    mit 500. Regressionstest für genau diesen Fall.
    """
    users_client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    )
    csrf = {"X-CSRF-Token": users_client.cookies.get("smemo_csrf") or ""}
    created = users_client.post(
        "/api/users",
        json={"username": "anna", "password": USER_PASSWORD, "role": "user"},
        headers=csrf,
    )
    assert created.status_code == 201, created.text

    users_client.post("/api/auth/logout")
    users_client.post(
        "/api/auth/login", json={"username": "anna", "password": USER_PASSWORD}
    )
    csrf = {"X-CSRF-Token": users_client.cookies.get("smemo_csrf") or ""}
    uploaded = users_client.post(
        "/api/sessions",
        files={"file": ("aufnahme.wav", wav_bytes(2.0), "audio/wav")},
        data={"title": "Annas Aufnahme", "language": "de"},
        headers=csrf,
    )
    assert uploaded.status_code == 201, uploaded.text
    session_id = uploaded.json()["session"]["id"]
    wait_for(users_client, session_id)

    deleted = users_client.delete(f"/api/sessions/{session_id}", headers=csrf)
    assert deleted.status_code == 204, deleted.text

    users_client.post("/api/auth/logout")
    users_client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    )
    dashboard = users_client.get("/api/dashboard")
    assert dashboard.status_code == 200, dashboard.text
    assert dashboard.json()["events"] == []


# --- Admin-Warteschlange ---------------------------------------------------
def _queued_session(client: TestClient, title: str, status: str = "queued") -> str:
    """Direkt eine Session in die DB legen (ohne echte Verarbeitung)."""
    from app import repository as repo

    ctx = client.app.state.context
    session = repo.create_session(
        ctx.db, title=title, status=status, source="upload"
    )
    return session["id"]


def test_queue_lists_active_job(panel_client: TestClient) -> None:
    session_id = _queued_session(panel_client, "Wartender Auftrag")
    data = panel_client.get("/api/system/queue").json()
    entry = next((item for item in data["queue"] if item["id"] == session_id), None)
    assert entry is not None, data
    assert entry["status"] == "queued"
    # Im Einzelbetrieb (ohne Konten) ist der Titel sichtbar.
    assert entry["title"] == "Wartender Auftrag"
    assert entry["mine"] is True
    assert "stuck_after_seconds" in data
    # Noch kein Verarbeitungsstart -> wartet (Zeit seit dem Einreihen).
    assert entry["elapsed_kind"] == "waiting"
    assert entry["elapsed_seconds"] >= 0


def test_queue_reports_running_job_duration(panel_client: TestClient) -> None:
    from app import repository as repo

    session_id = _queued_session(panel_client, "Läuft gerade", status="transcribing")
    ctx = panel_client.app.state.context
    repo.update_session(ctx.db, session_id, started_at=utc_now_minus(30))
    entry = next(
        item for item in panel_client.get("/api/system/queue").json()["queue"]
        if item["id"] == session_id
    )
    # Laufzeit wird ab dem Verarbeitungsstart berechnet (nicht ab Erstellung).
    assert entry["elapsed_kind"] == "running"
    assert entry["elapsed_seconds"] >= 29
    assert entry["started_at"]



def test_queue_cancel_marks_failed(panel_client: TestClient) -> None:
    session_id = _queued_session(panel_client, "Hängt fest")
    response = panel_client.post(f"/api/system/queue/{session_id}/cancel")
    assert response.status_code == 202, response.text
    session = panel_client.get(f"/api/sessions/{session_id}").json()["session"]
    assert session["status"] == "failed"
    assert "abgebrochen" in session["error"].lower()
    # Nach dem Abbruch ist der Auftrag nicht mehr in der Warteschlange.
    remaining = [item["id"] for item in panel_client.get("/api/system/queue").json()["queue"]]
    assert session_id not in remaining


def test_queue_delete_removes_session(panel_client: TestClient) -> None:
    session_id = _queued_session(panel_client, "Wegwerfen")
    response = panel_client.delete(f"/api/system/queue/{session_id}")
    assert response.status_code == 204, response.text
    assert panel_client.get(f"/api/sessions/{session_id}").status_code == 404


def test_queue_cancel_rejects_finished_job(panel_client: TestClient) -> None:
    session_id = _queued_session(panel_client, "Schon fertig", status="completed")
    response = panel_client.post(f"/api/system/queue/{session_id}/cancel")
    assert response.status_code == 409, response.text


def test_session_cancel_aborts_own_processing(panel_client: TestClient) -> None:
    """Nutzer können ihre eigene laufende Verarbeitung abbrechen."""
    session_id = _queued_session(panel_client, "Eigener Abbruch")
    response = panel_client.post(f"/api/sessions/{session_id}/cancel")
    assert response.status_code == 202, response.text
    session = panel_client.get(f"/api/sessions/{session_id}").json()["session"]
    assert session["status"] == "failed"
    assert "abgebrochen" in session["error"].lower()


def test_session_cancel_rejects_finished(panel_client: TestClient) -> None:
    session_id = _queued_session(panel_client, "Fertig gelaufen", status="completed")
    response = panel_client.post(f"/api/sessions/{session_id}/cancel")
    assert response.status_code == 409, response.text


def test_queue_is_admin_only_in_multi_user(users_client: TestClient) -> None:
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
    assert users_client.get("/api/system/queue").status_code == 200

    users_client.post("/api/auth/logout")
    users_client.post(
        "/api/auth/login", json={"username": "anna", "password": USER_PASSWORD}
    )
    assert users_client.get("/api/system/queue").status_code == 403
