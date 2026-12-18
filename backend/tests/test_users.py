"""Benutzerverwaltung, Rollen, Datenisolation und Krypto-Kern (Mehrbenutzer)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.auth import hash_password, token_digest, verify_password
from app.config import Settings
from app.crypto import CryptoError, Keyring
from app.crypto.sealing import open_text, seal_text
from app.main import create_app

ADMIN_PASSWORD = "AdminPasswort123"
USER_PASSWORD = "BenutzerPasswort123"
NEW_PASSWORD = "NeuesPasswort12345"


def _settings(
    tmp_path: Path, *, multi_user: bool = True, allow_default_admin: bool = False
) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        models_dir=tmp_path / "models",
        stt_engine="mock",
        diarization_engine="mock",
        llm_backend="mock",
        multi_user=multi_user,
        allow_default_admin=allow_default_admin,
        max_upload_mb=8,
        max_chunk_mb=4,
    )


@pytest.fixture()
def users_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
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


def _create_user(client: TestClient, username: str, password: str, role: str = "user") -> dict:
    response = client.post(
        "/api/users",
        json={"username": username, "password": password, "role": role},
        headers=_csrf(client),
    )
    assert response.status_code == 201, response.text
    return response.json()


def _upload(client: TestClient, wav_bytes, title: str) -> dict:
    response = client.post(
        "/api/sessions",
        files={"file": ("aufnahme.wav", wav_bytes(3.0), "audio/wav")},
        data={"title": title, "language": "de"},
        headers=_csrf(client),
    )
    assert response.status_code == 201, response.text
    return response.json()


# --- Anmeldung & Zugriff ----------------------------------------------------
def test_admin_bootstrap_does_not_log_initial_password(tmp_path, monkeypatch, caplog):
    secret = "InitialPasswordMustStayPrivate123"
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", secret)
    with TestClient(create_app(_settings(tmp_path))) as client:
        assert _login(client, "admin", secret)["user"]["role"] == "admin"
    assert "angelegt" in caplog.text
    assert secret not in caplog.text


def test_admin_bootstrap_and_login(users_client: TestClient) -> None:
    assert users_client.get("/api/auth/me").json() == {
        "multi_user": True,
        "authenticated": False,
        "user": None,
    }
    wrong = users_client.post(
        "/api/auth/login", json={"username": "admin", "password": "falsch123"}
    )
    assert wrong.status_code == 401

    payload = _login(users_client, "admin", ADMIN_PASSWORD)
    assert payload["user"]["role"] == "admin"
    assert payload["csrf_token"]
    me = users_client.get("/api/auth/me").json()
    assert me["authenticated"] is True
    assert me["user"]["username"] == "admin"
    assert users_client.get("/api/sessions").status_code == 200


def test_bootstrap_generates_random_password_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ohne Vorgabe: zufälliges Startpasswort in Datei (0600), kein admin/admin."""

    monkeypatch.delenv("SMEMO_ADMIN_INITIAL_PASSWORD", raising=False)
    monkeypatch.delenv("SMEMO_ALLOW_DEFAULT_ADMIN", raising=False)
    settings = _settings(tmp_path)
    app = create_app(settings)
    password_file = settings.initial_admin_password_file
    assert password_file.is_file()
    secret = password_file.read_text(encoding="utf-8").strip()
    assert len(secret) >= 16
    if os.name != "nt":
        assert password_file.stat().st_mode & 0o777 == 0o600

    with TestClient(app) as client:
        weak = client.post(
            "/api/auth/login", json={"username": "admin", "password": "admin"}
        )
        assert weak.status_code == 401
        payload = _login(client, "admin", secret)
        assert payload["user"]["role"] == "admin"
        assert payload["user"]["must_change_password"] is True
        changed = client.post(
            "/api/auth/password",
            json={"current_password": secret, "new_password": NEW_PASSWORD},
            headers=_csrf(client),
        )
        assert changed.status_code == 200, changed.text
    # Nach dem ersten Wechsel liegt kein Startpasswort mehr auf der Platte.
    assert not password_file.exists()


