"""ComboBox-Auswertung je Aufnahme + KI-Titelvorschlag (Übernehmen/Ablehnen)."""

from __future__ import annotations

import time


def _upload(client, wav_bytes, *, template: str = "", title: str = "Auswertung") -> str:
    data = {"title": title, "language": "de"}
    if template:
        data["analyze_template"] = template
    response = client.post(
        "/api/sessions",
        files={"file": ("analyse.wav", wav_bytes(8.0), "audio/wav")},
        data=data,
    )
    assert response.status_code == 201, response.text
    return response.json()["session"]["id"]


def test_upload_stores_analyze_template(client, wav_bytes, wait_for) -> None:
    session_id = _upload(client, wav_bytes, template="summary")
    detail = wait_for(client, session_id)
    assert detail["session"]["analyze_template"] == "summary"


def test_upload_ignores_invalid_analyze_template(client, wav_bytes, wait_for) -> None:
    session_id = _upload(client, wav_bytes, template="bad key!; drop")
    detail = wait_for(client, session_id)
    assert detail["session"]["analyze_template"] == ""


def test_chosen_template_runs_analysis_automatically(client, wav_bytes, wait_for) -> None:
    session_id = _upload(client, wav_bytes, template="summary")
    wait_for(client, session_id)
    deadline = time.time() + 15.0
    analyses: list = []
    while time.time() < deadline:
        detail = client.get(f"/api/sessions/{session_id}").json()
        analyses = detail.get("analyses") or []
        if analyses:
            break
        time.sleep(0.1)
    assert analyses, "Automatische Auswertung wurde nicht gestartet"
    assert analyses[0]["template_key"] == "summary"


def test_upload_without_template_starts_no_analysis(client, wav_bytes, wait_for) -> None:
    session_id = _upload(client, wav_bytes)
    wait_for(client, session_id)
    time.sleep(0.5)
    detail = client.get(f"/api/sessions/{session_id}").json()
    assert detail["session"]["analyze_template"] == ""
    assert detail.get("analyses") == []


def test_title_suggestion_accept_and_reject(client, wav_bytes, wait_for) -> None:
    from app import repository as repo

    session_id = _upload(client, wav_bytes, title="Meeting")
    wait_for(client, session_id)
    db = client.app.state.context.db

    repo.update_session(db, session_id, suggested_title="Projektplanung Q1")
    detail = client.get(f"/api/sessions/{session_id}").json()
    assert detail["session"]["suggested_title"] == "Projektplanung Q1"

    accepted = client.post(f"/api/sessions/{session_id}/title-suggestion/accept")
    assert accepted.status_code == 200, accepted.text
    body = accepted.json()["session"]
    assert body["title"] == "Projektplanung Q1"
    assert body["suggested_title"] == ""

    repo.update_session(db, session_id, suggested_title="Anderer Titel")
    rejected = client.post(f"/api/sessions/{session_id}/title-suggestion/reject")
    assert rejected.status_code == 200, rejected.text
    body = rejected.json()["session"]
    assert body["suggested_title"] == ""
    assert body["title"] == "Projektplanung Q1"


def test_manual_rename_clears_title_suggestion(client, wav_bytes, wait_for) -> None:
    from app import repository as repo

    session_id = _upload(client, wav_bytes, title="Meeting")
    wait_for(client, session_id)
    db = client.app.state.context.db
    repo.update_session(db, session_id, suggested_title="Vorschlag")

    renamed = client.patch(f"/api/sessions/{session_id}", json={"title": "Eigener Titel"})
    assert renamed.status_code == 200, renamed.text
    body = renamed.json()["session"]
    assert body["title"] == "Eigener Titel"
    assert body["suggested_title"] == ""
