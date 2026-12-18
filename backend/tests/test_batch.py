"""Batch-Aktionen und Sammel-ZIP-Export (Plan 04)."""

from __future__ import annotations

import io
import zipfile


def _upload(client, wav_bytes, title: str) -> str:
    response = client.post(
        "/api/sessions",
        files={"file": ("b.wav", wav_bytes(1.5), "audio/wav")},
        data={"title": title},
    )
    assert response.status_code == 201, response.text
    return response.json()["session"]["id"]


def test_export_builds_zip_with_expected_entries(client, wav_bytes, wait_for) -> None:
    ids = [
        _upload(client, wav_bytes, "Zebra"),
        _upload(client, wav_bytes, "Alpha"),
    ]
    for session_id in ids:
        wait_for(client, session_id)

    response = client.post(
        "/api/sessions/export",
        json={"ids": ids, "include_audio": False},
    )
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("application/zip")

    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        names = archive.namelist()
    assert any(name.endswith("/transcript.md") for name in names)
    assert any(name.endswith("/meta.json") for name in names)
    assert sum(name.endswith("transcript.md") for name in names) == 2


def test_batch_delete_removes_sessions(client, wav_bytes, wait_for) -> None:
    session_id = _upload(client, wav_bytes, "Löschkandidat")
    wait_for(client, session_id)

    result = client.post("/api/batch/delete", json={"ids": [session_id]})
    assert result.status_code == 200, result.text
    assert result.json()["deleted"] == [session_id]
    assert client.get(f"/api/sessions/{session_id}").status_code == 404


def test_batch_reprocess_enqueues(client, wav_bytes, wait_for) -> None:
    session_id = _upload(client, wav_bytes, "Neu verarbeiten")
    wait_for(client, session_id)

    result = client.post("/api/batch/reprocess", json={"ids": [session_id]})
    assert result.status_code == 202, result.text
    assert result.json()["started"] == [session_id]
    wait_for(client, session_id)


def test_batch_ignores_unknown_ids(client, wav_bytes, wait_for) -> None:
    session_id = _upload(client, wav_bytes, "Bekannt")
    wait_for(client, session_id)
    result = client.post("/api/batch/delete", json={"ids": ["gibtsnicht", session_id]})
    assert result.status_code == 200
    assert result.json()["deleted"] == [session_id]
