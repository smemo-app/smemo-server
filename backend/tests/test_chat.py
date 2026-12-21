"""Chats: CRUD, verschlüsselte Speicherung, Anhänge, Skills und Fähigkeiten."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from app.crypto.files import MAGIC_V2
from app.llm.catalog import model_capabilities


def _png_bytes() -> bytes:
    # 1x1 transparentes PNG
    import base64

    return base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
    )


def test_chat_crud_and_send(client) -> None:
    created = client.post("/api/chats", json={"title": "Erster Chat", "skills": ["concise"]})
    assert created.status_code == 201, created.text
    chat = created.json()["chat"]
    assert chat["title"] == "Erster Chat"
    assert chat["skills"] == ["concise"]
    chat_id = chat["id"]

    sent = client.post(f"/api/chats/{chat_id}/messages", json={"content": "Hallo Welt"})
    assert sent.status_code == 200, sent.text
    payload = sent.json()
    assert payload["user_message"]["role"] == "user"
    assert payload["user_message"]["content"] == "Hallo Welt"
    assert payload["assistant_message"]["role"] == "assistant"
    assert payload["assistant_message"]["content"]

    detail = client.get(f"/api/chats/{chat_id}").json()
    assert len(detail["messages"]) == 2

    listing = client.get("/api/chats").json()["chats"]
    assert any(item["id"] == chat_id and item["message_count"] == 2 for item in listing)

    assert client.delete(f"/api/chats/{chat_id}").status_code == 204
    assert client.get(f"/api/chats/{chat_id}").status_code == 404


def test_chat_auto_title_on_first_message(client) -> None:
    chat_id = client.post("/api/chats", json={}).json()["chat"]["id"]
    assert client.get(f"/api/chats/{chat_id}").json()["chat"]["title"] == "Neuer Chat"
    client.post(f"/api/chats/{chat_id}/messages", json={"content": "Wie wird das Wetter morgen?"})
    assert (
        client.get(f"/api/chats/{chat_id}").json()["chat"]["title"]
        == "Wie wird das Wetter morgen?"
    )


def test_chat_content_is_sealed_in_db(client, settings) -> None:
    chat_id = client.post("/api/chats", json={"title": "Streng geheim"}).json()["chat"]["id"]
    client.post(f"/api/chats/{chat_id}/messages", json={"content": "VERTRAULICH-123"})

    connection = sqlite3.connect(str(settings.db_path))
    try:
        title = connection.execute("SELECT title FROM chats WHERE id = ?", (chat_id,)).fetchone()[0]
        content = connection.execute(
            "SELECT content FROM chat_messages WHERE chat_id = ?", (chat_id,)
        ).fetchone()[0]
    finally:
        connection.close()
    assert "Streng geheim" not in title
    assert "VERTRAULICH-123" not in content
    assert title.startswith("{") and content.startswith("{")


def test_attachment_roundtrip_is_sealed(client, settings) -> None:
    chat_id = client.post("/api/chats", json={}).json()["chat"]["id"]
    data = _png_bytes()
    upload = client.post(
        f"/api/chats/{chat_id}/attachments",
        files={"file": ("bild.png", data, "image/png")},
    )
    assert upload.status_code == 201, upload.text
    attachment = upload.json()["attachment"]
    assert attachment["kind"] == "image"
    assert attachment["filename"] == "bild.png"

    download = client.get(f"/api/chats/{chat_id}/attachments/{attachment['id']}")
    assert download.status_code == 200
    assert download.content == data

    stored = Path(settings.data_root) / "chats" / chat_id / f"{attachment['id']}.png"
    assert stored.is_file()
    assert stored.read_bytes()[: len(MAGIC_V2)] == MAGIC_V2  # verschlüsselt abgelegt


def test_image_gate_rejects_non_vision_model(client) -> None:
    """Mock-Modell kann nur Text – Bild-Anhang muss abgelehnt werden."""
    chat_id = client.post("/api/chats", json={}).json()["chat"]["id"]
    data = _png_bytes()
    attachment_id = client.post(
        f"/api/chats/{chat_id}/attachments",
        files={"file": ("bild.png", data, "image/png")},
    ).json()["attachment"]["id"]

    response = client.post(
        f"/api/chats/{chat_id}/messages",
        json={"content": "Was ist das?", "attachments": [attachment_id]},
    )
    assert response.status_code == 400
    assert "Bilder" in response.json()["detail"]


def test_chat_skills_listing(client) -> None:
    data = client.get("/api/chat/skills").json()
    keys = {skill["key"] for skill in data["skills"]}
    assert {"concise", "brainstorm", "review"} <= keys


def test_chat_models_reports_capabilities(client) -> None:
    data = client.get("/api/chat/models").json()
    assert "providers" in data and "capability_labels" in data
    models = [model for provider in data["providers"] for model in provider["models"]]
    assert models
    assert all("capabilities" in model for model in models)


def test_chat_models_only_shows_activated_models(client) -> None:
    """Im Chat sind nur die aktivierten Modelle wählbar (mehrere möglich)."""
    # Ohne Aktivierung: das effektive Modell der Aufgabe ``chat`` (Fallback).
    data = client.get("/api/chat/models").json()
    ids = [model["id"] for provider in data["providers"] for model in provider["models"]]
    assert ids == ["llama3.1:8b"]

    # Mehrere Modelle für den Chat aktivieren -> alle sind wählbar (Reihenfolge).
    response = client.patch(
        "/api/llm/tasks/chat-models",
        json={"models": ["chat-a:7b", "chat-b:3b"]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["chat_models"] == ["chat-a:7b", "chat-b:3b"]
    data = client.get("/api/chat/models").json()
    ids = [model["id"] for provider in data["providers"] for model in provider["models"]]
    assert ids == ["chat-a:7b", "chat-b:3b"]

    # Deaktivieren -> wieder das effektive Modell der Aufgabe ``chat``.
    client.patch("/api/llm/tasks/chat-models", json={"models": []})
    data = client.get("/api/chat/models").json()
    ids = [model["id"] for provider in data["providers"] for model in provider["models"]]
    assert ids == ["llama3.1:8b"]


def test_task_assignment_set_and_clear(client) -> None:
    """Aufgaben-Zuordnung: pro Aufgabe ein Modell setzen und wieder löschen."""
    response = client.patch(
        "/api/llm/tasks",
        json={"task": "translate", "provider": "local", "model": "qwen2.5:7b"},
    )
    assert response.status_code == 200, response.text
    data = client.get("/api/llm/tasks").json()
    assert data["task_model_map"]["translate"]["model"] == "qwen2.5:7b"
    assert data["effective_for_location"]["translate"]["model"] == "qwen2.5:7b"

    # Leeres Modell -> Zuordnung entfernen (Fallback greift).
    response = client.patch(
        "/api/llm/tasks",
        json={"task": "translate", "provider": "local", "model": ""},
    )
    assert response.status_code == 200, response.text
    data = client.get("/api/llm/tasks").json()
    assert "translate" not in data["task_model_map"]
    assert data["effective_for_location"]["translate"]["model"] == "llama3.1:8b"


def test_task_chat_models_roundtrip(client) -> None:
    """GET /api/llm/tasks liefert die aktivierten Chat-Modelle (Reihenfolge)."""
    client.patch("/api/llm/tasks/chat-models", json={"models": ["a:1b", "b:2b"]})
    data = client.get("/api/llm/tasks").json()
    assert data["chat_models"] == ["a:1b", "b:2b"]


def test_chat_page_renders(client) -> None:
    response = client.get("/chat")
    assert response.status_code == 200
    assert "chat-root" in response.text
    assert "page-chat.js" in response.text
    index = client.get("/")
    assert 'href="/chat"' in index.text


def test_catalog_capability_detection() -> None:
    assert "vision" in model_capabilities("ollama", "llava:13b")
    assert "vision" in model_capabilities("openai", "openai/gpt-4o")
    assert model_capabilities("ollama", "llama3.2:3b") == ["text"]
    assert model_capabilities("ollama", "irgendwas", reported=["completion", "vision"]) == [
        "text",
        "vision",
    ]


def _stream_events(client, chat_id: str, content: str) -> list[dict]:
    with client.stream(
        "POST", f"/api/chats/{chat_id}/messages/stream", json={"content": content}
    ) as response:
        assert response.status_code == 200, response.text
        assert response.headers["content-type"].startswith("text/event-stream")
        return [
            json.loads(line[len("data: ") :])
            for line in response.iter_lines()
            if line.startswith("data: ")
        ]


def test_stream_message_yields_events_and_persists_reasoning(client) -> None:
    chat_id = client.post("/api/chats", json={}).json()["chat"]["id"]
    events = _stream_events(client, chat_id, "Hallo")

    types = [event["type"] for event in events]
    assert types[0] == "user"
    assert "thinking" in types
    assert "content" in types
    assert types[-1] == "done"

    detail = client.get(f"/api/chats/{chat_id}").json()
    assert len(detail["messages"]) == 2
    assistant = detail["messages"][-1]
    assert assistant["role"] == "assistant"
    assert assistant["content"]
    assert assistant["reasoning"]  # Denktext bleibt gespeichert (ein-/ausblendbar)


def test_reasoning_is_sealed_in_db(client, settings) -> None:
    chat_id = client.post("/api/chats", json={}).json()["chat"]["id"]
    _stream_events(client, chat_id, "Hallo")

    connection = sqlite3.connect(str(settings.db_path))
    try:
        row = connection.execute(
            "SELECT reasoning FROM chat_messages WHERE role = 'assistant'"
        ).fetchone()
    finally:
        connection.close()
    assert row is not None
    assert "überlege" not in (row[0] or "")
    assert (row[0] or "").startswith("{")


def test_stale_streaming_message_marked_interrupted(client) -> None:
    """Hängende Antwort (z. B. nach Serverneustart) wird als unterbrochen gezeigt."""
    from app import repository as repo
    from app.pipeline.chat_jobs import ChatStream

    ctx = client.app.state.context
    chat_id = client.post("/api/chats", json={}).json()["chat"]["id"]
    repo.add_chat_message(
        ctx.db, chat_id=chat_id, role="assistant", status="streaming"
    )

    messages = client.get(f"/api/chats/{chat_id}").json()["messages"]
    assert len(messages) == 1
    assert messages[-1]["role"] == "assistant"
    assert messages[-1]["status"] == "failed"
    assert "unterbrochen" in messages[-1]["error"].lower()

    # Kein doppelter Eintrag beim erneuten Abruf.
    again = client.get(f"/api/chats/{chat_id}").json()["messages"]
    assert len(again) == 1


def test_running_answer_is_visible_and_followable(client) -> None:
    """Eine laufende Antwort steht in der Chat-Ansicht und ist abonnierbar."""
    from app.pipeline.chat_jobs import ChatStream

    ctx = client.app.state.context
    chat_id = client.post("/api/chats", json={}).json()["chat"]["id"]
    job = ChatStream(
        chat_id=chat_id, message_id="msg-laufend", provider="mock", model="mock"
    )
    job.content = "Teil"
    ctx.chat_jobs._jobs[chat_id] = job  # laufenden Auftrag simulieren

    detail = client.get(f"/api/chats/{chat_id}").json()["messages"]
    assert detail[-1]["id"] == "msg-laufend"
    assert detail[-1]["status"] == "streaming"
    assert detail[-1]["content"] == "Teil"

    # Abonnieren liefert zuerst den aktuellen Stand (snapshot).
    with client.stream("GET", f"/api/chats/{chat_id}/messages/stream") as response:
        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/event-stream")


def test_second_stream_message_is_rejected(client) -> None:
    """Während eine Antwort läuft, wird kein zweiter Auftrag gestartet."""
    from app.pipeline.chat_jobs import ChatStream

    ctx = client.app.state.context
    chat_id = client.post("/api/chats", json={}).json()["chat"]["id"]
    ctx.chat_jobs._jobs[chat_id] = ChatStream(chat_id=chat_id, message_id="msg-laufend")

    response = client.post(
        f"/api/chats/{chat_id}/messages/stream", json={"content": "Nochmal?"}
    )
    assert response.status_code == 409
    assert "läuft" in response.json()["detail"]


