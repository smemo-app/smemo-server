"""Pipeline-Tests für die Sprach-Erkennung (Mock-Engines, ohne Modelle)."""

from __future__ import annotations

from app.engines.base import TranscriptSegment
from app.engines.mock import MockSTT


def _swiss_segments(
    self, wav_path, *, language=None, on_segment=None, word_timestamps=False, on_language=None, **_kwargs
):
    segments = [
        TranscriptSegment(0.0, 2.0, "Grüezi, mir händ hüt öppis Bsunderes beredet."),
        TranscriptSegment(2.0, 4.0, "Das isch nöd eifach gsi, chunnt scho guet."),
    ]
    if on_segment is not None:
        for segment in segments:
            on_segment(segment)
    return segments


def test_pipeline_detects_swiss_german(client, wav_bytes, wait_for, monkeypatch) -> None:
    monkeypatch.setattr(MockSTT, "detect_languages", lambda self, path: {"de": 0.88})
    monkeypatch.setattr(MockSTT, "transcribe", _swiss_segments)

    response = client.post(
        "/api/sessions",
        files={"file": ("dialekt.wav", wav_bytes(6.0), "audio/wav")},
        data={"title": "Dialekt-Test", "language": ""},
    )
    assert response.status_code == 201, response.text
    session_id = response.json()["session"]["id"]
    final = wait_for(client, session_id)

    assert final["session"]["detected_language"] == "gsw"
    report = final["language_report"]
    assert report["label"] == "Schweizerdeutsch"
    assert report["dialect"]["swiss"] is True
    assert report["languages"][0]["code"] == "de"

    events = client.get(f"/api/sessions/{session_id}/events").json()["events"]
    assert any("Sprache erkannt" in event["message"] for event in events)


def test_pipeline_keeps_english(client, wav_bytes, wait_for, monkeypatch) -> None:
    monkeypatch.setattr(MockSTT, "detect_languages", lambda self, path: {"en": 0.93})
    monkeypatch.setattr(
        MockSTT,
        "transcribe",
        lambda self, wav_path, *, language=None, on_segment=None, word_timestamps=False, on_language=None, **_kwargs: [
            TranscriptSegment(0.0, 3.0, "This is a short english meeting summary."),
        ],
    )

    response = client.post(
        "/api/sessions",
        files={"file": ("english.wav", wav_bytes(4.0), "audio/wav")},
        data={"title": "English", "language": ""},
    )
    session_id = response.json()["session"]["id"]
    final = wait_for(client, session_id)

    assert final["session"]["detected_language"] == "en"
    assert final["language_report"]["label"] == "Englisch"


def test_upload_accepts_swiss_alias(client, wav_bytes, wait_for) -> None:
    response = client.post(
        "/api/sessions",
        files={"file": ("mundart.wav", wav_bytes(3.0), "audio/wav")},
        data={"title": "Mundart", "language": "de-CH"},
    )
    assert response.status_code == 201, response.text
    session_id = response.json()["session"]["id"]
    assert response.json()["session"]["language"] == "gsw"
    wait_for(client, session_id)


def test_reprocess_accepts_language(client, wav_bytes, wait_for) -> None:
    response = client.post(
        "/api/sessions",
        files={"file": ("sprache.wav", wav_bytes(3.0), "audio/wav")},
        data={"title": "Sprache", "language": ""},
    )
    session_id = response.json()["session"]["id"]
    wait_for(client, session_id)

    again = client.post(f"/api/sessions/{session_id}/reprocess", json={"language": "Schweizerdeutsch"})
    assert again.status_code == 202, again.text
    assert again.json()["session"]["language"] == "gsw"
    wait_for(client, session_id)
