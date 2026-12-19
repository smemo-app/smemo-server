"""Hardware-Schlüssel (FIDO2/WebAuthn): dünner Wrapper um ``python-fido2``.

Hier liegt **nur** die Krypto-/Protokoll-Schicht (Options erzeugen, Antwort
prüfen, Credentials (de)serialisieren). Persistenz (Credentials/Challenges) und
der Login-Ablauf stehen in :mod:`app.repository` bzw. :mod:`app.auth`.

Alles läuft lokal: keine Netzwerkaufrufe, keine Cloud-Dienste. Voraussetzung im
Browser ist ein **sicherer Kontext** (HTTPS oder ``http://localhost``); die
RP-ID (Domain) muss stabil bleiben.
"""

from __future__ import annotations

import logging
from typing import Any
from urllib.parse import urlparse

from fido2 import cbor
from fido2.cose import CoseKey
from fido2.server import Fido2Server, reject_cross_origin
from fido2.utils import websafe_decode, websafe_encode
from fido2.webauthn import (
    AttestedCredentialData,
    AuthenticatorData,
    PublicKeyCredentialRpEntity,
    PublicKeyCredentialUserEntity,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

logger = logging.getLogger(__name__)

RP_NAME = "Smemo"
#: Challenge-Lebensdauer (Sekunden) – kurz halten.
CHALLENGE_TTL = 300
_AAGUID_ZERO = b"\x00" * 16


class WebAuthnError(RuntimeError):
    """WebAuthn-Schritt fehlgeschlagen (Klartext-Nachricht für die UI)."""


def rp_id_from(public_origin: str, request: Any) -> str:
    """RP-ID (Domain) bestimmen: konfigurierte Origin, sonst Request-Host."""
    origin = (public_origin or "").strip()
    host = ""
    if origin:
        host = urlparse(origin).hostname or ""
    if not host:
        host = getattr(getattr(request, "url", None), "hostname", "") or ""
    return str(host or "localhost")


def build_server(rp_id: str) -> Fido2Server:
    """Fido2Server für eine RP-ID (streng gegen Cross-Origin)."""
    return Fido2Server(
        PublicKeyCredentialRpEntity(id=rp_id, name=RP_NAME),
        verify_top_origin=reject_cross_origin,
    )


def user_entity(address: str, username: str) -> PublicKeyCredentialUserEntity:
    """``user.id`` ist der stabile Kontoschlüssel (Bytes)."""
    return PublicKeyCredentialUserEntity(
        id=str(address).encode("utf-8"),
        name=str(username or address),
        display_name=str(username or address),
    )


# --- Serialisierung ----------------------------------------------------------
def credential_to_row(credential: AttestedCredentialData) -> dict[str, str]:
    """AttestedCredentialData → DB-taugliche Strings (websafe/CBOR)."""
    return {
        "credential_id": websafe_encode(credential.credential_id),
        "public_key": websafe_encode(cbor.encode(credential.public_key)),
        "aaguid": bytes(credential.aaguid).hex(),
    }


def credential_from_row(row: dict[str, Any]) -> AttestedCredentialData:
    """Gespeicherte Strings → AttestedCredentialData (für Verifikation)."""
    aaguid = bytes.fromhex(str(row.get("aaguid") or "")) if row.get("aaguid") else _AAGUID_ZERO
    credential_id = websafe_decode(str(row["credential_id"]))
    public_key = CoseKey.parse(cbor.decode(websafe_decode(str(row["public_key"]))))
    return AttestedCredentialData.create(aaguid, credential_id, public_key)


def credentials_from_rows(rows: list[dict[str, Any]]) -> list[AttestedCredentialData]:
    return [credential_from_row(row) for row in rows]


# --- Zeremonien --------------------------------------------------------------
def register_begin(
    server: Fido2Server,
    user: dict[str, Any],
    credentials: list[AttestedCredentialData],
    *,
    passwordless: bool = False,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Registrierung starten.

    ``passwordless=True`` erzeugt einen **Passkey** (Discoverable Credential,
    ``residentKey: required`` + Benutzerverifikation Pflicht) – Voraussetzung für
    den passwortlosen Login. ``passwordless=False`` registriert einen
    klassischen **zweiten Faktor** (nicht discoverable), der nicht in der
    Passkey-Liste des Geräts auftaucht.
    """
    options, state = server.register_begin(
        user_entity(str(user.get("id") or ""), str(user.get("username") or "")),
        credentials=credentials,
        resident_key_requirement=(
            ResidentKeyRequirement.REQUIRED
            if passwordless
            else ResidentKeyRequirement.DISCOURAGED
        ),
        user_verification=(
            UserVerificationRequirement.REQUIRED
            if passwordless
            else UserVerificationRequirement.PREFERRED
        ),
    )
    return dict(options), state


def register_complete(
    server: Fido2Server, state: dict[str, Any], response: dict[str, Any]
) -> AttestedCredentialData:
    try:
        auth_data = server.register_complete(state, response)
    except Exception as exc:  # noqa: BLE001 - jede Verletzung = ungültig
        raise WebAuthnError(f"Registrierung konnte nicht geprüft werden: {exc}") from exc
    credential = auth_data.credential_data
    if credential is None:
        raise WebAuthnError("Antwort enthält keine Schlüsseldaten.")
    return credential


def authenticate_begin(
    server: Fido2Server,
    credentials: list[AttestedCredentialData] | None,
    *,
    user_verification: UserVerificationRequirement = UserVerificationRequirement.PREFERRED,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Assertion starten. Ohne ``credentials`` werden Discoverable Credentials
    (Passkeys) angeboten – Basis für den passwortlosen Login."""
    options, state = server.authenticate_begin(
        credentials or None, user_verification=user_verification
    )
    return dict(options), state


def authenticate_begin_passwordless(
    server: Fido2Server, credentials: list[AttestedCredentialData] | None
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Wie ``authenticate_begin``, verlangt aber Benutzerverifikation (PIN/
    Biometrie) – nötig, weil dieser Login allein einen Faktor darstellt."""
    return authenticate_begin(
        server, credentials, user_verification=UserVerificationRequirement.REQUIRED
    )


def authenticate_complete(
    server: Fido2Server,
    state: dict[str, Any],
    credentials: list[AttestedCredentialData],
    response: dict[str, Any],
) -> tuple[AttestedCredentialData, int]:
    try:
        credential = server.authenticate_complete(state, credentials, response)
        auth_data = AuthenticatorData(websafe_decode(response["response"]["authenticatorData"]))
    except Exception as exc:  # noqa: BLE001 - jede Verletzung = ungültig
        raise WebAuthnError(f"Hardware-Schlüssel konnte nicht geprüft werden: {exc}") from exc
    return credential, int(auth_data.counter)


__all__ = [
    "CHALLENGE_TTL",
    "RP_NAME",
    "WebAuthnError",
    "authenticate_begin",
    "authenticate_begin_passwordless",
    "authenticate_complete",
    "build_server",
    "credential_from_row",
    "credential_to_row",
    "credentials_from_rows",
    "register_begin",
    "register_complete",
    "rp_id_from",
]
