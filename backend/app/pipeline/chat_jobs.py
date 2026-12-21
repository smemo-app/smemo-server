"""Chat-Antworten im Hintergrund erzeugen (unabhängig vom Browser-Request).

Warum?
------
Bisher hing die Antwort direkt am HTTP-Request des Browsers: Wechselte der Nutzer
die Seite (oder brach die Verbindung ab), wurde der Server-Stream abgebrochen und
die Antwort ging verloren – man musste erneut fragen.

Dieser Manager entkoppelt Erzeugung und Anzeige:

* Beim Senden startet ein **Hintergrund-Auftrag** die Antwort (weiterhin in der
  zentralen Warteschlange, siehe :mod:`app.pipeline.scheduler`). Der LLM-Aufruf
  läuft weiter, auch wenn der Browser die Seite verlässt.
* Der SSE-Endpunkt *abonniert* den Auftrag nur noch: Er spielt bereits erzeugte
  Ereignisse nach und folgt danach live. Ein Neuladen verliert dadurch nichts.
* Kommt der Nutzer zurück, während noch geantwortet wird, sieht er „denkt nach …“
  (bzw. den bereits erzeugten Teiltext); danach die fertige Antwort.

Es läuft höchstens ein Auftrag je Chat (``start`` wirft sonst ``ChatBusyError``).
Der Auftrag lebt nur im Speicher: Ein Serverneustart bricht ihn ab, hängende
Nachrichten werden beim Start als unterbrochen markiert (siehe ``main.py``).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any

from .. import repository as repo
from .chat import ChatService

logger = logging.getLogger(__name__)


class ChatBusyError(RuntimeError):
    """Für diesen Chat läuft bereits eine Antwort."""


@dataclass(slots=True)
class ChatStream:
    """Ein laufender Chat-Auftrag samt bereits erzeugter Ereignisse."""

    chat_id: str
    message_id: str
    provider: str = ""
    model: str = ""
    content: str = ""
    reasoning: str = ""
    status: str = "running"  # running | done | failed
    error: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)
    condition: asyncio.Condition = field(default_factory=asyncio.Condition)
    task: asyncio.Task[None] | None = None

    @property
    def finished(self) -> bool:
        return self.status != "running"


class ChatJobManager:
    """Verwaltet die laufenden Chat-Aufträge (ein Auftrag je Chat)."""

    def __init__(self, service: ChatService) -> None:
        self._service = service
        self._jobs: dict[str, ChatStream] = {}

    # -- Auftragsverwaltung --------------------------------------------------
    def active(self, chat_id: str) -> ChatStream | None:
        """Laufenden Auftrag des Chats (oder ``None``)."""
        job = self._jobs.get(chat_id)
        return job if job is not None and not job.finished else None

    def start(
        self,
        chat_id: str,
        *,
        content: str,
        provider: str | None = None,
        model: str | None = None,
        attachment_ids: list[str] | None = None,
    ) -> ChatStream:
        """Antwort im Hintergrund starten und den Auftrag zurückgeben."""
        if self.active(chat_id) is not None:
            raise ChatBusyError("In diesem Chat läuft bereits eine Antwort.")
        job = ChatStream(
            chat_id=chat_id,
            message_id=repo.new_id(),
            provider=str(provider or ""),
            model=str(model or ""),
        )
        self._jobs[chat_id] = job
        job.task = asyncio.create_task(
            self._run(
                job,
                content=content,
                provider=provider,
                model=model,
                attachment_ids=attachment_ids,
            )
        )
        return job

    async def _run(
        self,
        job: ChatStream,
        *,
        content: str,
        provider: str | None,
        model: str | None,
        attachment_ids: list[str] | None,
    ) -> None:
        try:
            async for event in self._service.stream_send(
                job.chat_id,
                content=content,
                provider=provider,
                model=model,
                attachment_ids=attachment_ids,
                message_id=job.message_id,
            ):
                await self._publish(job, event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - Fehler an Abonnenten weitergeben
            logger.warning("Chat-Auftrag %s fehlgeschlagen: %s", job.chat_id, exc)
            await self._publish(job, {"type": "error", "error": str(exc), "message": None})
        finally:
            async with job.condition:
                if job.status == "running":
                    job.status = "failed"
                    job.error = job.error or "Antwort abgebrochen."
                    # Kein Abschlussereignis erzeugt (z. B. Abbruch): synthetisch
                    # nachliefern, damit Abonnenten den Fehler sehen.
                    job.events.append(
                        {"type": "error", "error": job.error, "message": None}
                    )
                job.condition.notify_all()
            if self._jobs.get(job.chat_id) is job:
                self._jobs.pop(job.chat_id, None)

    async def _publish(self, job: ChatStream, event: dict[str, Any]) -> None:
        async with job.condition:
            job.events.append(event)
            kind = str(event.get("type") or "")
            if kind == "thinking":
                job.reasoning += str(event.get("delta") or "")
            elif kind == "content":
                job.content += str(event.get("delta") or "")
            elif kind == "done":
                job.status = "done"
            elif kind == "error":
                job.status = "failed"
                job.error = str(event.get("error") or "")
            job.condition.notify_all()

    # -- Abonnieren ----------------------------------------------------------
    async def stream(self, job: ChatStream, *, replay: bool) -> AsyncIterator[dict[str, Any]]:
        """Ereignisse des Auftrags liefern.

        ``replay=True``: von Beginn an (für das Senden über POST). ``replay=False``:
        nur neue Ereignisse (für das erneute Verbinden über GET – der Client hat
        den bisherigen Text bereits per ``/api/chats/{id}``).
        """
        index = 0
        while True:
            async with job.condition:
                if index == 0 and not replay:
                    index = len(job.events)
                while index >= len(job.events) and not job.finished:
                    await job.condition.wait()
                batch = job.events[index:]
                index = len(job.events)
                finished = job.finished
            for event in batch:
                yield event
            if finished and index >= len(job.events):
                return


__all__ = ["ChatBusyError", "ChatJobManager", "ChatStream"]
