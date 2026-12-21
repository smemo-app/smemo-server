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
        "multi_user": False,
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


def test_cuda_compute_types_reports_gpu_support(monkeypatch) -> None:
    """``cuda_compute_types`` spiegelt die GPU-Unterstützung von CTranslate2."""
    from app import stt

    monkeypatch.setitem(
        sys.modules,
        "ctranslate2",
        SimpleNamespace(get_supported_compute_types=lambda device: {"float16", "int8"}),
    )
    assert stt.cuda_compute_types() == ("float16", "int8")
    assert stt.cuda_usable() is True


def test_cuda_compute_types_empty_without_libraries(monkeypatch) -> None:
    """Fehlende cuBLAS/cuDNN -> keine GPU-Rechenarten (Whisper fällt auf CPU)."""
    from app import stt

    class Broken:
        @staticmethod
        def get_supported_compute_types(device: str) -> set[str]:
            raise RuntimeError("libcudnn.so.9: cannot open shared object file")

    monkeypatch.setitem(sys.modules, "ctranslate2", Broken)
    assert stt.cuda_compute_types() == ()
    assert stt.cuda_usable() is False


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
    # Nutzbarkeit getrennt von „Treiber sieht GPU“ + Fallback-Grund.
    assert "cuda_usable" in config
    assert isinstance(config["cuda_compute_types"], list)
    assert "whisper_fallback_reason" in config


def test_settings_page_shows_hardware_hint(tmp_path: Path) -> None:
    settings = _settings(tmp_path)

    with TestClient(create_app(settings)) as client:
        page = client.get("/settings")

    assert page.status_code == 200
    assert 'id="hardware-hint"' in page.text


def test_settings_page_shows_hardware_recommendations(tmp_path: Path) -> None:
    """Hardware-/Modell-Empfehlungen stehen in den Einstellungen."""
    settings = _settings(tmp_path)

    with TestClient(create_app(settings)) as client:
        page = client.get("/settings")

    assert page.status_code == 200
    assert 'id="hw-rec"' in page.text
    assert 'id="task-assign"' in page.text
    # Die Empfehlungen stehen unterhalb der Aufgaben-Zuordnung.
    assert page.text.index('id="task-assign"') < page.text.index('id="hw-rec"')


def test_settings_hardware_rec_marks_missing_models(tmp_path: Path) -> None:
    """Empfehlungen: rote Markierung fehlender Modelle + Hinweistext verdrahtet."""
    from app.i18n import TRANSLATIONS

    de = TRANSLATIONS["de"]
    en = TRANSLATIONS["en"]
    assert set(de) == set(en)
    for key in (
        "settings.hardware_rec.legend",
        "settings.hardware_rec.not_installed",
        "settings.hardware_rec.missing",
        "settings.hardware_rec.missing_short",
    ):
        assert key in de and key in en

    settings = _settings(tmp_path)
    with TestClient(create_app(settings)) as client:
        css = client.get("/static/app.css")
        js = client.get("/static/page-settings.js")

    assert css.status_code == 200
    assert ".hw-card code.hw-missing" in css.text
    assert ".hw-status.warn" in css.text
    assert js.status_code == 200
    # Rot-Markierung + Hinweistext sind im Frontend verdrahtet.
    assert "hw-missing" in js.text
    assert "settings.hardware_rec.missing" in js.text
    assert "missingModelsForTier" in js.text


def test_dashboard_page_shows_hardware_panel(tmp_path: Path) -> None:
    settings = _settings(tmp_path)

    with TestClient(create_app(settings)) as client:
        page = client.get("/dashboard")

    assert page.status_code == 200
    assert 'id="dash-hardware"' in page.text
    # Die Modell-Empfehlungen sind jetzt in den Einstellungen, nicht im Dashboard.
    assert 'id="dash-hardware-rec"' not in page.text


def test_system_gpu_endpoint_reports_gpu_and_transcription(tmp_path: Path) -> None:
    settings = _settings(tmp_path)

    with TestClient(create_app(settings)) as client:
        data = client.get("/api/system/gpu").json()

    assert "gpu" in data and "transcription" in data
    # Ohne GPU im Testlauf: sauber „nicht verfügbar“ statt Fehler.
    assert data["gpu"]["available"] is False
    transcription = data["transcription"]
    assert transcription["effective_device"] == "cpu"
    assert "cuda_usable" in transcription
    assert "fallback_reason" in transcription


def test_dashboard_includes_gpu_and_transcription(tmp_path: Path) -> None:
    settings = _settings(tmp_path)

    with TestClient(create_app(settings)) as client:
        data = client.get("/api/dashboard").json()

    assert "gpu" in data
    assert "transcription" in data
    assert data["transcription"]["engine"] == "mock"


def test_gpu_stats_without_gpu(monkeypatch) -> None:
    from app import gpu

    monkeypatch.setattr(gpu, "_load_nvml", lambda: None)
    monkeypatch.setattr(gpu.shutil, "which", lambda name: None)

    stats = gpu.gpu_stats()

    assert stats["available"] is False
    assert stats["utilization_percent"] is None


