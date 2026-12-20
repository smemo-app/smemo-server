"""Tests für die neuen Sprach-Modi (einsprachig/mehrsprachig) und Optimierungen.

Deckt ab: keine Erkennung bei fester Sprache, automatische Einsprach-Erkennung
über die von Whisper mitgelieferte Sprache (``on_language``), den Fallback über
``detect_languages``, den mehrsprachigen Modus mit Sprache je Abschnitt sowie
die 3-Stunden-Obergrenze.
"""

from __future__ import annotations

import app.engines.mock as mock
from app.config import Settings
from app.engines.base import TranscriptSegment


def _transcribe_with_language(code: str, text: str):
    """Fake-STT, die beim automatischen Modus ``on_language`` meldet."""

    def _run(
        self, wav_path, *, language=None, on_segment=None, word_timestamps=False, on_language=None, **_kwargs
    ):
        if not language and on_language is not None:
            on_language(code)
        segment = TranscriptSegment(0.0, 2.0, text)
        if on_segment is not None:
            on_segment(segment)
        return [segment]

    return _run


def _upload(client, wav_bytes, *, language="", language_mode=None, seconds=6.0, title="Sprache"):
    data = {"title": title, "language": language}
    if language_mode is not None:
        data["language_mode"] = language_mode
    response = client.post(
        "/api/sessions",
        files={"file": (f"{title}.wav", wav_bytes(seconds), "audio/wav")},
        data=data,
    )
    assert response.status_code == 201, response.text
    return response.json()["session"]["id"]


def test_defaults_word_threshold_and_multilingual_cap() -> None:
    settings = Settings()
    assert settings.speaker_word_alignment_max_minutes == 30
    assert settings.language_multilingual_max_minutes == 180
    assert settings.multilingual_limit_ms() == 180 * 60_000


def test_fixed_language_skips_detection(client, wav_bytes, wait_for, monkeypatch) -> None:
    def _boom(self, wav_path):
        raise AssertionError("Bei fester Sprache darf keine Audio-Erkennung laufen")

    monkeypatch.setattr(mock.MockSTT, "detect_languages", _boom)
    session_id = _upload(client, wav_bytes, language="en", title="Fest")
    final = wait_for(client, session_id)

    assert final["session"]["status"] == "completed"
    assert final["session"]["language"] == "en"
    assert final["session"]["detected_language"] == "en"
    assert final["session"]["processed_language"] == "en"
    assert final["session"]["language_mode"] == "single"


def test_auto_single_uses_whisper_language(client, wav_bytes, wait_for, monkeypatch) -> None:
    monkeypatch.setattr(
        mock.MockSTT, "transcribe", _transcribe_with_language("fr", "Bonjour tout le monde.")
    )
    session_id = _upload(client, wav_bytes, title="AutoSingle")
    final = wait_for(client, session_id)

    # Erkannte Sprache wird gesetzt wie eine manuelle Auswahl.
    assert final["session"]["language"] == "fr"
    assert final["session"]["detected_language"] == "fr"
    assert final["session"]["processed_language"] == "fr"
    assert final["language_report"]["label"] == "Französisch"


def test_auto_single_falls_back_to_detect_languages(
    client, wav_bytes, wait_for, monkeypatch
) -> None:
    monkeypatch.setattr(
        mock.MockSTT, "transcribe", _transcribe_with_language("", "Ciao a tutti.")
    )
    monkeypatch.setattr(mock.MockSTT, "detect_languages", lambda self, path: {"it": 0.9})
    session_id = _upload(client, wav_bytes, title="Fallback")
    final = wait_for(client, session_id)

    assert final["session"]["language"] == "it"
    assert final["session"]["detected_language"] == "it"


def test_auto_multi_sets_language_per_segment(client, wav_bytes, wait_for) -> None:
    session_id = _upload(client, wav_bytes, language_mode="multi", seconds=12.0, title="Multi")
    final = wait_for(client, session_id)

    assert final["session"]["language_mode"] == "multi"
    # Sprache bleibt im mehrsprachigen Modus automatisch (kein fester Code).
    assert final["session"]["language"] == ""
    assert final["session"]["processed_language_mode"] == "multi"
    assert final["session"]["detected_language"] == "de"
    assert final["segments"]
    assert all(seg["language"] == "de" for seg in final["segments"])


def test_auto_multi_respects_duration_cap(
    client, settings, wav_bytes, wait_for
) -> None:
    settings.language_multilingual_max_minutes = 1
    session_id = _upload(client, wav_bytes, language_mode="multi", seconds=70.0, title="Cap")
    final = wait_for(client, session_id)

    assert final["session"]["status"] == "completed"
    events = client.get(f"/api/sessions/{session_id}/events").json()["events"]
    assert any("Mehrsprachige Erkennung nach 1 min abgebrochen" in event["message"] for event in events)
    # Trotz Abbruch bleibt eine dominante Sprache gesetzt.
    assert final["session"]["detected_language"] == "de"


def test_reprocess_switches_language_mode(client, wav_bytes, wait_for) -> None:
    session_id = _upload(client, wav_bytes, title="Modus", seconds=12.0)
    wait_for(client, session_id)

    multi = client.post(
        f"/api/sessions/{session_id}/reprocess", json={"language_mode": "multi"}
    )
    assert multi.status_code == 202, multi.text
    after = wait_for(client, session_id)
    assert after["session"]["language_mode"] == "multi"
    assert after["session"]["processed_language_mode"] == "multi"
    assert all(seg["language"] == "de" for seg in after["segments"])

    # Zurück auf einsprachig -> erneuter Lauf, Abschnitte ohne Sprach-Feld.
    back = client.post(
        f"/api/sessions/{session_id}/reprocess", json={"language_mode": "single"}
    )
    assert back.status_code == 202, back.text
    final = wait_for(client, session_id)
    assert final["session"]["language_mode"] == "single"
    assert all(seg["language"] == "" for seg in final["segments"])
