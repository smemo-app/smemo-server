"""Hardware-Schlüssel (FIDO2/WebAuthn): 2FA-Schlüssel + passwortlose Passkeys.

Die Tests nutzen einen kleinen **Software-Authenticator** (echtes ES256 über
``cryptography`` + CBOR), damit die komplette Krypto-Prüfung des Servers
(``python-fido2``) durchlaufen wird – kein Mock.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from pathlib import Path

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient
from fido2 import cbor
from fido2.utils import websafe_decode, websafe_encode

from app.config import Settings
from app.main import create_app
from app import totp as totp_util

ADMIN_PASSWORD = "AdminPasswort123"
USER_PASSWORD = "BenutzerPasswort123"
NEW_PASSWORD = "NeuesPasswort456"
ORIGIN = "https://testserver"


class SoftAuthenticator:
    """Ein Authenticator im Speicher (ES256), ohne Hardware."""

    def __init__(self) -> None:
        self._private = ec.generate_private_key(ec.SECP256R1())
        numbers = self._private.public_key().public_numbers()
        self.cose = {
            1: 2,  # EC2
            3: -7,  # ES256
            -1: 1,  # P-256
            -2: numbers.x.to_bytes(32, "big"),
            -3: numbers.y.to_bytes(32, "big"),
        }
        self.credential_id = secrets.token_bytes(32)
        self.counter = 0
        self.user_id = b""

    def _cose_bytes(self) -> bytes:
        return cbor.encode(self.cose)

    def register(self, options: dict, origin: str = ORIGIN) -> dict:
        public_key = options["publicKey"]
        self.user_id = websafe_decode(public_key["user"]["id"])
        challenge = public_key["challenge"]
        client_data = json.dumps(
            {"type": "webauthn.create", "challenge": challenge, "origin": origin}
        ).encode("utf-8")
        rp_hash = hashlib.sha256(public_key["rp"]["id"].encode("utf-8")).digest()
        auth_data = (
            rp_hash
            + bytes([0x45])  # UP | UV | AT (attested credential data)
            + (0).to_bytes(4, "big")
            + b"\x00" * 16  # AAGUID
            + len(self.credential_id).to_bytes(2, "big")
            + self.credential_id
            + self._cose_bytes()
        )
        attestation = cbor.encode({"fmt": "none", "attStmt": {}, "authData": auth_data})
        return {
            "id": websafe_encode(self.credential_id),
            "rawId": websafe_encode(self.credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": websafe_encode(client_data),
                "attestationObject": websafe_encode(attestation),
            },
        }

    def assert_credential(self, options: dict, origin: str = ORIGIN) -> dict:
        public_key = options["publicKey"]
        challenge = public_key["challenge"]
        client_data = json.dumps(
            {"type": "webauthn.get", "challenge": challenge, "origin": origin}
        ).encode("utf-8")
        rp_id = public_key.get("rpId") or ""
        rp_hash = hashlib.sha256(rp_id.encode("utf-8")).digest()
        self.counter += 1
        # Flags: UP | UV (Benutzerverifikation) – nötig für den passwortlosen
        # Login (dort ist UV vorgeschrieben).
        auth_data = rp_hash + bytes([0x05]) + self.counter.to_bytes(4, "big")
        signature = self._private.sign(
            auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256())
        )
        return {
            "id": websafe_encode(self.credential_id),
            "rawId": websafe_encode(self.credential_id),
            "type": "public-key",
            "response": {
                "clientDataJSON": websafe_encode(client_data),
                "authenticatorData": websafe_encode(auth_data),
                "signature": websafe_encode(signature),
                "userHandle": websafe_encode(self.user_id),
            },
        }


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        data_dir=tmp_path / "data",
        models_dir=tmp_path / "models",
        stt_engine="mock",
        diarization_engine="mock",
        llm_backend="mock",
        multi_user=True,
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture()
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", ADMIN_PASSWORD)
    # WebAuthn verlangt einen sicheren Kontext – deshalb HTTPS als Test-Basis.
    with TestClient(create_app(_settings(tmp_path)), base_url="https://testserver") as test_client:
        yield test_client


def _csrf(client: TestClient) -> dict[str, str]:
    return {"X-CSRF-Token": client.cookies.get("smemo_csrf") or ""}


def _login_password(client: TestClient, password: str = ADMIN_PASSWORD) -> None:
    response = client.post(
        "/api/auth/login", json={"username": "admin", "password": password}
    )
    assert response.status_code == 200, response.text


def _register(
    client: TestClient,
    device: SoftAuthenticator,
    *,
    usage: str = "second_factor",
    password: str | None = ADMIN_PASSWORD,
    label: str = "Test-Stick",
    totp: str | None = None,
) -> dict:
    body: dict = {"usage": usage}
    if password is not None:
        body["password"] = password
    if totp:
        body["totp"] = totp
    started = client.post(
        "/api/auth/webauthn/register/begin", json=body, headers=_csrf(client)
    )
    assert started.status_code == 200, started.text
    payload = started.json()
    finished = client.post(
        "/api/auth/webauthn/register/finish",
        json={
            "challenge_id": payload["challenge_id"],
            "credential": device.register(payload["options"]),
            "label": label,
        },
        headers=_csrf(client),
    )
    assert finished.status_code == 200, finished.text
    return finished.json()["credential"]


# --- Zweiter Faktor ---------------------------------------------------------
def test_register_second_factor_and_login(client: TestClient) -> None:
    _login_password(client)
    assert client.get("/api/auth/webauthn").json()["credentials"] == []

    device = SoftAuthenticator()
    credential = _register(client, device)
    assert credential["label"] == "Test-Stick"
    assert credential["usage"] == "second_factor"

    listing = client.get("/api/auth/webauthn").json()
    assert listing["enabled"] is True
    assert len(listing["credentials"]) == 1

    # Neuanmeldung: Passwort ok, aber Hardware-Schlüssel erforderlich.
    client.post("/api/auth/logout")
    first = client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    )
    assert first.status_code == 200, first.text
    body = first.json()
    assert body["ok"] is False and body["next"] == "webauthn"
    assert body["options"]["publicKey"]["allowCredentials"]
    # Noch keine Sitzung.
    assert client.get("/api/auth/me").json()["authenticated"] is False

    second = client.post(
        "/api/auth/login/webauthn",
        json={
            "challenge_id": body["challenge_id"],
            "credential": device.assert_credential(body["options"]),
        },
    )
    assert second.status_code == 200, second.text
    assert second.json()["ok"] is True
    me = client.get("/api/auth/me").json()
    assert me["authenticated"] is True and me["user"]["username"] == "admin"


def test_register_requires_password(client: TestClient) -> None:
    _login_password(client)
    started = client.post(
        "/api/auth/webauthn/register/begin",
        json={"usage": "second_factor", "password": "falsch"},
        headers=_csrf(client),
    )
    assert started.status_code == 400


def test_login_webauthn_rejects_bad_signature(client: TestClient) -> None:
    _login_password(client)
    device = SoftAuthenticator()
    _register(client, device)
    client.post("/api/auth/logout")
    body = client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    ).json()
    credential = device.assert_credential(body["options"])
    # Signatur manipulieren.
    signature = websafe_decode(credential["response"]["signature"])
    credential["response"]["signature"] = websafe_encode(
        bytes([signature[0] ^ 0xFF]) + signature[1:]
    )
    rejected = client.post(
        "/api/auth/login/webauthn",
        json={"challenge_id": body["challenge_id"], "credential": credential},
    )
    assert rejected.status_code == 401


def test_login_webauthn_challenge_is_single_use(client: TestClient) -> None:
    _login_password(client)
    device = SoftAuthenticator()
    _register(client, device)
    client.post("/api/auth/logout")
    body = client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    ).json()
    credential = device.assert_credential(body["options"])
    first = client.post(
        "/api/auth/login/webauthn",
        json={"challenge_id": body["challenge_id"], "credential": credential},
    )
    assert first.status_code == 200, first.text
    client.post("/api/auth/logout")
    reused = client.post(
        "/api/auth/login/webauthn",
        json={"challenge_id": body["challenge_id"], "credential": credential},
    )
    assert reused.status_code == 401


def test_admin_can_reset_webauthn(client: TestClient) -> None:
    _login_password(client)
    csrf = _csrf(client)
    device = SoftAuthenticator()
    _register(client, device)
    admin_id = client.get("/api/auth/me").json()["user"]["id"]

    reset = client.delete(f"/api/users/{admin_id}/webauthn", headers=csrf)
    assert reset.status_code == 200, reset.text
    # Der Reset widerruft Sitzungen des Ziels (wie beim 2FA-Reset): neu anmelden.
    _login_password(client)
    assert client.get("/api/auth/webauthn").json()["credentials"] == []


def test_begin_requires_authentication(client: TestClient) -> None:
    response = client.post(
        "/api/auth/webauthn/register/begin",
        json={"usage": "second_factor"},
        headers=_csrf(client),
    )
    assert response.status_code == 401


def test_totp_still_works_with_webauthn_registered(client: TestClient) -> None:
    """Clients ohne WebAuthn (PC/Mobile) können weiter TOTP nutzen."""
    _login_password(client)
    device = SoftAuthenticator()
    _register(client, device)

    setup = client.post("/api/auth/totp/setup", headers=_csrf(client)).json()
    code = totp_util.code_at(setup["secret"])
    enabled = client.post(
        "/api/auth/totp/enable", json={"code": code}, headers=_csrf(client)
    )
    assert enabled.status_code == 200, enabled.text

    client.post("/api/auth/logout")
    # Ohne Code: WebAuthn angeboten (Hardware-Schlüssel vorhanden).
    offer = client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    ).json()
    assert offer.get("next") == "webauthn"
    # Mit gültigem TOTP-Code: Anmeldung gelingt (Fallback).
    totp_code = totp_util.code_at(setup["secret"])
    fallback = client.post(
        "/api/auth/login",
        json={"username": "admin", "password": ADMIN_PASSWORD, "totp": totp_code},
    )
    assert fallback.status_code == 200, fallback.text
    assert fallback.json()["ok"] is True


# --- Passwortlos ------------------------------------------------------------
def _activate_passwordless(client: TestClient, device: SoftAuthenticator) -> list[str]:
    _login_password(client)
    credential = _register(client, device, usage="passwordless")
    codes = credential.get("recovery_codes") or []
    assert credential.get("auth_mode") == "passwordless"
    assert len(codes) == 10
    return codes


def test_passwordless_activation_disables_password(client: TestClient) -> None:
    device = SoftAuthenticator()
    _activate_passwordless(client, device)
    me = client.get("/api/auth/me").json()
    assert me["user"]["auth_mode"] == "passwordless"

    client.post("/api/auth/logout")
    # Passwort-Login ist jetzt gesperrt.
    blocked = client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    )
    assert blocked.status_code == 401


def test_passwordless_login_requires_username(client: TestClient) -> None:
    device = SoftAuthenticator()
    _activate_passwordless(client, device)
    client.post("/api/auth/logout")

    started = client.post("/api/auth/webauthn/passwordless/begin", json={})
    assert started.status_code == 400


def test_passwordless_login(client: TestClient) -> None:
    device = SoftAuthenticator()
    _activate_passwordless(client, device)
    client.post("/api/auth/logout")

    payload = client.post(
        "/api/auth/webauthn/passwordless/begin", json={"username": "admin"}
    ).json()
    assert payload["options"]["publicKey"]["allowCredentials"]
    finished = client.post(
        "/api/auth/webauthn/passwordless/finish",
        json={
            "challenge_id": payload["challenge_id"],
            "credential": device.assert_credential(payload["options"]),
        },
    )
    assert finished.status_code == 200, finished.text
    me = client.get("/api/auth/me").json()
    assert me["authenticated"] is True and me["user"]["username"] == "admin"


def test_second_factor_cannot_be_used_for_passwordless(client: TestClient) -> None:
    """Ein 2FA-Schlüssel darf nicht den passwortlosen Login ermöglichen."""
    _login_password(client)
    device = SoftAuthenticator()
    _register(client, device, usage="second_factor")
    client.post("/api/auth/logout")

    started = client.post(
        "/api/auth/webauthn/passwordless/begin", json={"username": "admin"}
    )
    # Konto ist nicht auf passwortlos -> generischer Fehler.
    assert started.status_code == 401


def test_recovery_login_for_passwordless(client: TestClient) -> None:
    device = SoftAuthenticator()
    codes = _activate_passwordless(client, device)
    client.post("/api/auth/logout")

    used = client.post(
        "/api/auth/login/recovery", json={"username": "admin", "code": codes[0]}
    )
    assert used.status_code == 200, used.text
    me = client.get("/api/auth/me").json()
    assert me["authenticated"] is True

    client.post("/api/auth/logout")
    # Code ist einmalig: die Wiederverwendung schlägt fehl.
    reused = client.post(
        "/api/auth/login/recovery", json={"username": "admin", "code": codes[0]}
    )
    assert reused.status_code == 401
    # Ein anderer (noch offener) Code funktioniert.
    ok = client.post(
        "/api/auth/login/recovery", json={"username": "admin", "code": codes[1]}
    )
    assert ok.status_code == 200, ok.text


def test_recovery_login_password_account_needs_password(client: TestClient) -> None:
    _login_password(client)
    codes = client.post("/api/auth/recovery", headers=_csrf(client)).json()["codes"]
    client.post("/api/auth/logout")

    first = client.post(
        "/api/auth/login/recovery", json={"username": "admin", "code": codes[0]}
    )
    assert first.status_code == 200 and first.json().get("next") == "password"

    second = client.post(
        "/api/auth/login/recovery",
        json={"username": "admin", "code": codes[0], "password": ADMIN_PASSWORD},
    )
    assert second.status_code == 200, second.text
    assert second.json()["ok"] is True


def test_disable_passwordless_keeps_passkeys(client: TestClient) -> None:
    device = SoftAuthenticator()
    _activate_passwordless(client, device)

    disabled = client.post(
        "/api/auth/passwordless/disable",
        json={"new_password": NEW_PASSWORD, "keep_as_second_factor": True},
        headers=_csrf(client),
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["user"]["auth_mode"] == "password"

    # Passkey bleibt als 2FA-Schlüssel erhalten.
    listing = client.get("/api/auth/webauthn").json()
    assert listing["credentials"][0]["usage"] == "second_factor"

    client.post("/api/auth/logout")
    first = client.post(
        "/api/auth/login", json={"username": "admin", "password": NEW_PASSWORD}
    ).json()
    assert first.get("next") == "webauthn"
    done = client.post(
        "/api/auth/login/webauthn",
        json={
            "challenge_id": first["challenge_id"],
            "credential": device.assert_credential(first["options"]),
        },
    )
    assert done.status_code == 200, done.text


def test_convert_second_factor_to_passwordless(client: TestClient) -> None:
    """Derselbe Schlüssel wird beim Passkey-Registrieren von 2FA umgestellt."""
    _login_password(client)
    device = SoftAuthenticator()
    _register(client, device, usage="second_factor")

    converted = _register(client, device, usage="passwordless")
    assert converted["converted"] is True
    assert converted["auth_mode"] == "passwordless"

    listing = client.get("/api/auth/webauthn").json()
    assert len(listing["credentials"]) == 1
    assert listing["credentials"][0]["usage"] == "passwordless"
