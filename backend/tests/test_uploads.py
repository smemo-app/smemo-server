"""Resumierbare Uploads (Plan 05)."""

from __future__ import annotations


def test_resumable_upload_chunks_and_finish(client, wav_bytes, wait_for) -> None:
    data = wav_bytes(1.5)
    created = client.post(
        "/api/uploads",
        json={"filename": "rec.wav", "size": len(data), "title": "Resume"},
    )
    assert created.status_code == 201, created.text
    upload_id = created.json()["upload_id"]
    session_id = created.json()["session_id"]

    half = len(data) // 2
    first = client.put(f"/api/uploads/{upload_id}/chunk", params={"offset": 0}, content=data[:half])
    assert first.status_code == 200, first.text
    assert first.json()["received"] == half

    # Falscher Offset -> Konflikt (Client muss ab bekanntem Offset senden).
    wrong = client.put(f"/api/uploads/{upload_id}/chunk", params={"offset": 1}, content=data[half:])
    assert wrong.status_code == 409

    status = client.get(f"/api/uploads/{upload_id}").json()
    assert status["received"] == half

    second = client.put(
        f"/api/uploads/{upload_id}/chunk", params={"offset": half}, content=data[half:]
    )
    assert second.json()["received"] == len(data)

    finished = client.post(f"/api/uploads/{upload_id}/finish")
    assert finished.status_code == 200, finished.text
    wait_for(client, session_id)
    assert client.get(f"/api/uploads/{upload_id}").json()["status"] == "done"


def test_resumable_upload_rejects_bad_extension(client) -> None:
    response = client.post("/api/uploads", json={"filename": "notiz.txt", "size": 10})
    assert response.status_code == 400


def test_upload_returns_before_decode(client, wav_bytes, wait_for) -> None:
    """Plan 20: Der Upload kehrt sofort zurück; Dekodierung läuft im Hintergrund."""
    response = client.post(
        "/api/sessions",
        files={"file": ("fast.wav", wav_bytes(2.0), "audio/wav")},
        data={"title": "Fast"},
    )
    assert response.status_code == 201, response.text
    session = response.json()["session"]
    assert session["status"] in {"queued", "uploaded"}
    assert session["duration_ms"] == 0

    wait_for(client, session["id"])
    final = client.get(f"/api/sessions/{session['id']}").json()["session"]
    assert final["status"] == "completed"
    assert final["duration_ms"] > 0
