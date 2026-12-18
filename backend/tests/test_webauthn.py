"""Hardware-Schlüssel (FIDO2/WebAuthn): Registrierung + Anmeldung als 2. Faktor.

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
            + bytes([0x41])  # UP | AT (attested credential data)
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


def _login_password(client: TestClient) -> None:
    response = client.post(
        "/api/auth/login", json={"username": "admin", "password": ADMIN_PASSWORD}
    )
    assert response.status_code == 200, response.text


def _register(client: TestClient, device: SoftAuthenticator) -> dict:
    started = client.post(
        "/api/auth/webauthn/register/begin", headers=_csrf(client)
    )
    assert started.status_code == 200, started.text
    payload = started.json()
    finished = client.post(
        "/api/auth/webauthn/register/finish",
        json={
            "challenge_id": payload["challenge_id"],
            "credential": device.register(payload["options"]),
            "label": "Test-Stick",
        },
        headers=_csrf(client),
    )
    assert finished.status_code == 200, finished.text
    return finished.json()["credential"]


def test_register_and_passwordless_step(client: TestClient) -> None:
    _login_password(client)
    assert client.get("/api/auth/webauthn").json()["credentials"] == []

    device = SoftAuthenticator()
    credential = _register(client, device)
    assert credential["label"] == "Test-Stick"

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

    created = client.post(
        "/api/users",
        json={"username": "anna", "password": USER_PASSWORD, "role": "user"},
        headers=csrf,
    )
    assert created.status_code == 201, created.text

    reset = client.delete(f"/api/users/{admin_id}/webauthn", headers=csrf)
    assert reset.status_code == 200, reset.text
    # Der Reset widerruft Sitzungen des Ziels (wie beim 2FA-Reset): neu anmelden.
    _login_password(client)
    assert client.get("/api/auth/webauthn").json()["credentials"] == []


def test_begin_requires_authentication(client: TestClient) -> None:
    response = client.post("/api/auth/webauthn/register/begin", headers=_csrf(client))
    assert response.status_code == 401


def test_passwordless_login(client: TestClient) -> None:
    """Passkey ohne Benutzername (Discoverable Credential)."""
    _login_password(client)
    device = SoftAuthenticator()
    _register(client, device)
    client.post("/api/auth/logout")

    started = client.post("/api/auth/webauthn/passwordless/begin", json={})
    assert started.status_code == 200, started.text
    payload = started.json()
    assert "publicKey" in payload["options"]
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


def test_passwordless_login_with_username(client: TestClient) -> None:
    """Passkey mit Benutzername (beschränkt die Auswahl auf dessen Schlüssel)."""
    _login_password(client)
    device = SoftAuthenticator()
    _register(client, device)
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
