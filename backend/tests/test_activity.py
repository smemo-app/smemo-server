"""Aktivitätsprotokoll und Admin-Kontoreset (Ersatz für Recovery-Codes)."""

from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import repository as repo
from app.auth import ACTIVITY_WINDOW_DAYS
from app.config import Settings
from app.i18n import TRANSLATIONS
from app.main import create_app
from app.utils import utcnow

ADMIN_PASSWORD = "AdminPasswort123"
USER_PASSWORD = "BenutzerPasswort123"
NEW_PASSWORD = "Zuruecksetzen12345"
REASON = "Identitaet telefonisch geprueft"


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
def act_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    app = create_app(_settings(tmp_path))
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


def _create_user(client: TestClient, username: str, password: str) -> dict:
    response = client.post(
        "/api/users",
        json={"username": username, "password": password, "role": "user"},
        headers=_csrf(client),
    )
    assert response.status_code == 201, response.text
    return response.json()


def _user_id(client: TestClient, username: str) -> str:
    users = client.get("/api/users").json()["users"]
    return next(item["id"] for item in users if item["username"] == username)


def _upload(client: TestClient, wav_bytes, title: str) -> dict:
    response = client.post(
        "/api/sessions",
        files={"file": ("aufnahme.wav", wav_bytes(3.0), "audio/wav")},
        data={"title": title, "language": "de"},
        headers=_csrf(client),
    )
    assert response.status_code == 201, response.text
    return response.json()


# --- Repository -------------------------------------------------------------
def test_record_activity_is_sealed(act_client: TestClient) -> None:
    _login(act_client, "admin", ADMIN_PASSWORD)
    db = act_client.app.state.context.db
    admin_id = _user_id(act_client, "admin")
    repo.record_activity(
        db,
        user_id=admin_id,
        kind="rename",
        entity_kind="session",
        entity_id="abc",
        details={"before": "Alt", "after": "Neu"},
    )
    raw = db.query_one("SELECT details FROM user_activity ORDER BY id DESC LIMIT 1")
    assert raw is not None
    assert str(raw["details"]).startswith("{")
    assert "Alt" not in str(raw["details"])

    cutoff = (utcnow() - timedelta(days=ACTIVITY_WINDOW_DAYS)).isoformat(timespec="seconds")
    rows = repo.list_user_activity(db, admin_id, cutoff, 30)
    assert rows and rows[0]["details"] == {"before": "Alt", "after": "Neu"}

    removed = repo.purge_user_activity(
        db, (utcnow() + timedelta(days=1)).isoformat(timespec="seconds")
    )
    assert removed >= 1


# --- Endpunkt: Zusammenführen, Sortierung, Fenster --------------------------
def test_activity_endpoint_merges_and_sorts(act_client: TestClient, wav_bytes) -> None:
    _login(act_client, "admin", ADMIN_PASSWORD)
    _create_user(act_client, "dora", USER_PASSWORD)
    dora_id = _user_id(act_client, "dora")
    act_client.post("/api/auth/logout")

    _login(act_client, "dora", USER_PASSWORD)
    created = _upload(act_client, wav_bytes, "Erste Aufnahme")
    session_id = created["session"]["id"]
    renamed = act_client.patch(
        f"/api/sessions/{session_id}",
        json={"title": "Umbenannt"},
        headers=_csrf(act_client),
    )
    assert renamed.status_code == 200, renamed.text
    act_client.post("/api/auth/logout")

    _login(act_client, "admin", ADMIN_PASSWORD)
    response = act_client.get(
        f"/api/users/{dora_id}/activity?limit=30",
        headers={"X-Smemo-Reason": REASON},
    )
    assert response.status_code == 200, response.text
    data = response.json()
    entries = data["activity"]
    kinds = {entry["kind"] for entry in entries}
    assert {"upload", "rename", "login"} <= kinds
    sources = {entry["source"] for entry in entries}
    assert {"activity", "login"} <= sources
    # Chronologisch aufsteigend.
    assert [entry["at"] for entry in entries] == sorted(entry["at"] for entry in entries)
    rename = next(entry for entry in entries if entry["kind"] == "rename")
    assert rename["before"] == "Erste Aufnahme"
    assert rename["after"] == "Umbenannt"
    assert rename["source"] == "activity"

    # Limit greift.
    limited = act_client.get(
        f"/api/users/{dora_id}/activity?limit=1",
        headers={"X-Smemo-Reason": REASON},
    ).json()["activity"]
    assert len(limited) == 1


