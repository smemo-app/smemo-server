"""Stufe 3: inhaltliche DB-Texte sind versiegelt, bleiben aber lesbar."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import repository as repo
from app.config import Settings
from app.crypto import CryptoError, is_envelope
from app.db_crypto import FieldCodec
from app.main import create_app


def _upload(client, wav_bytes, title: str) -> dict:
    response = client.post(
        "/api/sessions",
        files={"file": ("probe.wav", wav_bytes(), "audio/wav")},
        data={"title": title},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_session_title_is_sealed_but_readable(client, wav_bytes) -> None:
    detail = _upload(client, wav_bytes, "Geheimes Meeting")
    session_id = detail["session"]["id"]
    assert detail["session"]["title"] == "Geheimes Meeting"

    ctx = client.app.state.context
    raw = ctx.db.query_one("SELECT title FROM sessions WHERE id = ?", (session_id,))
    assert is_envelope(raw["title"])
    assert "Geheimes" not in str(raw["title"])
    # Lesen über das Repository entsiegelt transparent.
    assert repo.get_session(ctx.db, session_id)["title"] == "Geheimes Meeting"


def test_segments_and_events_are_sealed(client, wait_for, wav_bytes) -> None:
    detail = _upload(client, wav_bytes, "Transkript-Test")
    session_id = detail["session"]["id"]
    finished = wait_for(client, session_id)
    assert finished["session"]["status"] == "completed"
    assert finished["segments"], "Mock-STT muss Segmente liefern"
    assert finished["segments"][0]["text"]

    ctx = client.app.state.context
    for row in ctx.db.query("SELECT text FROM segments WHERE session_id = ?", (session_id,)):
        assert is_envelope(row["text"]), "Transkript liegt im Klartext in der DB"
    for row in ctx.db.query("SELECT message FROM events WHERE session_id = ?", (session_id,)):
        assert is_envelope(row["message"]), "Ereignis-Meldung liegt im Klartext in der DB"


def test_wrong_key_cannot_read_sealed_values(client, wav_bytes) -> None:
    detail = _upload(client, wav_bytes, "Schlüssel-Test")
    session_id = detail["session"]["id"]
    ctx = client.app.state.context
    raw = ctx.db.query_one("SELECT title FROM sessions WHERE id = ?", (session_id,))

    foreign = FieldCodec(b"\x11" * 32, key_id="fremd")
    with pytest.raises(CryptoError):
        foreign.open("sessions", "title", raw["title"])


def test_title_search_works_without_plaintext_index(client, wav_bytes) -> None:
    _upload(client, wav_bytes, "Projekt Alpha")
    _upload(client, wav_bytes, "Projekt Beta")
    response = client.get("/api/sessions", params={"q": "alpha"})
    assert response.status_code == 200
    titles = [item["title"] for item in response.json()["sessions"]]
    assert titles == ["Projekt Alpha"]


def test_encrypt_fields_can_be_disabled(tmp_path: Path, wav_bytes) -> None:
    app = create_app(
        Settings(
            data_dir=tmp_path / "data-plain",
            models_dir=tmp_path / "models-plain",
            stt_engine="mock",
            diarization_engine="mock",
            llm_backend="mock",
            multi_user=False,
            encrypt_fields=False,
        )
    )
    with TestClient(app) as client:
        detail = _upload(client, wav_bytes, "Klartext-Test")
        session_id = detail["session"]["id"]
        raw = app.state.context.db.query_one(
            "SELECT title FROM sessions WHERE id = ?", (session_id,)
        )
        assert not is_envelope(raw["title"])
        assert raw["title"] == "Klartext-Test"
