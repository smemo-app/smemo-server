"""Arbeits-Thread der Pipeline: eigener Thread, Event-Loop bleibt bedienbar.

Die Tests sichern die Entkopplung ab: Schwere Verarbeitung darf nicht im
Event-Loop (= Web-UI/API) laufen und nicht alle Kerne belegen.
"""

from __future__ import annotations

import asyncio
import threading
import time
from pathlib import Path

import pytest

from app.config import Settings
from app.engines.stt_faster_whisper import FasterWhisperSTT
from app.pipeline.worker import (
    PipelineWorker,
    allowed_cpus,
    lower_current_thread_priority,
    reserve_cores,
)


def _make_settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "data_dir": tmp_path / "data",
        "models_dir": tmp_path / "models",
        "stt_engine": "mock",
        "diarization_engine": "mock",
        "llm_backend": "mock",
    }
    values.update(overrides)
    return Settings(**values)


# -- Thread-Isolation --------------------------------------------------------
def test_job_runs_in_dedicated_thread() -> None:
    worker = PipelineWorker(name="test-pipeline", low_priority=False)
    try:
        name, ident = asyncio.run(
            worker.run(lambda: (threading.current_thread().name, threading.get_ident()))
        )
    finally:
        worker.shutdown()
    assert name == "test-pipeline"
    assert ident != threading.get_ident()


def test_event_loop_keeps_running_while_job_is_busy() -> None:
    """Während der Verarbeitung muss der Event-Loop weiterlaufen (UI bleibt bedienbar)."""

    def busy(seconds: float) -> None:
        end = time.monotonic() + seconds
        while time.monotonic() < end:  # reine Python-Last
            pass

    worker = PipelineWorker(low_priority=False)

    async def scenario() -> int:
        ticks = 0
        job = asyncio.create_task(worker.run(busy, 0.3))
        while not job.done():
            await asyncio.sleep(0.01)
            ticks += 1
        await job
        return ticks

    try:
        ticks = asyncio.run(scenario())
    finally:
        worker.shutdown()
    assert ticks >= 5, f"Event-Loop war blockiert (nur {ticks} Ticks)"


def test_exception_in_job_is_propagated() -> None:
    worker = PipelineWorker(low_priority=False)

    def boom() -> None:
        raise ValueError("kaputt")

    try:
        with pytest.raises(ValueError, match="kaputt"):
            asyncio.run(worker.run(boom))
    finally:
        worker.shutdown()


def test_jobs_are_serialized() -> None:
    worker = PipelineWorker(low_priority=False)
    state = {"active": 0, "peak": 0}
    lock = threading.Lock()

    def job() -> None:
        with lock:
            state["active"] += 1
            state["peak"] = max(state["peak"], state["active"])
        time.sleep(0.05)
        with lock:
            state["active"] -= 1

    async def scenario() -> None:
        await asyncio.gather(*(worker.run(job) for _ in range(4)))

    try:
        asyncio.run(scenario())
    finally:
        worker.shutdown()
    assert state["peak"] == 1


# -- Drosselung --------------------------------------------------------------
def test_reserve_cores_keeps_cores_free(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.pipeline.worker.allowed_cpus", lambda: [0, 1, 2, 3])
    assert reserve_cores(1) == [0, 1, 2]
    assert reserve_cores(2) == [0, 1]
    assert reserve_cores(0) is None, "ohne Reservierung wird nicht gepinnt"
    assert reserve_cores(4) is None, "es muss mindestens ein Kern übrig bleiben"


def test_allowed_cpus_is_never_empty() -> None:
    cpus = allowed_cpus()
    assert cpus
    assert all(isinstance(cpu, int) for cpu in cpus)


def test_priority_helper_is_best_effort() -> None:
    """Im Arbeits-Thread darf die Prioritäts-Anpassung nicht crashen."""
    worker = PipelineWorker(low_priority=False)
    try:
        result = asyncio.run(worker.run(lower_current_thread_priority))
    finally:
        worker.shutdown()
    assert isinstance(result, bool)


# -- Whisper-Threads ---------------------------------------------------------
def test_whisper_threads_leave_reserved_cores_free(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.engines.stt_faster_whisper.os.cpu_count", lambda: 8)
    settings = _make_settings(tmp_path, pipeline_cpu_cores_reserved=2)
    assert FasterWhisperSTT(settings).cpu_threads() == 6


def test_whisper_threads_can_be_set_explicitly(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.engines.stt_faster_whisper.os.cpu_count", lambda: 8)
    settings = _make_settings(
        tmp_path, pipeline_cpu_cores_reserved=2, whisper_cpu_threads=3
    )
    assert FasterWhisperSTT(settings).cpu_threads() == 3


def test_whisper_threads_never_drop_to_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.engines.stt_faster_whisper.os.cpu_count", lambda: 1)
    settings = _make_settings(tmp_path, pipeline_cpu_cores_reserved=4)
    assert FasterWhisperSTT(settings).cpu_threads() == 1


# -- Verdrahtung --------------------------------------------------------------
def test_app_shares_one_worker(client) -> None:
    context = client.app.state.context
    assert context.runner.worker is context.worker
    assert context.live.worker is context.worker


def test_system_info_reports_worker(client) -> None:
    payload = client.get("/api/system/info").json()
    worker = payload["config"]["pipeline_worker"]
    assert worker["thread"] == "smemo-pipeline"
    assert "cores" in worker
    assert isinstance(payload["config"]["stt_threads"], int)