def test_activity_endpoint_applies_90_day_cutoff(act_client: TestClient) -> None:
    _login(act_client, "admin", ADMIN_PASSWORD)
    admin_id = _user_id(act_client, "admin")
    db = act_client.app.state.context.db
    repo.record_activity(db, user_id=admin_id, kind="upload", details={"title": "alt"})
    old_at = (utcnow() - timedelta(days=ACTIVITY_WINDOW_DAYS + 5)).isoformat(timespec="seconds")
    db.execute(
        "UPDATE user_activity SET created_at = ? WHERE kind = 'upload'", (old_at,)
    )
    entries = act_client.get(
        f"/api/users/{admin_id}/activity?limit=30",
        headers={"X-Smemo-Reason": REASON},
    ).json()["activity"]
    assert all(entry["kind"] != "upload" for entry in entries)


# --- Zugriffsschutz ---------------------------------------------------------
def test_activity_requires_admin(act_client: TestClient) -> None:
    _login(act_client, "admin", ADMIN_PASSWORD)
    _create_user(act_client, "eve", USER_PASSWORD)
    admin_id = _user_id(act_client, "admin")
    act_client.post("/api/auth/logout")
    _login(act_client, "eve", USER_PASSWORD)
    forbidden = act_client.get(
        f"/api/users/{admin_id}/activity",
        headers={"X-Smemo-Reason": REASON},
    )
    assert forbidden.status_code == 403


def test_activity_requires_reason_and_is_audited(act_client: TestClient) -> None:
    _login(act_client, "admin", ADMIN_PASSWORD)
    _create_user(act_client, "dora", USER_PASSWORD)
    dora_id = _user_id(act_client, "dora")
    without = act_client.get(f"/api/users/{dora_id}/activity")
    assert without.status_code == 400

    ok = act_client.get(
        f"/api/users/{dora_id}/activity",
        headers={"X-Smemo-Reason": REASON},
    )
    assert ok.status_code == 200, ok.text

    entries = act_client.get("/api/system/audit").json()["entries"]
    reads = [entry for entry in entries if entry.get("action") == "activity.read"]
    assert reads
    assert reads[0]["target_owner"] == dora_id
    assert act_client.get("/api/system/audit/verify").json()["ok"] is True


