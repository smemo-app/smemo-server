"""CPU/GPU: Fallback der STT-Engine und Hardware-Anzeige im Web."""

from __future__ import annotations

import sys
from pathlib import Path
from types import SimpleNamespace

from fastapi.testclient import TestClient

from app.config import Settings
from app.engines.stt_faster_whisper import FasterWhisperSTT
from app.main import create_app


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "data_dir": tmp_path / "data",
        "models_dir": tmp_path / "models",
        "stt_engine": "mock",
        "diarization_engine": "mock",
        "llm_backend": "mock",
        "api_token": "",
        "multi_user": False,
        "allow_insecure": True,
        "log_file": "off",
    }
    values.update(overrides)
    return Settings(**values)


def test_stt_falls_back_to_cpu_when_cuda_fails(
    tmp_path: Path, monkeypatch
) -> None:
    calls: list[tuple[str, str]] = []

    class FakeModel:
        def __init__(
            self,
            model: str,
            *,
            device: str,
            compute_type: str,
            cpu_threads: int,
            download_root: str,
        ) -> None:
            calls.append((device, compute_type))
            if device == "cuda":
                raise RuntimeError("CUDA driver version is insufficient")

    monkeypatch.setitem(
        sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=FakeModel)
    )
    settings = _settings(
        tmp_path,
        whisper_model="small",
        whisper_device="cuda",
        whisper_compute_type="float16",
    )
    engine = FasterWhisperSTT(settings)

    model = engine._load_model()

    assert model is not None
    assert calls == [("cuda", "float16"), ("cpu", "int8")]
    assert engine.effective_device == "cpu"
    assert engine.effective_compute == "int8"
    assert "Fallback auf CPU" in engine.status().detail


def test_system_info_reports_hardware(tmp_path: Path) -> None:
    settings = _settings(tmp_path)

    with TestClient(create_app(settings)) as client:
        info = client.get("/api/system/info").json()

    config = info["config"]
    assert config["whisper_device"] == "cpu"
    assert config["whisper_compute_type"] == "int8"
    assert "whisper_effective_device" in config
    assert "whisper_effective_compute_type" in config
    assert "cuda_available" in config


def test_settings_page_shows_hardware_hint(tmp_path: Path) -> None:
    settings = _settings(tmp_path)

    with TestClient(create_app(settings)) as client:
        page = client.get("/settings")

    assert page.status_code == 200
    assert 'id="hardware-hint"' in page.text
