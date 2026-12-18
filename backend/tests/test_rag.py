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

    history = rag_client.get(f"/api/chats/{chat_id}").json()["messages"]
    assert history[0]["sources"] == []
    assert history[-1]["sources"] == done["message"]["sources"] == done["sources"]

    # Vektor und Quellenausschnitte liegen versiegelt in der DB.
    connection = sqlite3.connect(str(tmp_path / "data" / "smemo.sqlite3"))
    try:
        raw = connection.execute("SELECT vector FROM segment_embeddings").fetchone()[0]
        sources_raw = connection.execute(
            "SELECT sources FROM chat_messages WHERE role = 'assistant'"
        ).fetchone()[0]
        assert sources_raw.startswith("{") and session_id not in sources_raw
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


def _ask(client, session_ids):
    chat_id = client.post(
        "/api/chats", json={"context_session_ids": session_ids}
    ).json()["chat"]["id"]
    response = client.post(
        f"/api/chats/{chat_id}/messages/stream", json={"content": "Frage?"}
    )
    events = [json.loads(line[6:]) for line in response.iter_lines() if line.startswith("data: ")]
    return next(event["sources"] for event in events if event["type"] == "done")


def test_auto_index_reuses_and_repairs(rag_client, wav_bytes, wait_for, monkeypatch):
    from app import repository as repo

    ctx = rag_client.app.state.context
    mock = ctx.llm.get()
    embed = mock.embed
    batches = []

    async def count(texts, *, model):
        assert model == ctx.rag.model
        if texts != ["Frage?"]:
            batches.append(texts)
        return await embed(texts, model=model)

    monkeypatch.setattr(mock, "embed", count)
    sid = _upload(rag_client, wav_bytes, "Automatisch")
    wait_for(rag_client, sid)
    assert sid in repo.indexed_session_ids(ctx.db, ctx.rag.model)
    assert len(batches) == 1
    assert _ask(rag_client, [sid])[0]["speaker"]
    assert len(batches) == 1

    # Ein veraltetes ready-Flag allein darf nicht genügen.
    repo.delete_session_embeddings(ctx.db, sid)
    assert not repo.indexed_session_ids(ctx.db, ctx.rag.model)
    assert _ask(rag_client, [sid])[0]["speaker"]
    assert len(batches) == 2

    repo.delete_segments(ctx.db, sid)
    repo.insert_segments(ctx.db, sid, [
        {"track_id": "test", "start_ms": 321, "end_ms": 789, "text": "Aktuell"}
    ])
    assert not repo.get_index_state(ctx.db, sid, ctx.rag.model)
    source = _ask(rag_client, [sid])[0]
    assert source["start_ms"] == 321 and source["text"] == "Aktuell"
    assert len(batches) == 3


def test_embedding_failure_keeps_transcript_and_full_context(
    rag_client, wav_bytes, wait_for, monkeypatch
):
    from app import repository as repo

    ctx = rag_client.app.state.context

    async def incomplete(texts, *, model):
        return []

    monkeypatch.setattr(ctx.llm.get(), "embed", incomplete)
    sid = _upload(rag_client, wav_bytes, "Ohne Modell")
    assert wait_for(rag_client, sid)["session"]["status"] == "completed"
    assert _ask(rag_client, [sid])[0]["session_id"] == sid
    assert not repo.get_index_state(ctx.db, sid, ctx.rag.model)


@pytest.mark.parametrize("mode", ["auto", "full"])
def test_foreign_context_never_indexed_or_used(rag_client, wav_bytes, wait_for, mode):
    from app import repository as repo

    ctx = rag_client.app.state.context
    ctx.settings.rag_mode = mode
    sid = _upload(rag_client, wav_bytes, "Fremd")
    wait_for(rag_client, sid)
    ctx.db.execute("UPDATE sessions SET user_id = 'other' WHERE id = ?", (sid,))
    repo.delete_session_embeddings(ctx.db, sid)
    assert not _ask(rag_client, [sid])
    assert ctx.db.query("SELECT id FROM segment_embeddings") == []


