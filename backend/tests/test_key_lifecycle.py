"""Envelope-Verschlüsselung: DEK je Objekt, User-KEK, Rotation und Audit."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import repository as repo
from app.config import Settings
from app.crypto.sealing import seal_text
from app.db_crypto import FieldCodec
from app.key_maintenance import KeyMaintenance
from app.main import create_app

ADMIN_PASSWORD = "AdminPasswort123"
USER_PASSWORD = "BenutzerPasswort123"


def _settings(tmp_path: Path) -> Settings:
    return Settings(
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


@pytest.fixture()
def env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        yield client, tmp_path


def _login(client: TestClient, username: str, password: str) -> dict:
    response = client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert response.status_code == 200, response.text
    return response.json()


def _csrf(client: TestClient) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies.get("smemo_csrf") or ""}


def _create_user(client: TestClient, username: str, role: str = "user") -> str:
    response = client.post(
        "/api/users",
        json={"username": username, "password": USER_PASSWORD, "role": role},
        headers=_csrf(client),
    )
    assert response.status_code == 201, response.text
    return str(response.json()["id"])


def _upload(client: TestClient, wav_bytes, title: str) -> str:
    response = client.post(
        "/api/sessions",
        files={"file": ("probe.wav", wav_bytes(2.0), "audio/wav")},
        data={"title": title},
        headers=_csrf(client),
    )
    assert response.status_code == 201, response.text
    return str(response.json()["session"]["id"])


def _raw_title(client: TestClient, session_id: str) -> dict:
    ctx = client.app.state.context
    row = ctx.db.query_one("SELECT title, user_id FROM sessions WHERE id = ?", (session_id,))
    return {"raw": json.loads(row["title"]), "owner": str(row["user_id"])}


def test_fields_use_per_value_dek_and_user_kek(env, wav_bytes) -> None:
    client, _tmp = env
    _login(client, "admin", ADMIN_PASSWORD)
    _create_user(client, "anna")
    client.post("/api/auth/logout")
    _login(client, "anna", USER_PASSWORD)
    first = _upload(client, wav_bytes, "Erste Aufnahme")
    second = _upload(client, wav_bytes, "Zweite Aufnahme")

    one = _raw_title(client, first)
    two = _raw_title(client, second)
    assert one["raw"]["v"] == 2 and one["raw"]["dek"]
    assert two["raw"]["dek"] != one["raw"]["dek"]  # DEK je Wert
    dek = json.loads(one["raw"]["dek"])
    ctx = client.app.state.context
    assert dek["ver"] == ctx.keys.current_kek_version(one["owner"]) == "u1"
    # Lesbar über das Repository (User-KEK wird mit dem Master-KEK entpackt)
    assert repo.get_session(ctx.db, first)["title"] == "Erste Aufnahme"


def test_master_rotation_only_rewraps_kek_wrappers(env, wav_bytes) -> None:
    client, _tmp = env
    _login(client, "admin", ADMIN_PASSWORD)
    _create_user(client, "anna")
    client.post("/api/auth/logout")
    _login(client, "anna", USER_PASSWORD)
    session_id = _upload(client, wav_bytes, "Vor der Rotation")

    ctx = client.app.state.context
    before = _raw_title(client, session_id)
    version_before = ctx.keyring.active_version
    row_before = ctx.db.query_one(
        "SELECT kek_wrapped, kek_version FROM keyring_versions WHERE owner_id = ?",
        (before["owner"],),
    )

    new_version = ctx.keys.rotate_master()

    after = _raw_title(client, session_id)
    row_after = ctx.db.query_one(
        "SELECT kek_wrapped, kek_version FROM keyring_versions WHERE owner_id = ?",
        (before["owner"],),
    )
    assert new_version != version_before
    # Nutzdaten und DEK bleiben unverändert – nur die KEK-Verpackung ist neu.
    assert after["raw"] == before["raw"]
    assert row_after["kek_version"] == row_before["kek_version"]
    assert json.loads(row_after["kek_wrapped"])["ver"] == new_version
    assert repo.get_session(ctx.db, session_id)["title"] == "Vor der Rotation"


def test_owner_rotation_rewraps_dek_without_touching_content(env, wav_bytes) -> None:
    client, tmp_path = env
    _login(client, "admin", ADMIN_PASSWORD)
    _create_user(client, "anna")
    client.post("/api/auth/logout")
    _login(client, "anna", USER_PASSWORD)
    session_id = _upload(client, wav_bytes, "Inhalt bleibt")

    ctx = client.app.state.context
    before = _raw_title(client, session_id)
    owner = before["owner"]

    ctx.keys.rotate_owner_kek(owner)
    maintenance = KeyMaintenance.build(tmp_path / "data")
    try:
        result = maintenance.rewrap_fields(owner_id=owner)
    finally:
        maintenance.close()
    assert result["rewrapped"] >= 1

    after = _raw_title(client, session_id)
    assert after["raw"]["c"] == before["raw"]["c"]  # Ciphertext unverändert
    assert json.loads(after["raw"]["dek"])["ver"] == "u2"
    assert repo.get_session(ctx.db, session_id)["title"] == "Inhalt bleibt"


def test_legacy_v1_field_remains_readable(env) -> None:
    client, _tmp = env
    ctx = client.app.state.context
    legacy = FieldCodec(ctx.keyring.db_key, key_id=ctx.keyring.key_id)
    value = legacy.seal("sessions", "title", "Alter Titel")
    assert ctx.db.codec.open("sessions", "title", value) == "Alter Titel"
    # Der neue Codec schreibt v2, liest aber weiter v1.
    assert seal_text(ctx.keyring.db_key, "x", aad="db:sessions:title")


def test_admin_cross_user_requires_reason_and_is_audited(env, wav_bytes) -> None:
    client, _tmp = env
    _login(client, "admin", ADMIN_PASSWORD)
    _create_user(client, "bob")
    client.post("/api/auth/logout")
    _login(client, "bob", USER_PASSWORD)
    session_id = _upload(client, wav_bytes, "Bobs Meeting")
    client.post("/api/auth/logout")
    _login(client, "admin", ADMIN_PASSWORD)

    denied = client.get(f"/api/sessions/{session_id}")
    assert denied.status_code == 400
    assert "X-Smemo-Reason" in denied.text

    allowed = client.get(
        f"/api/sessions/{session_id}",
        headers={"X-Smemo-Reason": "Support-Ticket 4711"},
    )
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["session"]["title"] == "Bobs Meeting"

    # UI-Fall (Audio/Download ohne Header): Begründung als Cookie.
    client.cookies.set("smemo_reason", "Audio-Wiedergabe")
    via_cookie = client.get(f"/api/sessions/{session_id}/audio")
    assert via_cookie.status_code == 200, via_cookie.text
    client.cookies.delete("smemo_reason")

    ctx = client.app.state.context
    entries = ctx.audit.entries(50)
    assert any(
        entry["action"] == "admin-read-dek"
        and entry["target_owner"]
        and entry["reason"] == "Support-Ticket 4711"
        for entry in entries
    )
    assert ctx.audit.verify()["ok"] is True

    # Manipulation eines Eintrags bricht Kette/HMAC -> Verify schlägt fehl.
    ctx.db.execute(
        "UPDATE key_access_log SET reason = 'manipuliert' WHERE id ="
        " (SELECT MIN(id) FROM key_access_log)"
    )
    assert ctx.audit.verify()["ok"] is False


def test_admin_key_access_endpoint_requires_reason(env) -> None:
    client, _tmp = env
    _login(client, "admin", ADMIN_PASSWORD)
    bob_id = _create_user(client, "bob")

    missing = client.post(f"/api/users/{bob_id}/key-access", headers=_csrf(client))
    assert missing.status_code == 400
    granted = client.post(
        f"/api/users/{bob_id}/key-access",
        headers={**_csrf(client), "X-Smemo-Reason": "Account-Recovery"},
    )
    assert granted.status_code == 200, granted.text
    assert granted.json()["owner"] == bob_id
    assert "kek_version" in granted.json()
    entries = client.app.state.context.audit.entries(20)
    assert entries[0]["action"] == "admin-key-access"
    assert entries[0]["reason"] == "Account-Recovery"


def test_file_envelope_rewrap_keeps_chunks(env) -> None:
    client, tmp_path = env
    ctx = client.app.state.context
    target = tmp_path / "data" / "work" / "system" / "track.wav"
    payload = b"RIFF" + bytes(range(256)) * 400
    ctx.storage.write_bytes(target, payload)
    vault = ctx.storage.vault
    assert vault is not None
    stored = ctx.db.query_one(
        "SELECT owner_id, dek_wrapped FROM file_keys WHERE object_path = ?",
        (vault.relative(target),),
    )
    assert stored and stored["owner_id"] == "system"
    assert stored["dek_wrapped"]
    raw_before = target.read_bytes()
    chunks_before = raw_before.split(b"\n", 1)[1]
    header_before = json.loads(raw_before.split(b"\n", 1)[0].removeprefix(b"SMEMOENC2"))
    assert header_before["v"] == 2 and header_before["dek"]

    assert ctx.storage.read_bytes(target) == payload

    ctx.keys.rotate_owner_kek("system")
    assert vault.rewrap(target) is True
    raw_after = target.read_bytes()
    chunks_after = raw_after.split(b"\n", 1)[1]
    header_after = json.loads(raw_after.split(b"\n", 1)[0].removeprefix(b"SMEMOENC2"))
    assert chunks_after == chunks_before  # keine Neuverschlüsselung der Nutzdaten
    assert json.loads(header_after["dek"])["ver"] == "u2"
    assert ctx.storage.read_bytes(target) == payload