def test_default_admin_admin_requires_explicit_flag(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``SMEMO_ALLOW_DEFAULT_ADMIN=true`` erlaubt bewusst den Standard-Login."""

    monkeypatch.delenv("SMEMO_ADMIN_INITIAL_PASSWORD", raising=False)
    monkeypatch.setenv("SMEMO_ALLOW_DEFAULT_ADMIN", "true")
    settings = _settings(tmp_path, allow_default_admin=True)
    with TestClient(create_app(settings)) as client:
        payload = _login(client, "admin", "admin")
        assert payload["user"]["role"] == "admin"
        assert payload["user"]["must_change_password"] is False
    assert not settings.initial_admin_password_file.exists()


def test_weak_password_is_rejected_for_new_users(users_client: TestClient) -> None:
    """Die Passwort-Richtlinie (min. 10 Zeichen) gilt weiter für normale Konten."""

    _login(users_client, "admin", ADMIN_PASSWORD)
    response = users_client.post(
        "/api/users",
        json={"username": "weak", "password": "kurz1234", "role": "user"},
        headers=_csrf(users_client),
    )
    assert response.status_code == 400, response.text


def test_settings_page_and_system_info_are_admin_only(users_client: TestClient) -> None:
    """Einstellungen/Systemstatus: nur Admins (Mehrbenutzer-Betrieb)."""

    # Nicht angemeldet -> Weiterleitung auf den Login.
    anonymous = users_client.get("/settings", follow_redirects=False)
    assert anonymous.status_code == 303
    assert "/login" in anonymous.headers["location"]

    _login(users_client, "admin", ADMIN_PASSWORD)
    _create_user(users_client, "eve", USER_PASSWORD)
    users_client.post("/api/auth/logout")

    _login(users_client, "eve", USER_PASSWORD)
    assert users_client.get("/settings", follow_redirects=False).status_code == 303
    assert users_client.get("/api/system/info").status_code == 403
    users_client.post("/api/auth/logout")

    _login(users_client, "admin", ADMIN_PASSWORD)
    page = users_client.get("/settings", follow_redirects=False)
    assert page.status_code == 200
    # Navigationslinks sind standardmäßig versteckt und werden per JS für Admins gezeigt.
    assert 'id="settings-link"' in page.text
    assert 'class="nav-link hidden" id="settings-link"' in page.text
    from app import repository as repo

    repo.add_profile(users_client.app.state.context.db, name="Gast", embedding_path="", user_id="other")
    info = users_client.get("/api/system/info")
    assert info.status_code == 200
    assert info.json()["profile_count"] == 1
    assert users_client.get("/api/profiles").json()["profiles"] == []


def test_api_requires_login(users_client: TestClient) -> None:
    users_client.cookies.clear()
    assert users_client.get("/api/sessions").status_code == 401
    assert users_client.get("/api/system/info").status_code == 401
    assert users_client.get("/api/health").status_code == 200


def test_csrf_required_for_cookie_writes(users_client: TestClient, wav_bytes) -> None:
    _login(users_client, "admin", ADMIN_PASSWORD)
    without = users_client.post(
        "/api/sessions",
        files={"file": ("x.wav", wav_bytes(2.0), "audio/wav")},
        data={"title": "ohne csrf"},
    )
    assert without.status_code == 403
    created = _upload(users_client, wav_bytes, "mit csrf")
    assert created["session"]["id"]


def test_token_is_stored_hashed(users_client: TestClient) -> None:
    _login(users_client, "admin", ADMIN_PASSWORD)
    token = users_client.cookies.get("smemo_sid")
    assert token
    db = users_client.app.state.context.db
    row = db.query_one("SELECT token_hash FROM auth_sessions")
    assert row is not None
    assert row["token_hash"] == token_digest(token)
    assert row["token_hash"] != token


# --- Rollen & Isolation -----------------------------------------------------
def test_user_only_sees_own_sessions(users_client: TestClient, wav_bytes) -> None:
    _login(users_client, "admin", ADMIN_PASSWORD)
    _create_user(users_client, "anna", USER_PASSWORD)
    _create_user(users_client, "bob", USER_PASSWORD)

    users_client.post("/api/auth/logout")
    _login(users_client, "anna", USER_PASSWORD)
    created = _upload(users_client, wav_bytes, "Annas Aufnahme")
    session_id = created["session"]["id"]
    own = users_client.get("/api/sessions").json()["sessions"]
    assert [item["id"] for item in own] == [session_id]

    users_client.post("/api/auth/logout")
    _login(users_client, "bob", USER_PASSWORD)
    assert users_client.get("/api/sessions").json()["sessions"] == []
    assert users_client.get(f"/api/sessions/{session_id}").status_code == 404
    assert users_client.get(f"/api/sessions/{session_id}/audio").status_code == 404
    assert (
        users_client.delete(f"/api/sessions/{session_id}", headers=_csrf(users_client)).status_code
        == 404
    )

    users_client.post("/api/auth/logout")
    _login(users_client, "admin", ADMIN_PASSWORD)
    # Auch Admins sehen ausschließlich eigene Aufnahmen – fremde tauchen nicht auf.
    ids = [item["id"] for item in users_client.get("/api/sessions").json()["sessions"]]
    assert session_id not in ids
    assert ids == []


def test_session_tags_work_in_multi_user(users_client: TestClient, wav_bytes) -> None:
    """Regression: Tags (owner_id-Spalte) müssen mit dem User-KEK (de)versiegelt werden."""
    _login(users_client, "admin", ADMIN_PASSWORD)
    created = _upload(users_client, wav_bytes, "Mit Tags")
    session_id = created["session"]["id"]
    response = users_client.put(
        f"/api/sessions/{session_id}/tags",
        json={"tags": [{"label": "Wichtig", "color": "#ff0000"}]},
        headers=_csrf(users_client),
    )
    assert response.status_code == 200, response.text
    # Liste und Detail müssen die Tags lesbar liefern (kein 500).
    listing = users_client.get("/api/sessions").json()["sessions"]
    assert listing[0]["tags"][0]["label"] == "Wichtig"
    detail = users_client.get(f"/api/sessions/{session_id}").json()
    assert detail["tags"][0]["label"] == "Wichtig"


def test_admin_cannot_read_other_users_chats(users_client: TestClient) -> None:
    _login(users_client, "admin", ADMIN_PASSWORD)
    _create_user(users_client, "anna", USER_PASSWORD)

    users_client.post("/api/auth/logout")
    _login(users_client, "anna", USER_PASSWORD)
    chat_id = users_client.post(
        "/api/chats", json={"title": "Annas Chat"}, headers=_csrf(users_client)
    ).json()["chat"]["id"]
    sent = users_client.post(
        f"/api/chats/{chat_id}/messages",
        json={"content": "Hallo"},
        headers=_csrf(users_client),
    )
    assert sent.status_code == 200, sent.text

    # Auch der Admin sieht fremde Chats nicht (weder Liste noch Detail).
    users_client.post("/api/auth/logout")
    _login(users_client, "admin", ADMIN_PASSWORD)
    assert users_client.get(f"/api/chats/{chat_id}").status_code == 404
    assert users_client.get("/api/chats").json()["chats"] == []


def test_user_cannot_manage_accounts(users_client: TestClient) -> None:
    _login(users_client, "admin", ADMIN_PASSWORD)
    _create_user(users_client, "carla", USER_PASSWORD)
    users_client.post("/api/auth/logout")
    _login(users_client, "carla", USER_PASSWORD)
    assert users_client.get("/api/users").status_code == 403
    forbidden = users_client.post(
        "/api/users",
        json={"username": "hacker", "password": USER_PASSWORD, "role": "admin"},
        headers=_csrf(users_client),
    )
    assert forbidden.status_code == 403


def test_last_admin_is_protected(users_client: TestClient) -> None:
    _login(users_client, "admin", ADMIN_PASSWORD)
    users = users_client.get("/api/users").json()["users"]
    admin_id = next(item["id"] for item in users if item["username"] == "admin")
    demote = users_client.patch(
        f"/api/users/{admin_id}", json={"role": "user"}, headers=_csrf(users_client)
    )
    assert demote.status_code == 400
    delete_self = users_client.delete(f"/api/users/{admin_id}", headers=_csrf(users_client))
    assert delete_self.status_code == 400


def test_password_change_flow(users_client: TestClient) -> None:
    _login(users_client, "admin", ADMIN_PASSWORD)
    _create_user(users_client, "dora", USER_PASSWORD)
    users_client.post("/api/auth/logout")
    _login(users_client, "dora", USER_PASSWORD)

    wrong = users_client.post(
        "/api/auth/password",
        json={"current_password": "falsch", "new_password": NEW_PASSWORD},
        headers=_csrf(users_client),
    )
    assert wrong.status_code == 400
    changed = users_client.post(
        "/api/auth/password",
        json={"current_password": USER_PASSWORD, "new_password": NEW_PASSWORD},
        headers=_csrf(users_client),
    )
    assert changed.status_code == 200, changed.text

    users_client.post("/api/auth/logout")
    old = users_client.post(
        "/api/auth/login", json={"username": "dora", "password": USER_PASSWORD}
    )
    assert old.status_code == 401
    _login(users_client, "dora", NEW_PASSWORD)


# --- Passwort-Hashing & Krypto ---------------------------------------------
def test_passwords_are_argon2id_hashes() -> None:
    hashed = hash_password("Geheim12345")
    assert hashed.startswith("$argon2id$")
    assert "Geheim12345" not in hashed
    assert verify_password(hashed, "Geheim12345")
    assert not verify_password(hashed, "falsch")


def test_keyring_wraps_user_keys(tmp_path: Path) -> None:
    keyring = Keyring(tmp_path / "keys" / "master.key")
    dek = keyring.new_dek()
    assert len(dek) == 32
    wrapped = keyring.wrap_dek(dek, aad="user:abc:dek")
    assert keyring.path.is_file()
    assert "user:abc" not in wrapped
    assert keyring.unwrap_dek(wrapped, aad="user:abc:dek") == dek
    with pytest.raises(CryptoError):
        keyring.unwrap_dek(wrapped, aad="user:xyz:dek")


def test_field_sealing_binds_context(tmp_path: Path) -> None:
    keyring = Keyring(tmp_path / "keys" / "master.key")
    dek = keyring.new_dek()
    sealed = seal_text(dek, "Geheim: äöü", aad="segments:1:text")
    assert sealed.startswith("{")
    assert "Geheim" not in sealed
    assert open_text(dek, sealed, aad="segments:1:text") == "Geheim: äöü"
    with pytest.raises(CryptoError):
        open_text(dek, sealed, aad="segments:2:text")
    # Altbestand im Klartext bleibt lesbar (Migration ohne Bruch).
    assert open_text(dek, "alter Klartext", aad="egal") == "alter Klartext"


def test_master_key_survives_restart(tmp_path: Path) -> None:
    path = tmp_path / "keys" / "master.key"
    first = Keyring(path)
    dek = first.new_dek()
    wrapped = first.wrap_dek(dek, aad="user:1:dek")
    second = Keyring(path)
    assert second.unwrap_dek(wrapped, aad="user:1:dek") == dek


def test_login_and_account_pages(users_client: TestClient) -> None:
    login_page = users_client.get("/login")
    assert login_page.status_code == 200
    assert 'id="username-input"' in login_page.text

    # Ohne Anmeldung wird die Konto-Seite auf den Login umgeleitet.
    anonymous = users_client.get("/users", follow_redirects=False)
    assert anonymous.status_code == 303
    assert "/login" in anonymous.headers["location"]

    _login(users_client, "admin", ADMIN_PASSWORD)
    account = users_client.get("/users")
    assert account.status_code == 200
    assert 'id="password-form"' in account.text
    assert 'id="user-form"' in account.text


def test_recording_pauses_are_sealed_and_private(users_client):
    client = users_client
    _login(client, "admin", ADMIN_PASSWORD)
    _create_user(client, "bob", USER_PASSWORD)
    pauses = [{
        "started_at": "2026-12-18T16:00:01Z", "ended_at": "2026-12-18T16:00:02Z",
        "audio_position_ms": 500, "duration_ms": 1000,
    }]
    created = client.post(
        "/api/uploads", headers=_csrf(client),
        json={"filename": "r.wav", "recording_pauses": pauses},
    ).json()
    sid = created["session_id"]
    raw = client.app.state.context.db.query_one(
        "SELECT recording_pauses FROM sessions WHERE id = ?", (sid,)
    )["recording_pauses"]
    assert raw.startswith("{") and pauses[0]["started_at"] not in raw
    assert client.get(f"/api/sessions/{sid}").json()["recording_pauses"] == pauses

    client.post("/api/auth/logout")
    _login(client, "bob", USER_PASSWORD)
    assert client.get(f"/api/sessions/{sid}").status_code == 404
    assert client.get("/api/uploads/" + created["upload_id"]).status_code == 404


def test_speaker_profile_must_belong_to_session_owner(users_client, wav_bytes, wait_for):
    from app import repository as repo

    client = users_client
    db = client.app.state.context.db
    admin = _login(client, "admin", ADMIN_PASSWORD)["user"]
    _create_user(client, "bob", USER_PASSWORD)
    client.post("/api/auth/logout")
    bob = _login(client, "bob", USER_PASSWORD)["user"]
    sid = _upload(client, wav_bytes, "Zuordnung")["session"]["id"]
    cluster = wait_for(client, sid)["clusters"][0]
    path = f"/api/sessions/{sid}/speakers/{cluster['id']}"
    for owner in (None, admin["id"], bob["id"]):
        profile = repo.add_profile(db, name="Max", embedding_path="", user_id=owner)
        result = client.patch(
            path, headers=_csrf(client),
            json={"label": "Max", "role": "Gast", "profile_id": profile["id"]},
        )
        if owner != bob["id"]:
            assert result.status_code == 400
            assert not client.get("/api/profiles").json()["profiles"]
        else:
            assert result.status_code == 200
            assert result.json()["clusters"][0]["profile_id"] == profile["id"]
    assert client.get("/api/people").status_code == 403
