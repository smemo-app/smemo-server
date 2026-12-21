"""Hintergrund-Aufträge für Chat-Antworten (Seitenwechsel überleben).

Die Antwort läuft serverseitig weiter, auch wenn der Client den Stream nicht
(mehr) liest; beim Zurückkommen wird der bisherige Text bzw. das Ergebnis geliefert.
"""

from __future__ import annotations

import asyncio

import pytest

from app.pipeline.chat_jobs import ChatBusyError, ChatJobManager


class FakeService:
    """Ersetzt ``ChatService``: liefert ein bekanntes Ereignis-Muster."""

    def __init__(self, *, delay: float = 0.0, fail: Exception | None = None) -> None:
        self.delay = delay
        self.fail = fail
        self.calls: list[tuple[str, str]] = []

    async def stream_send(
        self,
        chat_id: str,
        *,
        content: str,
        provider: str | None,
        model: str | None,
        attachment_ids: list[str] | None,
        message_id: str | None = None,
    ):
        self.calls.append((chat_id, str(message_id)))
        yield {"type": "user", "message": {"id": "u1", "role": "user", "content": content}}
        await asyncio.sleep(self.delay)
        if self.fail is not None:
            raise self.fail
        yield {"type": "thinking", "delta": "denk "}
        yield {"type": "content", "delta": "Hallo "}
        yield {"type": "content", "delta": "Welt"}
        yield {
            "type": "done",
            "chat": {"id": chat_id},
            "message": {"id": message_id, "role": "assistant", "content": "Hallo Welt"},
            "sources": [],
        }


async def _wait_events(job, count: int, timeout: float = 2.0) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while len(job.events) < count:
        if asyncio.get_running_loop().time() > deadline:
            raise AssertionError(f"zu wenige Ereignisse: {len(job.events)}")
        await asyncio.sleep(0.005)


def test_answer_runs_without_subscriber() -> None:
    """Ohne Leser läuft der Auftrag weiter und wird abgeschlossen."""

    async def scenario() -> None:
        service = FakeService()
        manager = ChatJobManager(service)
        job = manager.start("chat-1", content="Hi")
        # Niemand liest den Strom – der Auftrag muss trotzdem fertig werden.
        await job.task
        assert service.calls == [("chat-1", job.message_id)]
        assert job.status == "done"
        assert job.content == "Hallo Welt"
        assert job.reasoning == "denk "
        assert manager.active("chat-1") is None

    asyncio.run(scenario())


def test_replay_yields_all_events() -> None:
    """Ein späterer Leser bekommt den vollen Verlauf nachgespielt."""

    async def scenario() -> None:
        manager = ChatJobManager(FakeService())
        job = manager.start("chat-1", content="Hi")
        events = [event async for event in manager.stream(job, replay=True)]
        assert [event["type"] for event in events] == [
            "user",
            "thinking",
            "content",
            "content",
            "done",
        ]
        assert job.content == "Hallo Welt"

    asyncio.run(scenario())


def test_replay_false_only_new_events() -> None:
    """Beim erneuten Verbinden werden nur neue Ereignisse geliefert."""

    async def scenario() -> None:
        manager = ChatJobManager(FakeService(delay=0.05))
        job = manager.start("chat-1", content="Hi")
        await _wait_events(job, 1)  # die Nutzernachricht ist bereits da
        events = [event async for event in manager.stream(job, replay=False)]
        types = [event["type"] for event in events]
        assert "user" not in types
        assert "done" in types

    asyncio.run(scenario())


def test_busy_chat_rejects_second_start() -> None:
    async def scenario() -> None:
        manager = ChatJobManager(FakeService(delay=0.05))
        manager.start("chat-1", content="Hi")
        with pytest.raises(ChatBusyError):
            manager.start("chat-1", content="Nochmal")
        await manager._jobs["chat-1"].task  # aufräumen

    asyncio.run(scenario())


def test_service_error_becomes_error_event() -> None:
    async def scenario() -> None:
        manager = ChatJobManager(FakeService(fail=RuntimeError("kaputt")))
        job = manager.start("chat-1", content="Hi")
        events = [event async for event in manager.stream(job, replay=True)]
        assert events[-1]["type"] == "error"
        assert "kaputt" in events[-1]["error"]
        assert job.status == "failed"

    asyncio.run(scenario())


def test_cancelled_job_emits_error_event() -> None:
    """Ein abgebrochener Auftrag (z. B. Server-Shutdown) meldet einen Fehler."""

    async def scenario() -> None:
        manager = ChatJobManager(FakeService(delay=5.0))
        job = manager.start("chat-1", content="Hi")
        await _wait_events(job, 1)
        job.task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job.task
        assert job.status == "failed"
        assert job.events[-1]["type"] == "error"
        assert manager.active("chat-1") is None

    asyncio.run(scenario())

