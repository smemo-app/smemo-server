"""Task-Dispatcher: leitet eine erkannte Aufgabe an das passende Spezial-Modell weiter.

Pro Aufgabe wird aus der TaskConfig das konfigurierte Modell gelesen und
aufgerufen. Jeder Aufruf wird protokolliert (welches Modell, wann, wie lange,
Ergebnis), damit der Admin im Web sehen kann, welches Modell was gemacht hat.

Bei ``mix`` werden die Aufgaben nacheinander ausgeführt (z. B. erst übersetzen,
dann REG auf dem übersetzten Text).
"""

from __future__ import annotations

import logging
import time
from dataclasses import asdict, dataclass, field
from typing import Any

from ..config import Settings
from ..llm import ChatMessage, LLMError, LLMRouter, TaskConfig

logger = logging.getLogger(__name__)

#: Aufgaben, die ein Spezial-Modell benötigen (router_eval und chat nicht).
SPECIAL_TASKS = ("tagging", "translate", "protocol", "reg")

#: System-Prompts pro Aufgabe (kurz, auf Deutsch).
TASK_PROMPTS: dict[str, str] = {
    "tagging": (
        "Du ordnest einem Gesprächstranskript Sprecher zu. "
        "Erkenne, wer was sagt, und ergänze Namen soweit im Text genannt. "
        "Antworte nur mit der Zuordnung (Sprecher: Text), keine Erklärungen."
    ),
    "translate": (
        "Übersetze den folgenden Text ins Zieldel. Halte den Stil und alle "
        "Fachbegriffe bei. Antworte nur mit der Übersetzung."
    ),
    "protocol": (
        "Erstelle aus dem folgenden Transkript ein prägnantes Protokoll: "
        "Themen, Entscheidungen, Aufgaben, Zuständige und Termine. "
        "Strukturiert, kurz, auf Deutsch."
    ),
    "reg": (
        "Beantworte die Frage ausschliesslich auf Basis des folgenden Texts. "
        "Wenn die Information nicht im Text steht, sag das offen. "
        "Erfinde keine Fakten."
    ),
}


@dataclass(slots=True)
class TaskCallLog:
    """Ein einzelner Modell-Aufruf für die Transparenz."""

    task: str
    model: str
    provider: str
    location: str
    started_at: str
    finished_at: str | None = None
    duration_ms: int | None = None
    status: str = "pending"
    input_chars: int = 0
    output_chars: int = 0
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(slots=True)
class DispatchResult:
    """Gesamtergebnis eines Dispatch-Laufs."""

    decision_task: str
    router_model: str
    calls: list[TaskCallLog] = field(default_factory=list)
    final_text: str = ""

    @property
    def models_used(self) -> list[dict[str, str]]:
        """Flache Liste fürs UI: welches Modell hat was gemacht."""
        used: list[dict[str, str]] = []
        for call in self.calls:
            used.append(
                {
                    "task": call.task,
                    "model": call.model,
                    "provider": call.provider,
                    "status": call.status or "pending",
                    "duration_ms": str(call.duration_ms or 0),
                }
            )
        return used

    def to_dict(self) -> dict[str, Any]:
        return {
            "decision_task": self.decision_task,
            "router_model": self.router_model,
            "models_used": self.models_used,
            "final_text": self.final_text,
            "calls": [c.to_dict() for c in self.calls],
        }


