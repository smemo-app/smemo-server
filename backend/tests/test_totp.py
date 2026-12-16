"""TOTP (2FA): RFC-Vektoren, Einrichtung, Login-Pflicht, Admin-Reset, Log."""

from __future__ import annotations

import base64
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import totp
from app.clientinfo import describe_client, ip_scope
from app.config import Settings
from app.main import create_app

ADMIN_PASSWORD = "AdminPasswort123"
USER_PASSWORD = "BenutzerPasswort123"
NEW_PASSWORD = "ResetPasswort12345"

# RFC-6238-Testsecret ("12345678901234567890" als Base32).
RFC_SECRET = base64.b32encode(b"12345678901234567890").decode("ascii").rstrip("=")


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
def totp_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    app = create_app(_settings(tmp_path))
    with TestClient(app) as client:
        yield client


def _login(client: TestClient, username: str, password: str, code: str | None = None):
    payload = {"username": username, "password": password}
    if code is not None:
        payload["totp"] = code
    return client.post("/api/auth/login", json=payload)


def _ok_login(client: TestClient, username: str, password: str, code: str | None = None) -> dict:
    response = _login(client, username, password, code)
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


def _enable_totp(client: TestClient) -> str:
    setup = client.post("/api/auth/totp/setup", headers=_csrf(client))
    assert setup.status_code == 200, setup.text
    secret = setup.json()["secret"]
    enabled = client.post(
        "/api/auth/totp/enable",
        json={"code": totp.code_at(secret)},
        headers=_csrf(client),
    )
    assert enabled.status_code == 200, enabled.text
    return secret


# --- TOTP-Algorithmus -------------------------------------------------------
def test_totp_matches_rfc_vectors() -> None:
    assert totp.code_at(RFC_SECRET, at=59) == "287082"
    assert totp.code_at(RFC_SECRET, at=1111111109) == "081804"
    assert totp.code_at(RFC_SECRET, at=2000000000) == "279037"
    assert totp.verify(RFC_SECRET, "287082", at=59)
    # ±1 Zeitfenster (Uhren-Drift), aber nicht beliebig weit.
    assert totp.verify(RFC_SECRET, "287082", at=59 + totp.PERIOD)
    assert not totp.verify(RFC_SECRET, "287082", at=59 + 3 * totp.PERIOD)
    assert not totp.verify(RFC_SECRET, "abcdef", at=59)


def test_provisioning_uri_and_qr() -> None:
    uri = totp.provisioning_uri(RFC_SECRET, "anna")
    assert uri.startswith("otpauth://totp/Smemo:anna?")
    assert f"secret={RFC_SECRET}" in uri
    assert "issuer=Smemo" in uri
    svg = totp.qr_svg(uri)
    # qrcode ist optional; wenn installiert, kommt ein SVG zurück.
    if svg:
        assert "<svg" in svg and "path" in svg


def test_client_info_helpers() -> None:
    assert ip_scope("127.0.0.1").startswith("lokal")
    assert ip_scope("192.168.1.20") == "LAN (privat)"
    assert ip_scope("8.8.8.8").startswith("öffentlich")
    assert ip_scope("kaputt") == "unbekannt"
    ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
    )
    assert describe_client(ua) == "Edge · Windows"
    assert describe_client("smemo-client/1.0 python-httpx") == "Smemo-Client/CLI"



