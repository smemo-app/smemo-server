"""Zentrale Prioritäts-Warteschlange für schwere und LLM-Aufgaben.

Warum?
------
Bisher serialisierte ein ``asyncio.Lock`` im Runner nur die Transkriptionen, und
KI-Auswertungen/Chat liefen als freie Nebenläufigkeit – in der Admin-Ansicht
unsichtbar. Diese Warteschlange bündelt alle schweren Aufträge an *einem* Ort:

* **Zwei Spuren (Lanes):** ``cpu`` (Transkription, sprecher-neu-berechnen) und
  ``llm`` (KI-Auswertung, Chat). Innerhalb einer Spur läuft genau ein Auftrag;
  die Spuren laufen parallel.
* **Priorität 1–3** (``1`` hoch … ``3`` niedrig, Standard ``2``): interaktive
  Aufträge (KI-Auswertung, Chat) stehen auf ``1`` und überholen wartende
  Transkriptionen.
* **Aging (Best Practice):** Je länger ein Auftrag wartet, desto besser wird
  seine *effektive* Priorität – verhindert Starvation niedrig priorisierter
  Aufträge. Nach ``aging_seconds`` steigt die Priorität um eine Stufe.
* **Drosseln statt Abbrechen:** Läuft eine CPU-Aufgabe, während eine
  LLM-Aufgabe aktiv ist, wird die CPU-Aufgabe gedrosselt (``on_throttle``) –
  sie wird **nicht** abgebrochen.
* **Admin:** Reihenfolge (``move``), Priorität (``set_priority``) und Pause
  (``pause``/``resume``) sind zur Laufzeit änderbar.

Die Aufträge selbst werden vom Aufrufer ausgeführt: ``enqueue`` reiht ein,
``wait_turn`` wartet, bis der Auftrag an der Reihe ist, ``finish`` gibt die Spur
frei. So bleibt die Ausführungslogik dort, wo sie hingehört (Runner, Service).
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

#: Prioritätsstufen (kleiner = wichtiger).
PRIORITY_HIGH = 1
PRIORITY_NORMAL = 2
PRIORITY_LOW = 3
DEFAULT_PRIORITY = PRIORITY_NORMAL
MIN_PRIORITY = PRIORITY_HIGH
MAX_PRIORITY = PRIORITY_LOW

#: Spuren: CPU-gebunden (Transkription) und LLM-gebunden (Auswertung, Chat).
CPU_LANE = "cpu"
LLM_LANE = "llm"
LANES = (CPU_LANE, LLM_LANE)

KIND_TRANSCRIPTION = "transcription"
KIND_SPEAKERS = "speakers"
KIND_ANALYSIS = "analysis"
KIND_CHAT = "chat"

#: Nach so vielen Sekunden Wartezeit steigt die effektive Priorität um eine Stufe.
DEFAULT_AGING_SECONDS = 180.0


def clamp_priority(value: Any, default: int = DEFAULT_PRIORITY) -> int:
    """Priorität auf 1–3 begrenzen (ungültige Werte -> ``default``)."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return max(MIN_PRIORITY, min(MAX_PRIORITY, number))


@dataclass(slots=True)
class QueueJob:
    """Ein Auftrag in der Warteschlange."""

    id: str
    kind: str
    lane: str
    priority: int = DEFAULT_PRIORITY
    session_id: str = ""
    label: str = ""
    owner_id: str = ""
    owner_name: str = ""
    detail: str = ""
    created_at: float = field(default_factory=time.monotonic)
    order: float = 0.0
    running: bool = False

    def to_dict(self, *, now: float, position: int | None, effective: int | None = None, paused: bool = False) -> dict[str, Any]:
        waiting_seconds = max(0.0, now - self.created_at)
        return {
            "id": self.id,
            "kind": self.kind,
            "lane": self.lane,
            "priority": self.priority,
            "effective_priority": self.priority if effective is None else effective,
            "position": position,
            "running": self.running,
            "waiting": not self.running,
            "session_id": self.session_id,
            "label": self.label,
            "owner_id": self.owner_id,
            "owner_name": self.owner_name,
            "detail": self.detail,
            "waited_seconds": int(waiting_seconds),
            "paused": paused,
        }


