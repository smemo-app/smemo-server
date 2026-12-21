"""Zentrale Prioritäts-Warteschlange (Aging, Pause, Drosselung) und Admin-Queue."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app
from app.pipeline.scheduler import (
    CPU_LANE,
    LLM_LANE,
    KIND_ANALYSIS,
    KIND_TRANSCRIPTION,
    JobScheduler,
    QueueJob,
    clamp_priority,
)


def _settings(tmp_path: Path, **overrides) -> Settings:
    values = dict(
        data_dir=tmp_path / "data",
        models_dir=tmp_path / "models",
        stt_engine="mock",
        diarization_engine="mock",
        llm_backend="mock",
        multi_user=False,
        certs_dir=tmp_path / "certs",
    )
    values.update(overrides)
    return Settings(**values)


@pytest.fixture()
def panel_client(tmp_path: Path):
    with TestClient(create_app(_settings(tmp_path))) as client:
        yield client


# --- Scheduler (Unit) -------------------------------------------------------
def test_clamp_priority() -> None:
    assert clamp_priority(0) == 1
    assert clamp_priority(9) == 3
    assert clamp_priority("2") == 2
    assert clamp_priority("quark") == 2
    assert clamp_priority(None) == 2


def test_priority_before_fifo() -> None:
    """Höhere Priorität überholt eine früher eingereihte niedrigere Aufgabe."""
    order: list[str] = []

    async def scenario() -> None:
        scheduler = JobScheduler(aging_seconds=0)

        async def worker(job: QueueJob) -> None:
            await scheduler.wait_turn(job)
            order.append(job.id)
            scheduler.finish(job)

        low = scheduler.enqueue(
            QueueJob(id="low", kind=KIND_TRANSCRIPTION, lane=CPU_LANE, priority=3)
        )
        high = scheduler.enqueue(
            QueueJob(id="high", kind=KIND_TRANSCRIPTION, lane=CPU_LANE, priority=1)
        )
        await asyncio.gather(
            asyncio.create_task(worker(low)), asyncio.create_task(worker(high))
        )

    asyncio.run(scenario())
    assert order == ["high", "low"]


def test_aging_promotes_starved_job() -> None:
    scheduler = JobScheduler(aging_seconds=60.0)
    job = QueueJob(id="j", kind=KIND_TRANSCRIPTION, lane=CPU_LANE, priority=3)
    job.created_at -= 130.0  # zwei Aging-Stufen
    # 3 -> 1 (nach unten begrenzt), verhindert Starvation.
    assert scheduler._effective_priority(job) == 1


def test_pause_blocks_start_until_resume() -> None:
    async def scenario() -> None:
        scheduler = JobScheduler(aging_seconds=0)
        scheduler.pause()
        job = scheduler.enqueue(QueueJob(id="j", kind=KIND_TRANSCRIPTION, lane=CPU_LANE))
        task = asyncio.create_task(scheduler.wait_turn(job))
        await asyncio.sleep(0.05)
        assert not task.done()
        scheduler.resume()
        await asyncio.wait_for(task, timeout=1.0)
        scheduler.finish(job)

    asyncio.run(scenario())


def test_move_swaps_order_within_priority() -> None:
    scheduler = JobScheduler(aging_seconds=0)
    a = scheduler.enqueue(QueueJob(id="a", kind=KIND_TRANSCRIPTION, lane=CPU_LANE, priority=2))
    b = scheduler.enqueue(QueueJob(id="b", kind=KIND_TRANSCRIPTION, lane=CPU_LANE, priority=2))
    ids = [item["id"] for item in scheduler.snapshot() if item["lane"] == CPU_LANE]
    assert ids == ["a", "b"]
    assert scheduler.move(b, -1) is True
    ids = [item["id"] for item in scheduler.snapshot() if item["lane"] == CPU_LANE]
    assert ids == ["b", "a"]
    # Am Rand der Stufe passiert nichts.
    assert scheduler.move(a, 1) is False


def test_throttles_cpu_while_llm_runs() -> None:
    seen: list[bool] = []

    async def scenario() -> None:
        scheduler = JobScheduler(aging_seconds=0, on_throttle=seen.append)
        release = {"cpu": asyncio.Event(), "llm": asyncio.Event()}

        async def worker(job: QueueJob) -> None:
            await scheduler.wait_turn(job)
            await release[job.lane].wait()
            scheduler.finish(job)

        cpu = scheduler.enqueue(QueueJob(id="c", kind=KIND_TRANSCRIPTION, lane=CPU_LANE))
        cpu_task = asyncio.create_task(worker(cpu))
        await asyncio.sleep(0.02)
        assert seen == []

        llm = scheduler.enqueue(QueueJob(id="l", kind=KIND_ANALYSIS, lane=LLM_LANE))
        llm_task = asyncio.create_task(worker(llm))
        await asyncio.sleep(0.02)
        assert seen == [True]

        release["llm"].set()
        await asyncio.wait_for(llm_task, timeout=1.0)
        await asyncio.sleep(0.02)
        assert seen == [True, False]

        release["cpu"].set()
        await asyncio.wait_for(cpu_task, timeout=1.0)

    asyncio.run(scenario())


# --- Admin-Queue (API) ------------------------------------------------------
def _session(client: TestClient, title: str, status: str = "queued") -> dict:
    from app import repository as repo

    ctx = client.app.state.context
    return repo.create_session(ctx.db, title=title, status=status, source="upload")


def test_queue_lists_waiting_analysis(panel_client: TestClient) -> None:
    """KI-Auswertungen erscheinen als eigener Typ in der Warteschlange."""
    from app import repository as repo

    ctx = panel_client.app.state.context
    session = _session(panel_client, "Mit Auswertung", status="completed")
    analysis = repo.create_analysis(
        ctx.db,
        session_id=session["id"],
        template_key="summary",
        title="Zusammenfassung",
        model="mock",
        status="queued",
        priority=1,
    )
    data = panel_client.get("/api/system/queue").json()
    entry = next((item for item in data["queue"] if item["id"] == analysis["id"]), None)
    assert entry is not None, data
    assert entry["kind"] == "analysis"
    assert entry["waiting"] is True
    assert entry["title"] == "Mit Auswertung"
    assert entry["priority"] == 1
    assert "scheduler" in data


def test_queue_session_has_priority(panel_client: TestClient) -> None:
    session = _session(panel_client, "Wartend")
    entry = next(
        item
        for item in panel_client.get("/api/system/queue").json()["queue"]
        if item["id"] == session["id"]
    )
    assert entry["kind"] == "session"
    assert entry["priority"] == 2
    assert entry["effective_priority"] == 2


def test_queue_priority_endpoint_persists(panel_client: TestClient) -> None:
    from app import repository as repo

    session = _session(panel_client, "Umpriorisieren")
    ctx = panel_client.app.state.context
    response = panel_client.post(
        f"/api/system/queue/session/{session['id']}/priority", json={"priority": 1}
    )
    assert response.status_code == 200, response.text
    assert response.json()["priority"] == 1
    assert int(repo.get_session(ctx.db, session["id"])["priority"]) == 1

    invalid = panel_client.post(
        f"/api/system/queue/session/{session['id']}/priority", json={"priority": 9}
    )
    assert invalid.status_code == 422


def test_queue_priority_updates_analysis(panel_client: TestClient) -> None:
    from app import repository as repo

    ctx = panel_client.app.state.context
    session = _session(panel_client, "Auswertung", status="completed")
    analysis = repo.create_analysis(
        ctx.db, session_id=session["id"], template_key="summary", title="T", model="mock"
    )
    response = panel_client.post(
        f"/api/system/queue/analysis/{analysis['id']}/priority", json={"priority": 3}
    )
    assert response.status_code == 200, response.text
    assert int(repo.get_analysis(ctx.db, analysis["id"])["priority"]) == 3


def test_queue_pause_and_resume(panel_client: TestClient) -> None:
    paused = panel_client.post("/api/system/queue/pause")
    assert paused.status_code == 202, paused.text
    assert panel_client.get("/api/system/queue").json()["scheduler"]["paused"] is True

    resumed = panel_client.post("/api/system/queue/resume")
    assert resumed.status_code == 202, resumed.text
    assert panel_client.get("/api/system/queue").json()["scheduler"]["paused"] is False


def test_queue_move_rejects_unscheduled_job(panel_client: TestClient) -> None:
    session = _session(panel_client, "Nicht eingeplant")
    response = panel_client.post(
        f"/api/system/queue/session/{session['id']}/move", json={"delta": -1}
    )
    assert response.status_code == 409, response.text


def test_queue_analysis_cancel_and_delete(panel_client: TestClient) -> None:
    from app import repository as repo

    ctx = panel_client.app.state.context
    session = _session(panel_client, "Abbrechen", status="completed")
    analysis = repo.create_analysis(
        ctx.db, session_id=session["id"], template_key="summary", title="T", model="mock"
    )
    cancelled = panel_client.post(f"/api/system/queue/analysis/{analysis['id']}/cancel")
    assert cancelled.status_code == 202, cancelled.text
    assert repo.get_analysis(ctx.db, analysis["id"])["status"] == "failed"

    removed = panel_client.delete(f"/api/system/queue/analysis/{analysis['id']}")
    assert removed.status_code == 204, removed.text
    assert repo.get_analysis(ctx.db, analysis["id"]) is None


def test_settings_patch_updates_queue_aging(panel_client: TestClient) -> None:
    """Aging-Sekunden wirken sofort im laufenden Scheduler."""
    ctx = panel_client.app.state.context
    response = panel_client.patch("/api/settings", json={"queue_aging_seconds": 42})
    assert response.status_code == 200, response.text
    assert "queue_aging_seconds" in response.json()["changed"]
    assert ctx.scheduler.aging_seconds == 42.0
