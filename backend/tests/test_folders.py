"""Ordner-/Dateiverwaltung: Baum, Umbenennen, Verschieben, Isolation."""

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
        max_upload_mb=8,
        max_chunk_mb=4,
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    with TestClient(create_app(_settings(tmp_path))) as test_client:
        yield test_client


def _login(client: TestClient, username: str, password: str) -> None:
    response = client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text


def _csrf(client: TestClient) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies.get("smemo_csrf") or ""}


def _folder(client: TestClient, name: str, parent_id: str | None = None) -> dict:
    payload: dict = {"name": name}
    if parent_id:
        payload["parent_id"] = parent_id
    response = client.post("/api/folders", json=payload, headers=_csrf(client))
    assert response.status_code == 201, response.text
    return response.json()["folder"]


def _upload(client: TestClient, wav_bytes, title: str) -> str:
    response = client.post(
        "/api/sessions",
        files={"file": ("aufnahme.wav", wav_bytes(2.0), "audio/wav")},
        data={"title": title, "language": "de"},
        headers=_csrf(client),
    )
    assert response.status_code == 201, response.text
    return response.json()["session"]["id"]


def test_folder_tree_create_rename_move_delete(client: TestClient) -> None:
    _login(client, "admin", ADMIN_PASSWORD)
    parent = _folder(client, "Projekte")
    child = _folder(client, "2026", parent["id"])

    listing = client.get("/api/folders").json()["folders"]
    by_id = {item["id"]: item for item in listing}
    assert by_id[parent["id"]]["parent_id"] is None
    assert by_id[child["id"]]["parent_id"] == parent["id"]

    # Umbenennen.
    renamed = client.patch(
        f"/api/folders/{child['id']}", json={"name": "2027"}, headers=_csrf(client)
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["folder"]["name"] == "2027"

    # Verschieben in die Wurzel.
    moved = client.patch(
        f"/api/folders/{child['id']}",
        json={"move": True, "parent_id": None},
        headers=_csrf(client),
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["folder"]["parent_id"] is None

    # Zyklus verhindern: parent unter einen eigenen Unterordner hängen ist verboten.
    inner = _folder(client, "Inner", parent["id"])
    cycle = client.patch(
        f"/api/folders/{parent['id']}",
        json={"move": True, "parent_id": inner["id"]},
        headers=_csrf(client),
    )
    assert cycle.status_code == 400

    # Löschen: Unterordner wandern in den Elternordner.
    grandchild = _folder(client, "Enkel", parent["id"])
    assert client.delete(f"/api/folders/{parent['id']}", headers=_csrf(client)).status_code == 204
    remaining = {item["id"]: item for item in client.get("/api/folders").json()["folders"]}
    assert parent["id"] not in remaining
    assert remaining[grandchild["id"]]["parent_id"] is None


def test_session_move_and_folder_filter(client: TestClient, wav_bytes) -> None:
    _login(client, "admin", ADMIN_PASSWORD)
    folder = _folder(client, "Ablage")
    first = _upload(client, wav_bytes, "Eins")
    second = _upload(client, wav_bytes, "Zwei")

    # Beide starten in der Wurzel.
    root_ids = {s["id"] for s in client.get("/api/sessions", params={"folder": "root"}).json()["sessions"]}
    assert {first, second} <= root_ids

    moved = client.post(
        "/api/sessions/move",
        json={"ids": [first, second], "folder_id": folder["id"]},
        headers=_csrf(client),
    )
    assert moved.status_code == 200, moved.text
    assert moved.json()["moved"] == 2

    in_folder = client.get("/api/sessions", params={"folder": folder["id"]}).json()["sessions"]
    assert {s["id"] for s in in_folder} == {first, second}
    assert all(s["folder_id"] == folder["id"] for s in in_folder)
    # Keine Aufnahme mehr in der Wurzel.
    assert client.get("/api/sessions", params={"folder": "root"}).json()["sessions"] == []

    # Datei umbenennen (Titel) bleibt möglich.
    renamed = client.patch(
        f"/api/sessions/{first}", json={"title": "Eins (neu)"}, headers=_csrf(client)
    )
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()["session"]["title"] == "Eins (neu)"

    # Zurück in die Wurzel.
    client.post(
        "/api/sessions/move",
        json={"ids": [first], "folder_id": None},
        headers=_csrf(client),
    )
    assert {s["id"] for s in client.get("/api/sessions", params={"folder": "root"}).json()["sessions"]} == {first}


def test_folders_are_isolated_between_users(client: TestClient, wav_bytes) -> None:
    _login(client, "admin", ADMIN_PASSWORD)
    admin_folder = _folder(client, "Admin-Ordner")
    admin_session = _upload(client, wav_bytes, "Admin-Aufnahme")
    csrf = _csrf(client)
    created = client.post(
        "/api/users",
        json={"username": "anna", "password": USER_PASSWORD, "role": "user"},
        headers=csrf,
    )
    assert created.status_code == 201, created.text

    client.post("/api/auth/logout")
    _login(client, "anna", USER_PASSWORD)
    # Anna sieht keine fremden Ordner und kann fremde Sessions nicht verschieben.
    assert client.get("/api/folders").json()["folders"] == []
    anna_folder = _folder(client, "Annas Ordner")
    denied = client.post(
        "/api/sessions/move",
        json={"ids": [admin_session], "folder_id": anna_folder["id"]},
        headers=_csrf(client),
    )
    assert denied.status_code == 404
    # Fremden Ordner kann Anna nicht als Elternordner nutzen.
    foreign = client.post(
        "/api/folders",
        json={"name": "X", "parent_id": admin_folder["id"]},
        headers=_csrf(client),
    )
    assert foreign.status_code == 404


def test_context_latest_limit_preference(client: TestClient) -> None:
    _login(client, "admin", ADMIN_PASSWORD)
    me = client.get("/api/auth/me").json()["user"]
    assert me["context_latest_limit"] == 5

    updated = client.patch(
        "/api/auth/preferences", json={"context_latest_limit": 8}, headers=_csrf(client)
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["preferences"]["context_latest_limit"] == 8
    assert client.get("/api/auth/me").json()["user"]["context_latest_limit"] == 8

    # Ungültige Werte werden abgelehnt.
    assert (
        client.patch(
            "/api/auth/preferences", json={"context_latest_limit": 0}, headers=_csrf(client)
        ).status_code
        == 422
    )
