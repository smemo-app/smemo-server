"""Dedizierter Arbeits-Thread für die Audio-Verarbeitung.

Warum ein eigener Thread?
-------------------------
Whisper (CTranslate2) und sherpa-onnx sind CPU-intensiv und bringen eigene
Thread-Pools mit. Laufen sie mit *allen* Kernen im Server-Prozess, bleibt dem
Event-Loop (Web-UI und ``/api/*``) kaum Rechenzeit – die Oberfläche wirkt
während einer Transkription „nicht erreichbar“.

Deshalb laufen alle schweren Schritte (WAV-Vorbereitung, STT, Diarization,
Sprach-Report, Sprecher-Mapping, Live-Vorschau) in **einem** eigenen,
langlebigen Thread:

* Der Thread bekommt nur einen Teil der Kerne – ``keep_free_cores`` bleibt für
  Server/Oberfläche frei (Cgroups/Cpuset werden respektiert).
* Auf Wunsch läuft er mit niedriger Priorität (Windows ``THREAD_PRIORITY_BELOW_NORMAL``,
  Linux ``nice``), damit der Event-Loop bevorzugt bedient wird.
* Der ``ThreadPoolExecutor`` hat genau **einen** Worker: Die Verarbeitung bleibt
  serialisiert (wie bisher über den ``asyncio.Lock`` im Runner), blockiert aber
  nicht mehr den gemeinsamen Default-Threadpool von ``asyncio.to_thread``.

Alles ist „best effort“: Fehlende Rechte (z. B. ``nice`` im Container) werden
ignoriert, die Verarbeitung läuft dann einfach mit Standard-Priorität weiter.
"""

from __future__ import annotations

import asyncio
import ctypes
import functools
import logging
import os
import sys
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_THREAD_NAME = "smemo-pipeline"


def allowed_cpus() -> list[int]:
    """Kerne, die dieser Prozess nutzen darf (berücksichtigt Cpuset/Cgroups)."""
    getter = getattr(os, "sched_getaffinity", None)
    if getter is not None:
        try:
            return sorted(getter(0))
        except OSError:  # pragma: no cover - sehr exotische Umgebungen
            pass
    total = int(os.cpu_count() or 1)
    return list(range(max(1, total)))


def reserve_cores(keep_free: int) -> list[int] | None:
    """Kerne für den Arbeits-Thread (alle bis auf ``keep_free``).

    ``None`` bedeutet „nicht pinnen“ – z. B. wenn nur ein Kern verfügbar ist.
    """
    cpus = allowed_cpus()
    free = max(0, int(keep_free))
    if free <= 0 or len(cpus) <= free:
        return None
    return cpus[: len(cpus) - free]


def pin_current_thread(cores: list[int] | None) -> bool:
    """Bindet den *aufrufenden* Thread an ``cores`` (nur POSIX sinnvoll)."""
    setter = getattr(os, "sched_setaffinity", None)
    if setter is None or not cores:
        return False
    try:
        setter(0, set(cores))
        return True
    except OSError:
        return False


def lower_current_thread_priority() -> bool:
    """Setzt die Priorität des aufrufenden Threads herab (best effort)."""
    if sys.platform == "win32":
        try:
            kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
            below_normal = -1  # THREAD_PRIORITY_BELOW_NORMAL
            handle = kernel32.GetCurrentThread()
            return bool(kernel32.SetThreadPriority(handle, below_normal))
        except Exception:  # noqa: BLE001 - Priorität ist nur ein Bonus
            return False
    if sys.platform.startswith("linux"):
        try:
            os.nice(5)
            return True
        except OSError:
            return False
    return False


#: ``nice``-Wert, auf den der Arbeits-Thread gedrosselt wird (best effort).
THROTTLED_NICE = 19


def current_thread_nice() -> int:
    """Aktueller ``nice``-Wert des aufrufenden Threads (Linux, best effort)."""
    getter = getattr(os, "getpriority", None)
    prio_process = getattr(os, "PRIO_PROCESS", None)
    if getter is None or prio_process is None:
        return 0
    try:
        return int(getter(prio_process, 0))
    except OSError:
        return 0


def set_thread_nice(native_id: int | None, value: int) -> bool:
    """``nice``-Wert eines bestimmten Threads setzen (Linux, best effort)."""
    setter = getattr(os, "setpriority", None)
    prio_process = getattr(os, "PRIO_PROCESS", None)
    if setter is None or prio_process is None or native_id is None:
        return False
    try:
        setter(prio_process, int(native_id), int(value))
        return True
    except OSError:
        return False


def set_thread_affinity(native_id: int | None, cores: list[int] | None) -> bool:
    """CPU-Affinität eines bestimmten Threads setzen (POSIX, best effort)."""
    setter = getattr(os, "sched_setaffinity", None)
    if setter is None or native_id is None or not cores:
        return False
    try:
        setter(int(native_id), set(cores))
        return True
    except OSError:
        return False


