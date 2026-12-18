"""Resumierbare Uploads (Plan 05)."""

from __future__ import annotations


import pytest

PAUSE = {
    "started_at": "2026-12-18T16:00:01.000Z", "ended_at": "2026-12-18T17:00:03.000+01:00",
    "audio_position_ms": 1000, "duration_ms": 2000,
}


@pytest.mark.parametrize("pauses", [None, [PAUSE]])
def test_resumable_upload_chunks_and_finish(client, wav_bytes, wait_for, pauses) -> None:
    data = wav_bytes(1.5)
    payload = {"filename": "rec.wav", "size": len(data), "title": "Resume"}
    if pauses is not None:
        payload["recording_pauses"] = pauses
    created = client.post("/api/uploads", json=payload)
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
    assert finished.json()["recording_pauses"] == (pauses or [])
    assert "recording_pauses" not in finished.json()["session"]
    assert client.post(f"/api/uploads/{upload_id}/finish").status_code == 409
    assert wait_for(client, session_id)["recording_pauses"] == (pauses or [])
    assert "recording_pauses" not in client.get("/api/sessions").json()["sessions"][0]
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


@pytest.mark.parametrize("change", [
    {"duration_ms": -1}, {"audio_position_ms": -1}, {"duration_ms": True},
    {"started_at": "2026-02-31T16:00:00Z"}, {"ended_at": "2026-12-18T16:00:00Z"},
    {"ended_at": "2026-12-18T16:00:05"}, {"started_at": 1733846000},
])
def test_invalid_pause_rejected_before_session_creation(client, change):
    response = client.post("/api/uploads", json={
        "filename": "r.wav", "recording_pauses": [{**PAUSE, **change}],
    })
    assert response.status_code == 422
    assert not client.get("/api/sessions").json()["sessions"]


def test_pause_count_bound(client):
    payload = {"filename": "r.wav", "recording_pauses": [PAUSE] * 1001}
    assert client.post("/api/uploads", json=payload).status_code == 422
    payload["recording_pauses"].pop()
    assert client.post("/api/uploads", json=payload).status_code == 201
