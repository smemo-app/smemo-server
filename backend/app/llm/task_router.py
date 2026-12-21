"""Kleiner Router/Evaluator für Chat-Nachrichten.

Ein kleines, schnelles Modell entscheidet, welche Aufgabe(n) der Nutzer mit
seiner Nachricht meint:

- ``tagging``     – Sprecher zuordnen / wer sagt was
- ``translate``   – übersetzen
- ``protocol``    – Protokoll & Zusammenfassung
- ``reg``         – Fragen über einen Text (RAG)
- ``chat``        – normales Gespräch (kein Spezial-Modell)

Bei mehreren Aufgaben liefert der Router eine Liste (z. B. ``translate, reg``).
Das Ergebnis steuert den :class:`TaskDispatcher`, der dann das/die passende(n)
Spezial-Modell(e) (pro Aufgabe/Standort konfiguriert) aufruft.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

from ..config import Settings
from .base import ChatMessage
from .catalog import model_capabilities
from .router import LLMRouter
from .task_config import TaskConfig

logger = logging.getLogger(__name__)

#: Erlaubte Einzelaufgaben (ohne ``chat`` – das ist der Fall-back).
SPECIAL_TASKS = ("tagging", "translate", "protocol", "reg")

#: System-Prompt für den Evaluator (strikt: nur Begriffe zurück).
SYSTEM_PROMPT = (
    "Du bist ein Klassifizierungs-Router für Chat-Nachrichten. "
    "Wähle aus diesen Aufgaben:\n"
    "- tagging   : Sprecher zuordnen, wer sagt was\n"
    "- translate : Text übersetzen\n"
    "- protocol  : Protokoll oder Zusammenfassung erstellen\n"
    "- reg       : Frage über einen Text / Inhalt beantworten\n"
    "- chat      : normales Gespräch, keine Sonderaufgabe\n"
    "Antworte mit genau einem Begriff. Braucht die Nachricht mehrere Aufgaben, "
    "gib sie komma-getrennt an (z. B. translate, reg). Keine Erklärung."
)


@dataclass(slots=True)
class RouterDecision:
    task: str
    tasks: list[str]
    model: str
    raw: str

    @property
    def is_special(self) -> bool:
        return bool(self.tasks)


class TaskRouter:
    """Ruft das kleine Router-Modell auf und gibt die Entscheidung zurück."""

    def __init__(
        self,
        settings: Settings,
        llm: LLMRouter,
        task_config: TaskConfig | None = None,
    ) -> None:
        self.settings = settings
        self.llm = llm
        self.task_config = task_config

    def _resolve(self) -> tuple[str, str]:
        """(Provider, Modell) für den Router – aus ``router_eval`` oder Standard."""
        if self.task_config is not None:
            entry = self.task_config.get("router_eval")
            model = str(entry.get("model") or "")
            provider = str(entry.get("provider") or "")
            if model:
                return provider or self._default_provider(), model
        return self._default_provider(), (self.settings.ollama_model or "llama3.2:3b")

    def _default_provider(self) -> str:
        names = self.llm.provider_names()
        if "local" in names:
            return "local"
        return self.llm.default_provider

    async def evaluate(self, text: str) -> RouterDecision:
        """Bewertet den Chat-Text und liefert die erkannten Aufgaben."""
        provider, model = self._resolve()
        prompt = (
            f"Nachricht:\n{text}\n\n"
            "Antworte nur mit dem/den passenden Begriff(en): "
            "tagging, translate, protocol, reg, chat (mehrere komma-getrennt)."
        )
        try:
            raw = await self.llm.chat(
                [
                    ChatMessage(role="system", content=SYSTEM_PROMPT),
                    ChatMessage(role="user", content=prompt),
                ],
                provider=provider,
                model=model,
                temperature=0.0,
            )
        except Exception as exc:  # noqa: BLE001 - Evaluator darf nie den Chat blockieren
            logger.warning("Task-Router fehlgeschlagen, Fall-back chat: %s", exc)
            return RouterDecision(task="chat", tasks=[], model=model, raw=str(exc))

        tasks = self._normalize(raw)
        task = tasks[0] if len(tasks) == 1 else ("mix" if tasks else "chat")
        return RouterDecision(task=task, tasks=tasks, model=model, raw=raw)

    @staticmethod
    def _normalize(raw: str) -> list[str]:
        """Antwort des Routers in Aufgaben umwandeln.

        Es wird **nur die erste nicht-leere Zeile** ausgewertet und nur dann,
        wenn sie kurz ist und praktisch nur aus Label-Begriffen besteht. So
        lösen lange Antworten oder ein zurückgespiegelter Prompt (der die
        Optionsliste enthält) keine Fehltreffer aus.
        """
        first_line = ""
        for line in (raw or "").splitlines():
            if line.strip():
                first_line = line.strip()
                break
        cleaned = first_line.lower()
        # Markdown-/Präfixe entfernen (z. B. "## ", "Antwort: ").
        cleaned = re.sub(r"^[\s>*#\-]+", "", cleaned)
        cleaned = re.sub(
            r"^(aufgabe|tasks?|antwort|answer|ergebnis|result)\s*[:\-]\s*", "", cleaned
        )
        cleaned = cleaned.strip(" .!\"'`")
        if not cleaned or len(cleaned) > 40:
            return []
        found: list[str] = []
        for token in re.split(r"[,;/|]+|\bund\b|\band\b|\s+", cleaned):
            word = token.strip()
            if word in SPECIAL_TASKS and word not in found:
                found.append(word)
        return found

    async def capabilities(self) -> list[str]:
        """Fähigkeiten des Router-Modells (für UI-Anzeige)."""
        _provider, model = self._resolve()
        return model_capabilities("ollama", model)
