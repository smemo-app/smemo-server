"""API-Tests für Sprecher-Varianten (fast/word), Rediarize und Reprocess-Logik."""

from __future__ import annotations

import io
import wave

import numpy as np

import app.engines.mock as mock
from app.engines.base import TranscriptSegment, Word


def _two_tone_wav(seconds: float = 12.0, rate: int = 16_000) -> bytes:
    """WAV mit zwei Tonhöhen (je Hälfte) – Mock-Embeddings unterscheiden sich."""
    half = int(seconds * rate / 2)
    timeline = np.arange(half, dtype=np.float32) / rate
    low = 0.2 * np.sin(2 * np.pi * 440.0 * timeline)
    high = 0.2 * np.sin(2 * np.pi * 880.0 * timeline)
    samples = np.concatenate([low, high]).astype(np.float32)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes((samples * 32767).astype("<i2").tobytes())
    return buffer.getvalue()


def _word_segments(
    self, wav_path, *, language=None, on_segment=None, word_timestamps=False, on_language=None, **_kwargs
):
    """Fake-STT mit Wort-Zeitstempeln über einen Sprecherwechsel (6 s) hinweg."""
    words = [
        (0.0, 2.0, "hallo"),
        (2.0, 5.0, "welt"),
        (6.0, 8.0, "wie"),
        (8.0, 11.0, "geht"),
    ]
    segment = TranscriptSegment(
        0.0,
        11.0,
        "hallo welt wie geht",
        [Word(s, e, t) for s, e, t in words] if word_timestamps else [],
    )
    if on_segment is not None:
        on_segment(segment)
    return [segment]


def _upload(client, wav_bytes, seconds=12.0, title="Variante"):
    response = client.post(
        "/api/sessions",
        files={"file": (f"{title}.wav", wav_bytes(seconds), "audio/wav")},
        data={"title": title, "language": ""},
    )
    assert response.status_code == 201, response.text
    return response.json()["session"]["id"]


def test_word_variant_created_and_switchable(
    client, settings, wav_bytes, wait_for, monkeypatch
) -> None:
    # Ohne Zusammenführen, damit die zwei Stimmen getrennt bleiben (Mock-Embeddings
    # sind sich bei ähnlichem Ton sehr ähnlich).
    settings.speaker_merge_threshold = 1.5
    monkeypatch.setattr(mock.MockSTT, "transcribe", _word_segments)
    session_id = _upload(client, lambda _s: _two_tone_wav())
    final = wait_for(client, session_id)

    assert final["session"]["speaker_mode"] == "word"
    assert final["session"]["active_variant"] == "word"
    assert final["variants"] == ["word"]
    # Wort-genaue Zuordnung trennt am Sprecherwechsel.
    assert {seg["speaker_key"] for seg in final["segments"]} == {"S1", "S2"}

    # Schnelle Variante ohne STT nachrechnen – das alte Ergebnis bleibt erhalten.
    again = client.post(f"/api/sessions/{session_id}/rediarize", json={})
    assert again.status_code == 202, again.text
    after = wait_for(client, session_id)
    assert set(after["variants"]) == {"fast", "word"}
    assert after["session"]["active_variant"] == "fast"

    # Umschalten filtert nur.
    switched = client.patch(f"/api/sessions/{session_id}", json={"active_variant": "word"})
    assert switched.status_code == 200, switched.text
    assert switched.json()["session"]["active_variant"] == "word"

    invalid = client.patch(f"/api/sessions/{session_id}", json={"active_variant": "quatsch"})
    assert invalid.status_code == 422


def test_switch_to_unavailable_variant_rejected(client, wav_bytes, wait_for, monkeypatch) -> None:
    monkeypatch.setattr(mock.MockSTT, "transcribe", _word_segments)
    session_id = _upload(client, wav_bytes)
    wait_for(client, session_id)
    response = client.patch(f"/api/sessions/{session_id}", json={"active_variant": "fast"})
    assert response.status_code == 400


def test_reprocess_speakers_only_skips_stt(client, wav_bytes, wait_for, monkeypatch) -> None:
    session_id = _upload(client, wav_bytes, seconds=6.0, title="OhneSTT")
    wait_for(client, session_id)

    def _boom(self, *args, **kwargs):
        raise AssertionError("STT darf bei reiner Sprecher-Änderung nicht laufen")

    monkeypatch.setattr(mock.MockSTT, "transcribe", _boom)
    response = client.post(f"/api/sessions/{session_id}/reprocess", json={"speakers": 2})
    assert response.status_code == 202, response.text
    after = wait_for(client, session_id)
    assert after["session"]["status"] == "completed"
    assert after["session"]["processed_speaker_count"] == 2


def test_reprocess_language_change_runs_stt(client, wav_bytes, wait_for, monkeypatch) -> None:
    session_id = _upload(client, wav_bytes, seconds=6.0, title="Sprachwechsel")
    wait_for(client, session_id)

    calls = {"count": 0}
    real = mock.MockSTT.transcribe

    def _counting(self, *args, **kwargs):
        calls["count"] += 1
        return real(self, *args, **kwargs)

    monkeypatch.setattr(mock.MockSTT, "transcribe", _counting)
    response = client.post(f"/api/sessions/{session_id}/reprocess", json={"language": "en"})
    assert response.status_code == 202, response.text
    after = wait_for(client, session_id)
    assert calls["count"] >= 1
    assert after["session"]["processed_language"] == "en"


def test_rediarize_requires_transcript(client, wav_bytes) -> None:
    # Session ohne abgeschlossene Verarbeitung: Upload, sofort rediarize.
    response = client.post(
        "/api/sessions",
        files={"file": ("leer.wav", wav_bytes(1.0), "audio/wav")},
        data={"title": "Leer", "language": ""},
    )
    session_id = response.json()["session"]["id"]
    again = client.post(f"/api/sessions/{session_id}/rediarize", json={})
    assert again.status_code in {202, 409}


def test_rediarize_word_alignment_keeps_fast(
    client, settings, wait_for, monkeypatch
) -> None:
    settings.speaker_merge_threshold = 1.5
    # Erstlauf in schnellem Modus (Standard-Mock ohne Wort-Zeitstempel).
    response = client.post(
        "/api/sessions",
        files={"file": ("mixed.wav", _two_tone_wav(), "audio/wav")},
        data={"title": "Wort verbessern", "language": ""},
    )
    session_id = response.json()["session"]["id"]
    first = wait_for(client, session_id)
    assert first["variants"] == ["fast"]
    assert first["session"]["speaker_mode"] == "fast"

    # Verbessert (wort-genau) nachrechnen – jetzt mit Wort-Zeitstempeln.
    monkeypatch.setattr(mock.MockSTT, "transcribe", _word_segments)
    again = client.post(
        f"/api/sessions/{session_id}/rediarize", json={"word_alignment": True}
    )
    assert again.status_code == 202, again.text
    after = wait_for(client, session_id)
    assert set(after["variants"]) == {"fast", "word"}
    assert after["session"]["active_variant"] == "word"
    assert after["session"]["speaker_mode"] == "word"
