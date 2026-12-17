"""Pytest-Fixtures: temporäre Datenordner, Mock-Engines, TestClient.

Die Suite läuft **ohne** Whisper-/sherpa-Modelle, ohne ffmpeg und ohne Docker –
dadurch ist sie in Sekunden lauffähig und überall reproduzierbar.
"""

from __future__ import annotations

import io
import os
import sys
import time
import wave
from collections.abc import Callable, Iterator
from pathlib import Path

# Tests bleiben unabhängig von einer lokalen config.json.
os.environ["SMEMO_CONFIG_FILE"] = ""
# Keine Logdatei in temporären Datenordnern: unter Windows bliebe die Datei
# sonst offen und pytest könnte das Verzeichnis nicht aufräumen. Einzelne
# Tests setzen ``log_file`` explizit (tests/test_logs.py).
os.environ.setdefault("SMEMO_LOG_FILE", "off")

import numpy as np
import pytest

BACKEND_ROOT = Path(__file__).resolve().parents[1]
if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402


def make_wav_bytes(seconds: float = 6.0, sample_rate: int = 16_000, freq: float = 440.0) -> bytes:
    """Erzeugt ein valides 16-bit-mono-WAV (Sinus) für Upload-/Chunk-Tests."""
    timeline = np.arange(int(seconds * sample_rate), dtype=np.float32) / sample_rate
    samples = (0.2 * np.sin(2 * np.pi * freq * timeline)).astype(np.float32)
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes((samples * 32767).astype("<i2").tobytes())
    return buffer.getvalue()


def make_pcm_chunk(seconds: float = 2.0, sample_rate: int = 16_000, freq: float = 440.0) -> bytes:
    timeline = np.arange(int(seconds * sample_rate), dtype=np.float32) / sample_rate
    samples = (0.2 * np.sin(2 * np.pi * freq * timeline)).astype(np.float32)
    return (samples * 32767).astype("<i2").tobytes()


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data",
        models_dir=tmp_path / "models",
        stt_engine="mock",
        diarization_engine="mock",
        llm_backend="mock",
        api_token="",
        whisper_language="de",
        whisper_download_root=tmp_path / "models" / "whisper",
        diarization_model_dir=tmp_path / "models" / "sherpa",
        auto_analyze_template="",
        mock_pipeline=False,
        max_upload_mb=8,
        max_chunk_mb=4,
        # Altbetrieb (Shared-Token) für die bestehende Suite; die
        # Mehrbenutzer-Tests bringen ihre eigenen Fixtures mit.
        multi_user=False,
        # Ohne Pre-Secret nur mit ausdrücklicher Freigabe (Tests).
        allow_insecure=True,
    )


@pytest.fixture()
def token_settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path / "data-protected",
        models_dir=tmp_path / "models-protected",
        stt_engine="mock",
        diarization_engine="mock",
        llm_backend="mock",
        api_token="test-token-123",
        multi_user=False,
    )


@pytest.fixture()
def client(settings: Settings) -> Iterator[object]:
    from fastapi.testclient import TestClient

    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def protected_client(token_settings: Settings) -> Iterator[object]:
    from fastapi.testclient import TestClient

    app = create_app(token_settings)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def wav_bytes() -> Callable[..., bytes]:
    return make_wav_bytes


@pytest.fixture()
def wait_for() -> Callable[..., dict]:
    """Pollt eine Session, bis sie einen Endstatus erreicht."""

    def _wait(client, session_id: str, timeout: float = 20.0) -> dict:
        deadline = time.time() + timeout
        last: dict = {}
        while time.time() < deadline:
            response = client.get(f"/api/sessions/{session_id}")
            assert response.status_code == 200, response.text
            last = response.json()
            if last["session"]["status"] in {"completed", "failed"}:
                return last
            time.sleep(0.15)
        raise AssertionError(f"Session {session_id} wurde nicht fertig: {last}")

    return _wait