# --- Einrichtung & Login ----------------------------------------------------
def test_totp_setup_enable_login_and_disable(totp_client: TestClient) -> None:
    _ok_login(totp_client, "admin", ADMIN_PASSWORD)
    _create_user(totp_client, "tina", USER_PASSWORD)
    totp_client.post("/api/auth/logout")

    _ok_login(totp_client, "tina", USER_PASSWORD)
    assert totp_client.get("/api/auth/totp").json()["enabled"] is False

    setup = totp_client.post("/api/auth/totp/setup", headers=_csrf(totp_client))
    assert setup.status_code == 200, setup.text
    data = setup.json()
    assert data["secret"]
    assert data["uri"].startswith("otpauth://totp/")

    wrong = totp_client.post(
        "/api/auth/totp/enable", json={"code": "000000"}, headers=_csrf(totp_client)
    )
    assert wrong.status_code == 400
    enabled = totp_client.post(
        "/api/auth/totp/enable",
        json={"code": totp.code_at(data["secret"])},
        headers=_csrf(totp_client),
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["enabled"] is True
    assert totp_client.get("/api/auth/me").json()["user"]["totp_enabled"] is True

    # Ein neues Secret ohne Deaktivierung wäre ein 2FA-Bypass – nicht erlaubt.
    again = totp_client.post("/api/auth/totp/setup", headers=_csrf(totp_client))
    assert again.status_code == 400

    # Ohne Code ist der Login jetzt nicht mehr möglich.
    totp_client.post("/api/auth/logout")
    missing = _login(totp_client, "tina", USER_PASSWORD)
    assert missing.status_code == 401
    assert "2FA" in missing.json()["detail"]
    with_code = _ok_login(totp_client, "tina", USER_PASSWORD, totp.code_at(data["secret"]))
    assert with_code["user"]["totp_enabled"] is True

    # Falsches Passwort beim Deaktivieren wird abgelehnt.
    denied = totp_client.post(
        "/api/auth/totp/disable",
        json={"password": "falsch", "code": totp.code_at(data["secret"])},
        headers=_csrf(totp_client),
    )
    assert denied.status_code == 400
    disabled = totp_client.post(
        "/api/auth/totp/disable",
        json={"password": USER_PASSWORD, "code": totp.code_at(data["secret"])},
        headers=_csrf(totp_client),
    )
    assert disabled.status_code == 200, disabled.text
    assert totp_client.get("/api/auth/totp").json()["enabled"] is False

    # Login funktioniert wieder ohne Code.
    totp_client.post("/api/auth/logout")
    _ok_login(totp_client, "tina", USER_PASSWORD)


def test_account_page_has_security_section_and_login_page_has_code_field(
    totp_client: TestClient,
) -> None:
    login_page = totp_client.get("/login")
    assert 'id="totp-input"' in login_page.text
    _ok_login(totp_client, "admin", ADMIN_PASSWORD)
    account = totp_client.get("/users")
    assert 'id="totp-setup"' in account.text
    assert 'id="login-history"' in account.text


def test_login_history_records_success_failure_client_and_ip(totp_client: TestClient) -> None:
    _ok_login(totp_client, "admin", ADMIN_PASSWORD)
    _create_user(totp_client, "logina", USER_PASSWORD)
    totp_client.post("/api/auth/logout")

    assert _login(totp_client, "logina", "falsch123").status_code == 401
    _ok_login(totp_client, "logina", USER_PASSWORD)

    response = totp_client.get("/api/auth/logins?limit=10")
    assert response.status_code == 200, response.text
    events = response.json()["events"]
    assert len(events) >= 2
    latest = events[0]
    assert latest["success"] is True
    assert latest["method"] == "password"
    assert latest["ip"]
    assert latest["scope"]
    assert latest["client"]
    failed = [event for event in events if not event["success"]]
    assert failed and failed[0]["reason"]


def test_missing_totp_code_does_not_lock_account(totp_client: TestClient) -> None:
    """Ein fehlender Code (Feld erst nach Fehlermeldung sichtbar) sperrt nicht."""
    _ok_login(totp_client, "admin", ADMIN_PASSWORD)
    _create_user(totp_client, "nora", USER_PASSWORD)
    totp_client.post("/api/auth/logout")

    _ok_login(totp_client, "nora", USER_PASSWORD)
    secret = _enable_totp(totp_client)
    totp_client.post("/api/auth/logout")

    for _ in range(6):
        missing = _login(totp_client, "nora", USER_PASSWORD)
        assert missing.status_code == 401
        assert "2FA-Code erforderlich" in missing.json()["detail"]

    # Konto ist trotz mehrerer Versuche ohne Code nicht gesperrt.
    _ok_login(totp_client, "nora", USER_PASSWORD, totp.code_at(secret))


def test_login_errors_are_generic_except_2fa_prompt(totp_client: TestClient) -> None:
    """Nach korrektem Gate-Token keine Hinweise auf Benutzer/2FA/Status."""
    wrong = _login(totp_client, "admin", "falsch123")
    assert wrong.status_code == 401
    generic = wrong.json()["detail"]
    assert "Benutzername/Passwort oder 2FA-Code falsch" in generic

    unknown = _login(totp_client, "gibtsnicht", "irgendwas")
    assert unknown.status_code == 401
    assert unknown.json()["detail"] == generic

    _ok_login(totp_client, "admin", ADMIN_PASSWORD)
    _create_user(totp_client, "gina", USER_PASSWORD)
    totp_client.post("/api/auth/logout")
    _ok_login(totp_client, "gina", USER_PASSWORD)
    secret = _enable_totp(totp_client)
    totp_client.post("/api/auth/logout")

    # Falscher Code: generische Meldung (kein "ungültig"), Konto bleibt offen.
    invalid = _login(totp_client, "gina", USER_PASSWORD, "000000")
    assert invalid.status_code == 401
    assert invalid.json()["detail"] == generic

    # Fehlender Code: konkreter nächster Schritt, damit das Feld erscheint.
    missing = _login(totp_client, "gina", USER_PASSWORD)
    assert missing.status_code == 401
    assert missing.json()["detail"] == "2FA-Code erforderlich."

    _ok_login(totp_client, "gina", USER_PASSWORD, totp.code_at(secret))


def test_login_server_error_is_generic(
    totp_client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def boom(*args, **kwargs):
        raise RuntimeError("interner Testfehler")

    monkeypatch.setattr("app.auth.AuthService.login", boom)
    response = _login(totp_client, "admin", ADMIN_PASSWORD)

    assert response.status_code == 500
    detail = response.json()["detail"]
    assert "Serverfehler" in detail
    assert "interner Testfehler" not in detail


def test_login_js_does_not_redirect_on_auth_errors() -> None:
    """Ein 401 beim Login darf keine Reload-Schleife auslösen (2FA-Feld!)."""
    static = Path(totp.__file__).resolve().parent / "static"
    app_js = (static / "app.js").read_text(encoding="utf-8")
    login_js = (static / "page-login.js").read_text(encoding="utf-8")

    assert 'window.location.pathname !== "/login"' in app_js
    assert 'candidate === "/login"' in login_js


def test_admin_reset_totp_and_password(totp_client: TestClient) -> None:
    _ok_login(totp_client, "admin", ADMIN_PASSWORD)
    user = _create_user(totp_client, "resetme", USER_PASSWORD)
    totp_client.post("/api/auth/logout")

    _ok_login(totp_client, "resetme", USER_PASSWORD)
    _enable_totp(totp_client)
    totp_client.post("/api/auth/logout")

    _ok_login(totp_client, "admin", ADMIN_PASSWORD)
    reset = totp_client.delete(f"/api/users/{user['id']}/totp", headers=_csrf(totp_client))
    assert reset.status_code == 200, reset.text
    assert reset.json()["user"]["totp_enabled"] is False
    totp_client.post("/api/auth/logout")

    # 2FA ist weg – Login ohne Code möglich; Ereignis ist protokolliert.
    _ok_login(totp_client, "resetme", USER_PASSWORD)
    events = totp_client.get("/api/auth/logins?limit=20").json()["events"]
    assert any(event["method"] == "admin-totp-reset" for event in events)
    totp_client.post("/api/auth/logout")

    # Admin setzt das Passwort zurück (und protokolliert das).
    _ok_login(totp_client, "admin", ADMIN_PASSWORD)
    patched = totp_client.patch(
        f"/api/users/{user['id']}", json={"password": NEW_PASSWORD}, headers=_csrf(totp_client)
    )
    assert patched.status_code == 200, patched.text
    totp_client.post("/api/auth/logout")

    _ok_login(totp_client, "resetme", NEW_PASSWORD)
    events = totp_client.get("/api/auth/logins?limit=20").json()["events"]
    assert any(event["method"] == "admin-password-reset" for event in events)