def test_gpu_stats_uses_nvml(monkeypatch) -> None:
    from app import gpu

    class FakeMemory:
        used = 3 * 1024 * 1024 * 1024
        total = 12 * 1024 * 1024 * 1024

    class FakeUtilization:
        gpu = 42

    class FakeNvml:
        NVML_TEMPERATURE_GPU = 0

        @staticmethod
        def nvmlDeviceGetCount() -> int:
            return 1

        @staticmethod
        def nvmlDeviceGetHandleByIndex(index: int) -> object:
            return object()

        @staticmethod
        def nvmlDeviceGetName(handle: object) -> str:
            return "NVIDIA Test"

        @staticmethod
        def nvmlDeviceGetUtilizationRates(handle: object) -> FakeUtilization:
            return FakeUtilization()

        @staticmethod
        def nvmlDeviceGetMemoryInfo(handle: object) -> FakeMemory:
            return FakeMemory()

        @staticmethod
        def nvmlDeviceGetTemperature(handle: object, kind: int) -> int:
            return 61

    monkeypatch.setattr(gpu, "_load_nvml", lambda: FakeNvml)

    stats = gpu.gpu_stats()

    assert stats["available"] is True
    assert stats["source"] == "nvml"
    assert stats["name"] == "NVIDIA Test"
    assert stats["utilization_percent"] == 42
    assert stats["memory_used_mb"] == 3072
    assert stats["memory_total_mb"] == 12288
    assert stats["temperature_c"] == 61


def test_hardware_classify_tiers() -> None:
    from app.hardware import classify

    assert classify(4, 0) == "low"
    assert classify(8, 0) == "low"
    assert classify(16, 0) == "medium"
    assert classify(0, 8) == "medium"
    assert classify(32, 0) == "high"
    assert classify(0, 12) == "high"


def test_hardware_report_shape() -> None:
    from app.hardware import TIERS, hardware_report

    report = hardware_report()
    assert report["hardware"]["tier"] in TIERS
    assert set(report["tiers"].keys()) == set(TIERS)
    for tier in TIERS:
        assert report["tiers"][tier]["tasks"]["router_eval"]
        assert report["tiers"][tier]["embedding"]
    assert report["recommended"]["tier"] == report["hardware"]["tier"]


def test_system_hardware_endpoint(tmp_path: Path) -> None:
    settings = _settings(tmp_path)

    with TestClient(create_app(settings)) as client:
        data = client.get("/api/system/hardware").json()

    assert "hardware" in data and "recommended" in data
    assert data["hardware"]["tier"] in ("low", "medium", "high")


def test_dashboard_includes_task_models_and_hardware(tmp_path: Path) -> None:
    settings = _settings(tmp_path)

    with TestClient(create_app(settings)) as client:
        data = client.get("/api/dashboard").json()

    assert "task_models" in data
    assert "hardware" in data
    assert data["hardware"]["hardware"]["tier"] in ("low", "medium", "high")


def test_apply_recommendation_sets_tasks(tmp_path: Path) -> None:
    settings = _settings(tmp_path)

    with TestClient(create_app(settings)) as client:
        response = client.post(
            "/api/llm/tasks/apply-recommendation", json={"tier": "medium"}
        )
        assert response.status_code == 200
        applied = response.json()["applied"]
        assert applied["protocol"] == "llama3.1:8b"
        # Danach sind die Aufgaben dem Modell zugeordnet.
        by_model = client.get("/api/llm/tasks/by-model").json()["by_model"]
        assert "protocol" in by_model.get("llama3.1:8b", [])


def test_gpu_stats_falls_back_to_nvidia_smi(monkeypatch) -> None:
    from app import gpu

    class Result:
        returncode = 0
        stdout = "NVIDIA RTX 3060, 37, 2048, 12288, 55\n"
        stderr = ""

    monkeypatch.setattr(gpu, "_load_nvml", lambda: None)
    monkeypatch.setattr(gpu.shutil, "which", lambda name: "/usr/bin/nvidia-smi")
    monkeypatch.setattr(gpu.subprocess, "run", lambda *args, **kwargs: Result())

    stats = gpu.gpu_stats()

    assert stats["available"] is True
    assert stats["source"] == "nvidia-smi"
    assert stats["name"] == "NVIDIA RTX 3060"
    assert stats["utilization_percent"] == 37
    assert stats["memory_used_mb"] == 2048
    assert stats["memory_total_mb"] == 12288
    assert stats["temperature_c"] == 55


def test_stt_recommendation_by_tier_and_device() -> None:
    """Empfohlenes Whisper-Modell hängt von Stufe und nutzbarer GPU ab."""
    from app.hardware import HardwareInfo, stt_recommendation

    low = HardwareInfo(
        platform="Linux", cpu_cores=4, ram_gb=8.0, gpu_name="", vram_gb=0.0, tier="low"
    )
    high = HardwareInfo(
        platform="Linux", cpu_cores=16, ram_gb=64.0, gpu_name="NVIDIA", vram_gb=24.0, tier="high"
    )

    assert stt_recommendation(low, cuda=False)["model"] == "base"
    assert stt_recommendation(low, cuda=True)["model"] == "small"
    assert stt_recommendation(high, cuda=False)["model"] == "medium"
    assert stt_recommendation(high, cuda=True)["model"] == "large-v3"
    assert stt_recommendation(high, cuda=True)["device"] == "cuda"
    assert stt_recommendation(high, cuda=False)["device"] == "cpu"


def test_hardware_report_includes_stt_recommendation() -> None:
    """Der Hardware-Bericht enthält die STT-Empfehlung (gesamt und je Stufe)."""
    from app.hardware import TIERS, hardware_report

    for cuda in (True, False):
        report = hardware_report(cuda=cuda)
        assert report["stt"]["model"] in (
            "tiny",
            "base",
            "small",
            "medium",
            "large-v3",
        )
        assert report["stt"]["device"] == ("cuda" if cuda else "cpu")
        for tier in TIERS:
            assert report["tiers"][tier]["stt_model"]