def set_windows_thread_priority(native_id: int | None, below_normal: bool) -> bool:
    """Windows-Thread-Priorität setzen (best effort, THREAD_SET_INFORMATION)."""
    if sys.platform != "win32" or native_id is None:
        return False
    try:
        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenThread(0x0200, False, int(native_id))
        if not handle:
            return False
        try:
            return bool(kernel32.SetThreadPriority(handle, -1 if below_normal else 0))
        finally:
            kernel32.CloseHandle(handle)
    except Exception:  # noqa: BLE001 - Priorität ist nur ein Bonus
        return False


class PipelineWorker:
    """Führt Pipeline-Aufgaben in genau einem eigenen, gedrosselten Thread aus."""

    def __init__(
        self,
        *,
        name: str = DEFAULT_THREAD_NAME,
        keep_free_cores: int = 1,
        low_priority: bool = True,
        max_threads: int = 1,
    ) -> None:
        self.name = name
        self.keep_free_cores = max(0, int(keep_free_cores))
        self.low_priority = bool(low_priority)
        self.cores = reserve_cores(self.keep_free_cores)
        #: Native Thread-ID + ``nice``-Wert für die Drosselung (s. ``set_throttled``).
        self._native_id: int | None = None
        self._base_nice = 0
        self._throttled = False
        self._state_lock = threading.Lock()
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, int(max_threads)),
            thread_name_prefix=name,
            initializer=self._prepare_thread,
        )

    # -- Lebenszyklus --------------------------------------------------------
    def _prepare_thread(self) -> None:
        """Einmalig im Arbeits-Thread: benennen, drosseln, Kerne reservieren."""
        threading.current_thread().name = self.name
        if self.low_priority and not lower_current_thread_priority():
            logger.debug("Niedrige Thread-Priorität nicht setzbar (%s).", sys.platform)
        if not pin_current_thread(self.cores):
            logger.debug("CPU-Affinität nicht setzbar (Kerne: %s).", self.cores)
        try:
            native_id = threading.get_native_id()
        except (AttributeError, RuntimeError):  # pragma: no cover - exotisch
            native_id = None
        with self._state_lock:
            self._native_id = native_id
            self._base_nice = current_thread_nice()
            throttled = self._throttled
        if throttled:
            self._apply_throttle(True)

    def set_throttled(self, throttled: bool) -> None:
        """Arbeits-Thread drosseln/entdrosseln (best effort).

        Wird von der Warteschlange aufgerufen, solange eine LLM-Aufgabe läuft:
        Die CPU-Aufgabe bekommt dann einen niedrigeren ``nice``-Wert und nur
        noch einen Kern, damit Oberfläche/Ollama Vorrang haben.
        """
        with self._state_lock:
            self._throttled = bool(throttled)
        self._apply_throttle(bool(throttled))

    def _apply_throttle(self, throttled: bool) -> None:
        native_id = self._native_id
        cores = self.cores
        if throttled:
            base = cores or allowed_cpus()
            cores = base[:1] if base else cores
        changed = False
        if sys.platform.startswith("linux"):
            nice = THROTTLED_NICE if throttled else self._base_nice
            changed = set_thread_nice(native_id, nice) or changed
            changed = set_thread_affinity(native_id, cores) or changed
        elif sys.platform == "win32":
            changed = set_windows_thread_priority(native_id, throttled) or changed
        if not changed:
            logger.debug(
                "Drosselung (throttled=%s) nicht setzbar (%s).", throttled, sys.platform
            )

    def shutdown(self, wait: bool = False) -> None:
        """Beendet den Thread; ``wait=False`` blockiert den Shutdown nicht."""
        self._executor.shutdown(wait=wait, cancel_futures=True)

    # -- Ausführung ----------------------------------------------------------
    async def run(self, func: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        """Führt ``func(*args, **kwargs)`` im Arbeits-Thread aus (awaitbar)."""
        loop = asyncio.get_running_loop()
        call = functools.partial(func, *args, **kwargs)
        return await loop.run_in_executor(self._executor, call)

    def describe(self) -> dict[str, Any]:
        """Kompakte Info für Status/Diagnose (z. B. ``/api/system/info``)."""
        return {
            "thread": self.name,
            "cores": self.cores,
            "low_priority": self.low_priority,
            "throttled": self._throttled,
        }


__all__ = [
    "DEFAULT_THREAD_NAME",
    "PipelineWorker",
    "THROTTLED_NICE",
    "allowed_cpus",
    "current_thread_nice",
    "lower_current_thread_priority",
    "pin_current_thread",
    "reserve_cores",
    "set_thread_affinity",
    "set_thread_nice",
    "set_windows_thread_priority",
]