class TaskDispatcher:
    """Führt eine erkannte Aufgabe mit dem konfigurierten Spezial-Modell aus."""

    def __init__(
        self,
        settings: Settings,
        llm: LLMRouter,
        task_config: TaskConfig,
    ) -> None:
        self.settings = settings
        self.llm = llm
        self.task_config = task_config
        # In-Memory Log der letzten Aufrufe (max. 1000 Einträge).
        self._log: list[TaskCallLog] = []

    # -- Öffentliche API ----------------------------------------------------
    async def dispatch(
        self,
        *,
        task: str,
        text: str,
        location: str | None = None,
        target_language: str | None = None,
        question: str | None = None,
    ) -> DispatchResult:
        """Führt die Aufgabe mit dem zugehörigen Spezial-Modell aus."""
        location = location or self.settings.task_location or ""
        entry = self.task_config.get(task, location=location)
        model = str(entry.get("model") or "")
        provider = self._resolve_provider(str(entry.get("provider") or ""))

        result = DispatchResult(decision_task=task, router_model="")
        if not model:
            raise LLMError(f"Kein Modell für Aufgabe '{task}' konfiguriert.")

        call = TaskCallLog(
            task=task,
            model=model,
            provider=provider,
            location=location,
            started_at=self._iso_now(),
            input_chars=len(text or ""),
        )
        self._log.append(call)

        try:
            prompt = self._build_prompt(task, text, target_language=target_language, question=question)
            answer = await self.llm.chat(
                [
                    ChatMessage(role="system", content=TASK_PROMPTS.get(task, "")),
                    ChatMessage(role="user", content=prompt),
                ],
                provider=provider,
                model=model,
                temperature=0.2,
            )
            call.finished_at = self._iso_now()
            call.duration_ms = int(
                (time.time() - self._parse_iso(call.started_at)) * 1000
            )
            call.output_chars = len(answer or "")
            call.status = "ok"
            result.final_text = answer.strip()
        except Exception as exc:  # noqa: BLE001 - Aufruf darf den Chat nicht killen
            logger.warning("Task-Dispatch %s (%s) fehlgeschlagen: %s", task, model, exc)
            call.finished_at = self._iso_now()
            call.duration_ms = int(
                (time.time() - self._parse_iso(call.started_at)) * 1000
            )
            call.status = "failed"
            call.error = str(exc)
            result.final_text = f"Fehler bei {task} mit {model}: {exc}"
        finally:
            self._trim_log()

        result.calls.append(call)
        return result

    async def dispatch_mix(
        self,
        *,
        tasks: list[str],
        text: str,
        location: str | None = None,
        target_language: str | None = None,
        question: str | None = None,
    ) -> DispatchResult:
        """Führt mehrere Aufgaben nacheinander aus (z. B. translate -> reg).

        Das Ergebnis der vorherigen Aufgabe wird als Eingabe für die nächste
        verwendet, soweit sinnvoll.
        """
        location = location or self.settings.task_location or ""
        result = DispatchResult(decision_task="mix", router_model="")
        current_text = text

        for task in tasks:
            if task not in SPECIAL_TASKS:
                continue
            sub = await self.dispatch(
                task=task,
                text=current_text,
                location=location,
                target_language=target_language if task == "translate" else None,
                question=question if task == "reg" else None,
            )
            result.calls.extend(sub.calls)
            if sub.final_text and not sub.final_text.startswith("Fehler bei"):
                current_text = sub.final_text
            result.final_text = current_text
            if sub.calls and sub.calls[-1].status == "failed":
                # Bei Fehler abbrechen, damit keine kaskadierenden Fehler entstehen.
                break

        return result

    # -- Log-Abfrage --------------------------------------------------------
    def get_log(
        self,
        *,
        task: str | None = None,
        model: str | None = None,
        location: str | None = None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        """Gibt gefilterte Log-Einträge zurück (neueste zuerst)."""
        entries = list(reversed(self._log))
        if task:
            entries = [e for e in entries if e.task == task]
        if model:
            entries = [e for e in entries if e.model == model]
        if location:
            entries = [e for e in entries if e.location == location]
        return [e.to_dict() for e in entries[:limit]]

    def clear_log(self) -> int:
        count = len(self._log)
        self._log.clear()
        return count

    # -- Helfer -------------------------------------------------------------
    def _resolve_provider(self, provider: str) -> str:
        """Provider-Name auflösen; unbekannt/leer -> lokaler bzw. Standard-Provider."""
        name = (provider or "").strip()
        names = self.llm.provider_names()
        if name and name in names:
            return name
        if "local" in names:
            return "local"
        return self.llm.default_provider

    @staticmethod
    def _iso_now() -> str:
        from datetime import datetime, timezone

        return datetime.now(timezone.utc).isoformat()

    @staticmethod
    def _parse_iso(value: str) -> float:
        from datetime import datetime

        return datetime.fromisoformat(value).timestamp()

    @staticmethod
    def _build_prompt(
        task: str,
        text: str,
        *,
        target_language: str | None = None,
        question: str | None = None,
    ) -> str:
        if task == "translate" and target_language:
            return (
                f"Übersetze den folgenden Text nach {target_language}.\n\n---\n{text}"
            )
        if task == "reg" and question:
            return (
                f"Frage: {question}\n\n"
                f"Text:\n---\n{text}\n---\n"
                "Antworte nur auf Basis des Texts."
            )
        return f"---\n{text}\n---"

    def _trim_log(self, max_entries: int = 1000) -> None:
        if len(self._log) > max_entries:
            self._log = self._log[-max_entries:]
