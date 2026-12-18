"""Chat-Skills: eigene + globale Skills, Kombination (Plan: Skills-Seite)."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.chat_skills import ChatSkill, render_skill_instructions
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
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture()
def skills_client(tmp_path: Path):
    with TestClient(create_app(_settings(tmp_path))) as client:
        yield client


@pytest.fixture()
def users_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    with TestClient(create_app(_settings(tmp_path, multi_user=True))) as client:
        yield client


def test_skill_references_are_expanded() -> None:
    base = ChatSkill(key="base", title="Base", description="", instruction="Sei knapp.")
    combo = ChatSkill(
        key="combo", title="Combo", description="", instruction="Start {{skill:base}} Ende"
    )
    block = render_skill_instructions([combo], {"base": base, "combo": combo})
    assert "Sei knapp." in block and "{{skill:base}}" not in block
    # Zyklus bricht ab (kein Endlos-Loop).
    cyclic = ChatSkill(key="c", title="C", description="", instruction="{{skill:c}} x")
    assert "x" in render_skill_instructions([cyclic], {"c": cyclic})


def test_skill_crud(skills_client: TestClient) -> None:
    created = skills_client.post(
        "/api/chat/skills",
        json={
            "key": "buzz",
            "title": "Buzzwords",
            "description": "Vermeide Buzzwords",
            "instruction": "Keine Buzzwords.",
        },
    )
    assert created.status_code == 201, created.text
    listing = skills_client.get("/api/chat/skills").json()["skills"]
    custom = [s for s in listing if s["key"] == "buzz"]
    assert custom and custom[0]["source"] == "custom" and custom[0]["editable"] is True
    assert custom[0]["instruction"] == "Keine Buzzwords."

    assert skills_client.delete("/api/chat/skills/buzz").status_code == 204
    remaining = {s["key"] for s in skills_client.get("/api/chat/skills").json()["skills"]}
    assert "buzz" not in remaining


def test_builtin_key_is_reserved(skills_client: TestClient) -> None:
    response = skills_client.post(
        "/api/chat/skills",
        json={"key": "concise", "title": "X", "instruction": "egal"},
    )
    assert response.status_code == 400


def test_skill_update(skills_client: TestClient) -> None:
    skills_client.post(
        "/api/chat/skills",
        json={"key": "buzz", "title": "Buzzwords", "instruction": "Keine Buzzwords."},
    )
    patched = skills_client.patch(
        "/api/chat/skills/buzz",
        json={"title": "Neu", "description": "Anders", "instruction": "Bitte ganz anders."},
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["skill"]["title"] == "Neu"

    listing = skills_client.get("/api/chat/skills").json()["skills"]
    custom = [s for s in listing if s["key"] == "buzz"][0]
    assert custom["title"] == "Neu"
    assert custom["instruction"] == "Bitte ganz anders."

    # Unbekannte und eingebaute Skills lassen sich nicht ändern.
    assert skills_client.patch(
        "/api/chat/skills/gibtsnicht",
        json={"title": "X", "instruction": "egal egal"},
    ).status_code == 400
    assert skills_client.patch(
        "/api/chat/skills/concise",
        json={"title": "X", "instruction": "egal egal"},
    ).status_code == 400


def test_global_skill_requires_admin_and_is_visible(users_client: TestClient) -> None:
    users_client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    )
    csrf = {"X-CSRF-Token": users_client.cookies.get("smemo_csrf") or ""}
    users_client.post(
        "/api/users",
        json={"username": "anna", "password": USER_PASSWORD, "role": "user"},
        headers=csrf,
    )
    # Admin legt globalen Skill an.
    created = users_client.post(
        "/api/chat/skills",
        json={"key": "globby", "title": "Global", "instruction": "Für alle.", "is_global": True},
        headers=csrf,
    )
    assert created.status_code == 201, created.text

    # Nicht-Admin darf keinen globalen Skill anlegen.
    users_client.post("/api/auth/logout")
    users_client.post("/api/auth/login", json={"username": "anna", "password": USER_PASSWORD})
    anna_csrf = {"X-CSRF-Token": users_client.cookies.get("smemo_csrf") or ""}
    denied = users_client.post(
        "/api/chat/skills",
        json={"key": "nog", "title": "N", "instruction": "kein global", "is_global": True},
        headers=anna_csrf,
    )
    assert denied.status_code == 403
    # Annas Liste enthält den globalen Skill.
    keys = {s["key"] for s in users_client.get("/api/chat/skills").json()["skills"]}
    assert "globby" in keys


def test_patch_foreign_skill_forbidden(users_client: TestClient) -> None:
    users_client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    )
    csrf = {"X-CSRF-Token": users_client.cookies.get("smemo_csrf") or ""}
    users_client.post(
        "/api/users",
        json={"username": "anna", "password": USER_PASSWORD, "role": "user"},
        headers=csrf,
    )
    # Admin legt einen persönlichen Skill an (nicht global).
    created = users_client.post(
        "/api/chat/skills",
        json={"key": "adminskill", "title": "Admin", "instruction": "Nur für Admin."},
        headers=csrf,
    )
    assert created.status_code == 201, created.text

    users_client.post("/api/auth/logout")
    users_client.post("/api/auth/login", json={"username": "anna", "password": USER_PASSWORD})
    anna_csrf = {"X-CSRF-Token": users_client.cookies.get("smemo_csrf") or ""}
    # Anna sieht den fremden Skill nicht und darf ihn nicht ändern.
    keys = {s["key"] for s in users_client.get("/api/chat/skills").json()["skills"]}
    assert "adminskill" not in keys
    denied = users_client.patch(
        "/api/chat/skills/adminskill",
        json={"title": "Geklaut", "instruction": "Böse Änderung."},
        headers=anna_csrf,
    )
    assert denied.status_code == 403
