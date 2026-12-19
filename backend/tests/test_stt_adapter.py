"""Regressionstests für den faster-whisper-Adapter (ohne Modell/Installation).

Hintergrund: faster-whisper 1.2.x übergibt bei **Dateipfaden** den inzwischen
entfernten PyAV-Parameter ``metadata_errors`` (TypeError). Smemo übergibt daher
numpy-Arrays – diese Tests sichern das ab.
"""

from __future__ import annotations

import sys
import types

import numpy as np
import pytest

from app.config import Settings
from app.engines.base import EngineError
from app.engines.stt_faster_whisper import FasterWhisperSTT


class _FakeSegment:
    def __init__(self, start: float, end: float, text: str) -> None:
        self.start = start
        self.end = end
        self.text = text


class _RecordingModel:
    def __init__(self) -> None:
        self.calls: list[dict] = []

    def transcribe(self, audio, **kwargs):
        self.calls.append({"audio": audio, "kwargs": kwargs})
        return iter([_FakeSegment(0.0, 1.5, "  Hallo Welt  "), _FakeSegment(1.5, 2.0, "   ")]), {
            "language": "de"
        }


@pytest.fixture()
def settings(tmp_path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        models_dir=tmp_path / "models",
        stt_engine="faster_whisper",
        whisper_language="de",
        whisper_download_root=tmp_path / "models" / "whisper",
    )


@pytest.fixture()
def fake_faster_whisper(monkeypatch) -> types.ModuleType:
    module = types.ModuleType("faster_whisper")

    class WhisperModel:  # noqa: D401 - nur Platzhalter für den Import
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.args = args
            self.kwargs = kwargs

    module.WhisperModel = WhisperModel  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    return module


def test_transcribe_passes_numpy_array(settings, wav_bytes, tmp_path, fake_faster_whisper) -> None:
    wav = tmp_path / "aufnahme.wav"
    wav.write_bytes(wav_bytes(2.0))

    engine = FasterWhisperSTT(settings)
    model = _RecordingModel()
    engine._model = model  # Modell-Laden überspringen

    collected = []
    segments = engine.transcribe(wav, on_segment=collected.append)

    assert len(model.calls) == 1
    call = model.calls[0]
    audio = call["audio"]
    assert isinstance(audio, np.ndarray), "Es muss ein numpy-Array übergeben werden (PyAV-frei)"
    assert audio.dtype == np.float32
    assert audio.ndim == 1
    assert audio.size == pytest.approx(2.0 * 16_000, abs=64)
    assert call["kwargs"]["language"] == "de"
    assert call["kwargs"]["vad_filter"] is True

    # Leere Segmente werden gefiltert.
    assert len(segments) == 1
    assert segments[0].text == "Hallo Welt"
    assert collected[0].text == "Hallo Welt"


def test_transcribe_explains_typeerror(settings, wav_bytes, tmp_path, fake_faster_whisper) -> None:
    class BrokenModel:
        def transcribe(self, *args: object, **kwargs: object):
            raise TypeError("open() got an unexpected keyword argument 'metadata_errors'")

    wav = tmp_path / "broken.wav"
    wav.write_bytes(wav_bytes(1.0))

    engine = FasterWhisperSTT(settings)
    engine._model = BrokenModel()

    with pytest.raises(EngineError) as excinfo:
        engine.transcribe(wav)
    message = str(excinfo.value)
    assert "faster-whisper" in message
    assert "1.0,<1.3" in message


def test_transcribe_rejects_empty_audio(settings, tmp_path, fake_faster_whisper) -> None:
    import wave

    empty = tmp_path / "empty.wav"
    with wave.open(str(empty), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16_000)
        handle.writeframes(b"")

    engine = FasterWhisperSTT(settings)
    engine._model = _RecordingModel()

    with pytest.raises(EngineError):
        engine.transcribe(empty)


def test_transcribe_reports_detected_language(
    tmp_path, wav_bytes, fake_faster_whisper
) -> None:
    settings = Settings(
        data_dir=tmp_path / "data",
        models_dir=tmp_path / "models",
        stt_engine="faster_whisper",
        whisper_language="",
        whisper_download_root=tmp_path / "models" / "whisper",
    )
    wav = tmp_path / "auto.wav"
    wav.write_bytes(wav_bytes(2.0))
    engine = FasterWhisperSTT(settings)
    engine._model = _RecordingModel()

    codes: list[str] = []
    engine.transcribe(wav, on_language=codes.append)
    assert codes == ["de"]


class _LanguageModel:
    """Fake-Modell mit ``detect_language`` (Rückgabeform wie faster-whisper)."""

    def detect_language(self, audio=None, **kwargs):
        return ("fr", 0.9, {"fr": 0.9, "en": 0.1})


def test_detect_language_on_audio_slice(tmp_path, fake_faster_whisper) -> None:
    settings = Settings(
        data_dir=tmp_path / "data",
        models_dir=tmp_path / "models",
        stt_engine="faster_whisper",
        whisper_download_root=tmp_path / "models" / "whisper",
    )
    engine = FasterWhisperSTT(settings)
    engine._model = _LanguageModel()

    code = engine.detect_language(np.zeros(16_000, dtype=np.float32), 16_000)
    assert code == "fr"