class JobScheduler:
    """Prioritäts-Warteschlange mit Aging und Drosselung (siehe Modul-Docstring)."""

    def __init__(
        self,
        *,
        aging_seconds: float = DEFAULT_AGING_SECONDS,
        on_throttle: Callable[[bool], None] | None = None,
    ) -> None:
        self.aging_seconds = max(0.0, float(aging_seconds))
        self.on_throttle = on_throttle
        self._waiting: dict[str, list[QueueJob]] = {lane: [] for lane in LANES}
        self._running: dict[str, QueueJob | None] = {lane: None for lane in LANES}
        self._wakeup: dict[str, asyncio.Event] = {lane: asyncio.Event() for lane in LANES}
        self._counter = 0.0
        self._paused = False
        self._throttled = False

    # -- Auftragsverwaltung --------------------------------------------------
    def enqueue(self, job: QueueJob) -> QueueJob:
        """Auftrag einreihen (Reihenfolge = Einreihung, außer ``order`` gesetzt)."""
        self._counter += 1.0
        if not job.order:
            job.order = self._counter
        job.created_at = time.monotonic()
        job.running = False
        self._waiting[job.lane].append(job)
        self._wake(job.lane)
        return job

    async def wait_turn(self, job: QueueJob) -> None:
        """Warten, bis ``job`` in seiner Spur an der Reihe ist (dann läuft er)."""
        lane = job.lane
        while True:
            if job not in self._waiting[lane] and self._running[lane] is not job:
                # Wurde in der Zwischenzeit entfernt/abgebrochen.
                raise asyncio.CancelledError()
            if (
                not self._paused
                and self._running[lane] is None
                and self._best(lane) is job
            ):
                self._waiting[lane].remove(job)
                self._running[lane] = job
                job.running = True
                self._update_throttle()
                return
            event = self._wakeup[lane]
            event.clear()
            # Nach dem ``clear`` erneut prüfen: schließt die Lücke zwischen
            # Zustandsänderung und ``await`` (sonst verlorenes Aufwecken).
            if (
                not self._paused
                and self._running[lane] is None
                and self._best(lane) is job
                and job in self._waiting[lane]
            ):
                continue
            await event.wait()

    def finish(self, job: QueueJob) -> None:
        """Auftrag abschließen/entfernen und die Spur freigeben."""
        lane = job.lane
        if job in self._waiting[lane]:
            self._waiting[lane].remove(job)
        if self._running[lane] is job:
            self._running[lane] = None
            job.running = False
            self._update_throttle()
        self._wake(lane)

    # ``drop`` ist ein sprechender Alias für abgebrochene (nie gestartete) Aufträge.
    def drop(self, job: QueueJob) -> None:
        self.finish(job)

    # -- Priorität/Reihenfolge (Admin) ---------------------------------------
    def set_priority(self, job: QueueJob, priority: int) -> None:
        job.priority = clamp_priority(priority)
        self._wake(job.lane)

    def move(self, job: QueueJob, delta: int) -> bool:
        """Auftrag innerhalb seiner Prioritätsstufe nach oben/unten schieben.

        Die Prioritätsstufe (1–3) bleibt dabei maßgeblich; verschoben wird nur
        die Position *innerhalb* der Stufe. Am Rand der Stufe passiert nichts.
        """
        lane = job.lane
        ordered = sorted(self._waiting[lane], key=self._sort_key)
        if job not in ordered:
            return False
        index = ordered.index(job)
        target = index + int(delta)
        if target < 0 or target >= len(ordered):
            return False
        neighbour = ordered[target]
        job.order, neighbour.order = neighbour.order, job.order
        self._wake(lane)
        return True

    def pause(self) -> None:
        """Keine neuen Aufträge starten (laufende laufen zu Ende)."""
        self._paused = True

    def resume(self) -> None:
        self._paused = False
        for lane in LANES:
            self._wake(lane)

    @property
    def paused(self) -> bool:
        return self._paused

    # -- Zustandsabfrage -----------------------------------------------------
    def snapshot(self) -> list[dict[str, Any]]:
        """Kompakter Zustand für die Admin-Warteschlange (Position je Spur)."""
        now = time.monotonic()
        items: list[dict[str, Any]] = []
        for lane in LANES:
            running = self._running[lane]
            if running is not None:
                items.append(
                    running.to_dict(now=now, position=0, paused=self._paused)
                )
            ordered = sorted(self._waiting[lane], key=self._sort_key)
            for index, job in enumerate(ordered, start=1):
                items.append(
                    job.to_dict(
                        now=now,
                        position=index,
                        effective=self._effective_priority(job, now),
                        paused=self._paused,
                    )
                )
        return items

    def describe(self) -> dict[str, Any]:
        return {
            "paused": self._paused,
            "throttled": self._throttled,
            "aging_seconds": int(self.aging_seconds),
            "lanes": {
                lane: {
                    "running": 1 if self._running[lane] is not None else 0,
                    "waiting": len(self._waiting[lane]),
                }
                for lane in LANES
            },
        }

    def find(self, job_id: str) -> QueueJob | None:
        for lane in LANES:
            job = self._running[lane]
            if job is not None and job.id == job_id:
                return job
            for waiting in self._waiting[lane]:
                if waiting.id == job_id:
                    return waiting
        return None

    # -- Interna -------------------------------------------------------------
    def _effective_priority(self, job: QueueJob, now: float | None = None) -> int:
        if self.aging_seconds <= 0:
            return job.priority
        waited = max(0.0, (now or time.monotonic()) - job.created_at)
        boost = int(waited // self.aging_seconds)
        return max(MIN_PRIORITY, job.priority - boost)

    def _sort_key(self, job: QueueJob) -> tuple[int, float]:
        return (self._effective_priority(job), job.order)

    def _best(self, lane: str) -> QueueJob | None:
        waiting = self._waiting[lane]
        if not waiting:
            return None
        return min(waiting, key=self._sort_key)

    def _wake(self, lane: str) -> None:
        self._wakeup[lane].set()

    def _update_throttle(self) -> None:
        should = (
            self._running[CPU_LANE] is not None
            and self._running[LLM_LANE] is not None
        )
        if should == self._throttled:
            return
        self._throttled = should
        if self.on_throttle is not None:
            try:
                self.on_throttle(should)
            except Exception:  # noqa: BLE001 - Drosselung darf nie stören
                logger.debug("Drosselung konnte nicht gesetzt werden", exc_info=True)


__all__ = [
    "CPU_LANE",
    "DEFAULT_AGING_SECONDS",
    "DEFAULT_PRIORITY",
    "JobScheduler",
    "KIND_ANALYSIS",
    "KIND_CHAT",
    "KIND_SPEAKERS",
    "KIND_TRANSCRIPTION",
    "LANES",
    "LLM_LANE",
    "MAX_PRIORITY",
    "MIN_PRIORITY",
    "PRIORITY_HIGH",
    "PRIORITY_LOW",
    "PRIORITY_NORMAL",
    "QueueJob",
    "clamp_priority",
]