def test_speaker_change_during_embedding_prevents_stale_index(
    rag_client, wav_bytes, wait_for, monkeypatch
):
    from app import repository as repo

    ctx = rag_client.app.state.context
    sid = _upload(rag_client, wav_bytes, "Korrektur")
    wait_for(rag_client, sid)
    segment_id = repo.list_segments(ctx.db, sid)[0]["id"]

    def rename(name):
        assert repo.update_segment_speaker(
            ctx.db, session_id=sid, segment_id=segment_id, speaker_key="a", speaker_label=name
        )

    rename("Anna")
    assert not repo.get_index_state(ctx.db, sid, ctx.rag.model)
    mock = ctx.llm.get()
    embed = mock.embed

    async def change(texts, *, model):
        rename("Berta")
        return await embed(texts, model=model)

    with monkeypatch.context() as patch:
        patch.setattr(mock, "embed", change)
        assert _ask(rag_client, [sid])[0]["session_id"] == sid
        assert not repo.get_index_state(ctx.db, sid, ctx.rag.model)
    assert any(source["speaker"] == "Berta" for source in _ask(rag_client, [sid]))


def test_index_and_query_use_local_ollama_even_with_other_default(
    rag_client, wav_bytes, wait_for, monkeypatch
):
    from app import repository as repo
    from app.llm.mock import MockLLM

    ctx = rag_client.app.state.context
    calls = []

    class LocalOllama(MockLLM):
        base_url = "http://ollama:11434"

        async def embed(self, texts, *, model):
            calls.append(texts)
            return await super().embed(texts, model=model)

    monkeypatch.setitem(ctx.llm.clients, "local", LocalOllama())
    monkeypatch.setitem(ctx.llm.types, "local", "ollama")
    monkeypatch.setitem(ctx.llm.types, "mock", "openai")
    sid = _upload(rag_client, wav_bytes, "Lokal")
    wait_for(rag_client, sid)
    assert _ask(rag_client, [sid])[0]["speaker"]
    assert len(calls) == 2 and calls[-1] == ["Frage?"]

    # Selbst eine explizite Remote-Freigabe für den Chat gilt nicht fürs Einbetten.
    ctx.settings.allow_remote_llm = True
    monkeypatch.setattr(LocalOllama, "base_url", "https://remote.example.org")
    repo.delete_session_embeddings(ctx.db, sid)
    assert _ask(rag_client, [sid])[0]["session_id"] == sid
    assert len(calls) == 2
    assert not repo.indexed_session_ids(ctx.db, ctx.rag.model)


def test_saved_sources_respect_current_ownership(client, wav_bytes, wait_for):
    from app import repository as repo

    db = client.app.state.context.db
    ids = [_upload(client, wav_bytes, title) for title in ("Eins", "Zwei", "Drei")]
    for sid in ids:
        wait_for(client, sid)
    chat_id = client.post("/api/chats", json={"context_session_ids": ids}).json()["chat"]["id"]
    url = f"/api/chats/{chat_id}"
    sent = client.post(url + "/messages", json={"content": "Frage?"}).json()
    sources = sent["assistant_message"]["sources"]
    assert [source["session_id"] for source in sources] == ids
    assert client.get(url).json()["messages"][-1]["sources"] == sources
    db.execute("UPDATE sessions SET user_id = 'other' WHERE id = ?", (ids[0],))
    repo.delete_session(db, ids[1])
    assert client.get(url).json()["messages"][-1]["sources"] == sources[2:]


def test_speaker_role_reindexes_chat_sources(rag_client, wav_bytes, wait_for):
    from app import repository as repo

    ctx = rag_client.app.state.context
    sid = _upload(rag_client, wav_bytes, "Rollen")
    cluster = wait_for(rag_client, sid)["clusters"][0]
    assert sid in repo.indexed_session_ids(ctx.db, ctx.rag.model)
    response = rag_client.patch(
        f"/api/sessions/{sid}/speakers/{cluster['id']}",
        json={"label": "Julia", "role": "Moderation"},
    )
    assert response.status_code == 200
    assert not repo.get_index_state(ctx.db, sid, ctx.rag.model)
    assert _ask(rag_client, [sid])[0]["speaker"] == "Julia · Moderation"
    assert sid in repo.indexed_session_ids(ctx.db, ctx.rag.model)
