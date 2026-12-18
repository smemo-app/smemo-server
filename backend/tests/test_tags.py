"""Farbige Tags, Favoriten und Notizen (Plan 02)."""

from __future__ import annotations

import sqlite3


def _chat(client, title: str = "Chat") -> str:
    return client.post("/api/chats", json={"title": title}).json()["chat"]["id"]


def test_tag_create_list_and_color(client) -> None:
    created = client.post("/api/tags", json={"label": "Wichtig", "color": "#ff0000"})
    assert created.status_code == 201, created.text
    tag = created.json()["tag"]
    assert tag["label"] == "Wichtig"
    assert tag["color"] == "#ff0000"

    listing = client.get("/api/tags").json()["tags"]
    assert any(item["id"] == tag["id"] for item in listing)

    # Ungültige Farbe fällt auf den Standard zurück.
    other = client.post("/api/tags", json={"label": "Ohne Farbe", "color": "kaputt"}).json()["tag"]
    assert other["color"] == "#5b9dff"


def test_tag_label_is_sealed(client, settings) -> None:
    client.post("/api/tags", json={"label": "GEHEIM-TAG", "color": "#00ff00"})
    connection = sqlite3.connect(str(settings.db_path))
    try:
        rows = connection.execute("SELECT label FROM tags").fetchall()
    finally:
        connection.close()
    assert rows
    assert all("GEHEIM-TAG" not in (row[0] or "") for row in rows)
    assert all(str(row[0]).startswith("{") for row in rows)


def test_chat_tags_filter_and_favorite(client) -> None:
    tag = client.post("/api/tags", json={"label": "Projekt", "color": "#123456"}).json()["tag"]
    chat_id = _chat(client, "Mit Tag")

    set_result = client.put(
        f"/api/chats/{chat_id}/tags",
        json={"tags": [{"label": "Projekt", "color": "#123456"}, {"label": "Ideen", "color": "#654321"}]},
    )
    assert set_result.status_code == 200, set_result.text
    assert {t["label"] for t in set_result.json()["tags"]} == {"Projekt", "Ideen"}

    detail = client.get(f"/api/chats/{chat_id}").json()["chat"]
    assert {t["label"] for t in detail["tags"]} == {"Projekt", "Ideen"}

    # Filter nach Tag-id
    filtered = client.get("/api/chats", params={"tag": tag["id"]}).json()["chats"]
    assert [item["id"] for item in filtered] == [chat_id]

    # Favorit setzen + filtern
    client.patch(f"/api/chats/{chat_id}", json={"favorite": True})
    favs = client.get("/api/chats", params={"favorite": 1}).json()["chats"]
    assert [item["id"] for item in favs] == [chat_id]
    assert favs[0]["favorite"] is True


def test_session_favorite_and_notes(client, wav_bytes, settings) -> None:
    created = client.post(
        "/api/sessions",
        files={"file": ("tag.wav", wav_bytes(1.0), "audio/wav")},
        data={"title": "Mit Notiz"},
    )
    session_id = created.json()["session"]["id"]

    client.patch(f"/api/sessions/{session_id}", json={"favorite": True, "notes": "VERTRAULICH-NOTIZ"})
    detail = client.get(f"/api/sessions/{session_id}").json()
    assert detail["session"]["favorite"] == 1
    assert detail["session"]["notes"] == "VERTRAULICH-NOTIZ"

    favs = client.get("/api/sessions", params={"favorite": 1}).json()["sessions"]
    assert any(item["id"] == session_id for item in favs)

    # Notiz ist in der DB versiegelt.
    connection = sqlite3.connect(str(settings.db_path))
    try:
        raw = connection.execute(
            "SELECT notes FROM sessions WHERE id = ?", (session_id,)
        ).fetchone()[0]
    finally:
        connection.close()
    assert "VERTRAULICH-NOTIZ" not in raw


def test_tags_key_maintenance_runs(client) -> None:
    client.post("/api/tags", json={"label": "Check", "color": "#abcdef"})
    ctx = client.app.state.context
    from app.key_maintenance import KeyMaintenance

    # field_rows() muss über die versiegelte tags-Tabelle laufen (kein KeyError).
    maintenance = KeyMaintenance(
        ctx.settings.data_root,
        ctx.db,
        ctx.keyring,
        ctx.keyring,
        ctx.keys,
        ctx.db.codec,
        ctx.storage.vault,
    )
    tables = {table for table, _column, _pk, _value, _owner in maintenance.field_rows()}
    assert "tags" in tables
