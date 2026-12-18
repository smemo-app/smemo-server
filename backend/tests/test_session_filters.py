"""Session-Liste: Besitzer-Spalte, Titel-Suche, Datumsfilter und Sortierung."""

from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app

ADMIN_PASSWORD = "AdminPasswort123"
USER_PASSWORD = "BenutzerPasswort123"


@pytest.fixture()
def filter_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    app = create_app(
        Settings(
            data_dir=tmp_path / "data",
            models_dir=tmp_path / "models",
            stt_engine="mock",
            diarization_engine="mock",
            llm_backend="mock",
            api_token="",
            multi_user=True,
            allow_insecure=True,
            max_upload_mb=8,
            max_chunk_mb=4,
        )
    )
    with TestClient(app) as client:
        yield client


def _login(client: TestClient, username: str, password: str) -> dict:
    response = client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _csrf(client: TestClient) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies.get("smemo_csrf") or ""}


def _upload(client: TestClient, wav_bytes, title: str) -> str:
    response = client.post(
        "/api/sessions",
        files={"file": ("filter.wav", wav_bytes(2.0), "audio/wav")},
        data={"title": title},
        headers=_csrf(client),
    )
    assert response.status_code == 201, response.text
    return response.json()["session"]["id"]


def test_sessions_can_be_filtered_and_sorted(
    filter_client: TestClient, wav_bytes, wait_for
) -> None:
    _login(filter_client, "admin", ADMIN_PASSWORD)
    created = filter_client.post(
        "/api/users",
        json={"username": "anna", "password": USER_PASSWORD, "role": "user"},
        headers=_csrf(filter_client),
    )
    assert created.status_code == 201, created.text
    admin_session = _upload(filter_client, wav_bytes, "Zebra Admin")
    wait_for(filter_client, admin_session)

    filter_client.post("/api/auth/logout")
    _login(filter_client, "anna", USER_PASSWORD)
    anna_session = _upload(filter_client, wav_bytes, "Alpha Anna")
    wait_for(filter_client, anna_session)

    # Benutzer sieht nur eigene Aufnahmen (inkl. Besitzer-Name), kein Admin-Flag.
    listing = filter_client.get("/api/sessions").json()
    assert [item["id"] for item in listing["sessions"]] == [anna_session]
    assert listing["sessions"][0]["owner_name"] == "anna"
    assert listing["admin"] is False
    # Benutzer kann den Besitzerfilter nicht auf fremde Konten ausweiten.
    forced = filter_client.get("/api/sessions", params={"user": "admin"}).json()
    assert [item["id"] for item in forced["sessions"]] == [anna_session]

    filter_client.post("/api/auth/logout")
    _login(filter_client, "admin", ADMIN_PASSWORD)
    everything = filter_client.get("/api/sessions").json()
    assert everything["admin"] is True
    # Auch Admins sehen ausschließlich eigene Aufnahmen.
    assert {item["id"] for item in everything["sessions"]} == {admin_session}
    assert {item["owner_name"] for item in everything["sessions"]} == {"admin"}

    # Der Besitzerfilter kann nicht auf fremde Konten ausgeweitet werden.
    by_user = filter_client.get("/api/sessions", params={"user": "anna"}).json()["sessions"]
    assert [item["id"] for item in by_user] == [admin_session]

    search = filter_client.get("/api/sessions", params={"q": "ZEBRA"}).json()["sessions"]
    assert [item["id"] for item in search] == [admin_session]

    titles = filter_client.get(
        "/api/sessions", params={"sort": "title", "direction": "asc"}
    ).json()["sessions"]
    assert [item["title"] for item in titles] == ["Zebra Admin"]

    owners = filter_client.get(
        "/api/sessions", params={"sort": "user", "direction": "asc"}
    ).json()["sessions"]
    assert [item["owner_name"] for item in owners] == ["admin"]

    newest = filter_client.get(
        "/api/sessions", params={"sort": "created_at", "direction": "desc"}
    ).json()["sessions"]
    assert {item["id"] for item in newest} == {admin_session}


def test_date_filter_and_invalid_parameters(filter_client: TestClient, wav_bytes, wait_for) -> None:
    _login(filter_client, "admin", ADMIN_PASSWORD)
    session_id = _upload(filter_client, wav_bytes, "Datumsfilter")
    wait_for(filter_client, session_id)

    today = datetime.now().strftime("%Y-%m-%d")
    tomorrow = (datetime.now() + timedelta(days=1)).strftime("%Y-%m-%d")
    past = "2000-01-01"

    assert [item["id"] for item in filter_client.get(
        "/api/sessions", params={"created_from": past, "created_to": tomorrow}
    ).json()["sessions"]] == [session_id]
    assert filter_client.get(
        "/api/sessions", params={"created_from": tomorrow}
    ).json()["sessions"] == []
    assert filter_client.get(
        "/api/sessions", params={"created_to": past}
    ).json()["sessions"] == []

    # Unsinnige Parameter dürfen keinen 500er auslösen (Whitelist/Validierung).
    fallback = filter_client.get(
        "/api/sessions",
        params={"sort": "hack", "direction": "up", "created_from": "kaputt", "q": "   "},
    )
    assert fallback.status_code == 200
    assert len(fallback.json()["sessions"]) == 1