# --- Kontoreset -------------------------------------------------------------
def test_reset_account_clears_keys_totp_and_sessions(
    act_client: TestClient, wav_bytes
) -> None:
    _login(act_client, "admin", ADMIN_PASSWORD)
    _create_user(act_client, "dora", USER_PASSWORD)
    dora_id = _user_id(act_client, "dora")
    act_client.post("/api/auth/logout")
    _login(act_client, "dora", USER_PASSWORD)

    db = act_client.app.state.context.db
    repo.create_webauthn_credential(
        db,
        user_id=dora_id,
        credential_id="cred-1",
        public_key="pk",
        aaguid="",
        label="Test-Key",
        usage="second_factor",
    )
    repo.update_user(
        db, dora_id, totp_secret="secret", totp_enabled=1, totp_confirmed_at="2026-01-01"
    )

    # Nicht abmelden: Doras Sitzung soll beim Reset widerrufen werden.
    _login(act_client, "admin", ADMIN_PASSWORD)
    response = act_client.post(
        f"/api/users/{dora_id}/reset",
        headers={**_csrf(act_client), "X-Smemo-Reason": REASON},
        json={
            "new_password": NEW_PASSWORD,
            "reason": REASON,
            "answers": [{"id": "q1", "question": "Letzte Aufnahme?", "answer": "Test"}],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["ok"] is True
    assert body["webauthn_removed"] == 1
    assert body["sessions_revoked"] >= 1

    user = repo.get_user(db, dora_id)
    assert str(user["auth_mode"]) == "password"
    assert bool(user["totp_enabled"]) is False
    assert bool(user["must_change_password"]) is True
    assert repo.count_webauthn_credentials(db, dora_id) == 0
    assert repo.count_user_sessions(db, dora_id) == 0

    # Neue Zugangsdaten greifen, das alte Passwort ist ungültig.
    act_client.post("/api/auth/logout")
    old = act_client.post(
        "/api/auth/login", json={"username": "dora", "password": USER_PASSWORD}
    )
    assert old.status_code == 401
    fresh = _login(act_client, "dora", NEW_PASSWORD)
    assert fresh["user"]["must_change_password"] is True

    # Aktivität + manipulationssicheres Audit (mit Fragen/Antworten).
    activity = repo.list_user_activity(
        db,
        dora_id,
        (utcnow() - timedelta(days=ACTIVITY_WINDOW_DAYS)).isoformat(timespec="seconds"),
        30,
    )
    reset_rows = [row for row in activity if row["kind"] == "account_full_reset"]
    assert reset_rows
    # Vorher/Nachher-Zustand wird in der Historie angezeigt.
    assert reset_rows[0]["details"].get("before") == "users.state_2fa_on"
    assert reset_rows[0]["details"].get("after") == "users.state_account_reset"

    act_client.post("/api/auth/logout")
    _login(act_client, "admin", ADMIN_PASSWORD)
    entries = act_client.get("/api/system/audit").json()["entries"]
    resets = [entry for entry in entries if entry.get("action") == "account.full_reset"]
    assert resets
    details = json.loads(resets[0]["details"])
    assert details["questions"] == ["Letzte Aufnahme?"]
    assert details["answers"] == ["Test"]
    assert details["activity_window"] == {"limit": 30, "days": ACTIVITY_WINDOW_DAYS}
    assert act_client.get("/api/system/audit/verify").json()["ok"] is True


def test_reset_requires_reason(act_client: TestClient) -> None:
    _login(act_client, "admin", ADMIN_PASSWORD)
    _create_user(act_client, "dora", USER_PASSWORD)
    dora_id = _user_id(act_client, "dora")
    response = act_client.post(
        f"/api/users/{dora_id}/reset",
        json={"new_password": NEW_PASSWORD, "reason": "", "answers": []},
        headers=_csrf(act_client),
    )
    assert response.status_code == 400


def test_admin_reset_activity_shows_before_and_after(act_client: TestClient) -> None:
    """Passwort-/2FA-Reset durch Admin zeigen alten und neuen Wert in der Historie."""
    _login(act_client, "admin", ADMIN_PASSWORD)
    _create_user(act_client, "dora", USER_PASSWORD)
    dora_id = _user_id(act_client, "dora")

    # Passwort durch Admin setzen.
    patched = act_client.patch(
        f"/api/users/{dora_id}",
        json={"password": NEW_PASSWORD},
        headers=_csrf(act_client),
    )
    assert patched.status_code == 200, patched.text

    # 2FA aktivieren und durch Admin wieder entfernen.
    db = act_client.app.state.context.db
    repo.update_user(
        db, dora_id, totp_secret="secret", totp_enabled=1, totp_confirmed_at="2026-01-01"
    )
    removed = act_client.delete(
        f"/api/users/{dora_id}/totp",
        headers={**_csrf(act_client), "X-Smemo-Reason": REASON},
    )
    assert removed.status_code == 200, removed.text

    entries = act_client.get(
        f"/api/users/{dora_id}/activity?limit=30",
        headers={"X-Smemo-Reason": REASON},
    ).json()["activity"]
    password_entry = next(e for e in entries if e["kind"] == "password_set_admin")
    assert password_entry["before"] == "users.state_password_old"
    assert password_entry["after"] == "users.state_password_new"
    totp_entry = next(e for e in entries if e["kind"] == "totp_reset_admin")
    assert totp_entry["before"] == "users.state_2fa_on"
    assert totp_entry["after"] == "users.state_2fa_off"


# --- i18n -------------------------------------------------------------------
def test_i18n_activity_keys_complete_and_no_recovery() -> None:
    de = TRANSLATIONS["de"]
    en = TRANSLATIONS["en"]
    assert set(de) == set(en)
    assert "users.activity_title" in de
    assert "users.activity_kind_account_full_reset" in de
    assert not any("recovery" in key for key in de)
    assert not any("recovery" in value.lower() for value in de.values())


def test_account_page_has_user_menu_and_reset_modal(act_client: TestClient) -> None:
    """GUI: Menü am Benutzernamen sowie anpassbare Prüf-Fragen im Reset-Modal."""

    _login(act_client, "admin", ADMIN_PASSWORD)
    page = act_client.get("/users")
    assert page.status_code == 200
    text = page.text
    # Menü am Benutzernamen: eigenes Konto/Einstellungen + Abmelden.
    assert 'id="user-menu"' in text
    assert 'id="user-menu-toggle"' in text
    assert 'id="user-menu-list"' in text
    assert 'id="user-menu-account"' in text
    assert 'id="logout-button"' in text
    # Reset-Modal: Prüf-Fragen (als Vorschläge) und scrollbare Logs.
    assert 'id="activity-questions"' in text
    assert 'id="activity-list"' in text
    assert "table-scroll" in text
