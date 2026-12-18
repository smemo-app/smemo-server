"""RAG-Chat über Transkripte (Plan 03)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


@pytest.fixture()
def rag_client(tmp_path: Path):
    settings = Settings(
        data_dir=tmp_path / "data",
        models_dir=tmp_path / "models",
        stt_engine="mock",
        diarization_engine="mock",
        llm_backend="mock",
        api_token="",
        multi_user=False,
        allow_insecure=True,
        rag_enabled=True,
    )
    with TestClient(create_app(settings)) as client:
        yield client


def _upload(client, wav_bytes, title: str) -> str:
    response = client.post(
        "/api/sessions",
        files={"file": ("r.wav", wav_bytes(2.0), "audio/wav")},
        data={"title": title},
    )
    assert response.status_code == 201, response.text
    return response.json()["session"]["id"]


def test_rag_index_and_chat_context(rag_client: TestClient, wav_bytes, wait_for, tmp_path: Path) -> None:
    session_id = _upload(rag_client, wav_bytes, "Budget")
    wait_for(rag_client, session_id)

    assert rag_client.get("/api/rag/status").json()["retrieval"] is True

    embed = rag_client.post(f"/api/sessions/{session_id}/embed")
    assert embed.status_code == 200, embed.text
    assert embed.json()["indexed"] >= 1

    sources = rag_client.get("/api/rag/sources").json()["sources"]
    assert any(item["id"] == session_id and item["indexed"] for item in sources)

    chat_id = rag_client.post(
        "/api/chats", json={"title": "Frage", "context_session_ids": [session_id]}
    ).json()["chat"]["id"]
    with rag_client.stream(
        "POST", f"/api/chats/{chat_id}/messages/stream", json={"content": "Worum ging es?"}
    ) as response:
        events = [
            json.loads(line[len("data: ") :])
            for line in response.iter_lines()
            if line.startswith("data: ")
        ]
    done = [event for event in events if event["type"] == "done"][0]
    assert done["sources"], "RAG-Kontext sollte Quellen liefern"

    # Vektor liegt versiegelt in der DB.
    connection = sqlite3.connect(str(tmp_path / "data" / "smemo.sqlite3"))
    try:
        raw = connection.execute("SELECT vector FROM segment_embeddings").fetchone()[0]
    finally:
        connection.close()
    assert str(raw).startswith("{")


def test_rag_full_text_context_without_embeddings(client, wav_bytes, wait_for) -> None:
    """Ohne Embeddings: Kontext kommt als Volltext (funktioniert mit jedem Modell)."""
    session_id = _upload(client, wav_bytes, "Ohne RAG")
    wait_for(client, session_id)
    status = client.get("/api/rag/status").json()
    assert status["retrieval"] is False
    assert client.post(f"/api/sessions/{session_id}/embed").status_code == 400

    chat_id = client.post(
        "/api/chats", json={"title": "Frage", "context_session_ids": [session_id]}
    ).json()["chat"]["id"]
    with client.stream(
        "POST", f"/api/chats/{chat_id}/messages/stream", json={"content": "Worum ging es?"}
    ) as response:
        events = [
            json.loads(line[len("data: ") :])
            for line in response.iter_lines()
            if line.startswith("data: ")
        ]
    done = [event for event in events if event["type"] == "done"][0]
    assert done["sources"], "Volltext-Kontext sollte Quellen liefern"
