"""Globale Personen + Zusammenführen (Plan 06)."""

from __future__ import annotations

import sqlite3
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
        api_token="",
        multi_user=False,
        allow_insecure=True,
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture()
def people_client(tmp_path: Path):
    with TestClient(create_app(_settings(tmp_path))) as client:
        yield client


@pytest.fixture()
def users_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    with TestClient(create_app(_settings(tmp_path, multi_user=True))) as client:
        yield client


def test_person_crud_and_sealing(people_client: TestClient, tmp_path: Path) -> None:
    created = people_client.post("/api/people", json={"name": "Anna Beispiel"})
    assert created.status_code == 201, created.text
    person = created.json()["person"]
    assert person["name"] == "Anna Beispiel"

    listing = people_client.get("/api/people").json()["people"]
    assert any(item["id"] == person["id"] for item in listing)

    renamed = people_client.patch(f"/api/people/{person['id']}", json={"name": "Anna B."})
    assert renamed.json()["person"]["name"] == "Anna B."

    # Name liegt versiegelt in der DB.
    connection = sqlite3.connect(str(tmp_path / "data" / "smemo.sqlite3"))
    try:
        raw = connection.execute("SELECT name FROM people").fetchone()[0]
    finally:
        connection.close()
    assert "Anna" not in raw and raw.startswith("{")


def test_merge_people(people_client: TestClient) -> None:
    source = people_client.post("/api/people", json={"name": "Doppelt"}).json()["person"]
    target = people_client.post("/api/people", json={"name": "Original"}).json()["person"]

    result = people_client.post(
        "/api/people/merge",
        json={"source_ids": [source["id"]], "target_id": target["id"]},
    )
    assert result.status_code == 200, result.text

    ids = {p["id"] for p in people_client.get("/api/people").json()["people"]}
    assert target["id"] in ids
    assert source["id"] not in ids


def test_assign_person_to_cluster_unknown_session(people_client: TestClient) -> None:
    response = people_client.post(
        "/api/sessions/does-not-exist/clusters/abc/person", json={"person_id": None}
    )
    assert response.status_code == 404


def test_people_are_admin_only_in_multi_user(users_client: TestClient) -> None:
    users_client.post("/api/auth/gate", json={"token": ""})
    users_client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    )
    csrf = {"X-CSRF-Token": users_client.cookies.get("smemo_csrf") or ""}
    users_client.post(
        "/api/users",
        json={"username": "anna", "password": USER_PASSWORD, "role": "user"},
        headers=csrf,
    )
    assert users_client.get("/api/people").status_code == 200

    users_client.post("/api/auth/logout")
    users_client.post("/api/auth/login", json={"username": "anna", "password": USER_PASSWORD})
    assert users_client.get("/api/people").status_code == 403
