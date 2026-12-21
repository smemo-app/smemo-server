"""Kleiner Router/Evaluator für Chat-Nachrichten.

Ein kleines, schnelles Modell entscheidet, welche Aufgabe der Nutzer mit seiner
Nachricht meint:

- ``tagging``     – Sprecher zuordnen / wer sagt was
- ``translate``   – übersetzen
- ``protocol``    – Protokoll & Zusammenfassung
- ``reg``         – Fragen über einen Text (RAG)
- ``chat``        – normales Gespräch (kein Spezial-Modell)
- ``mix``         – Kombination, z. B. translate + reg

Das Ergebnis steuert den :class:`TaskDispatcher`, der dann das passende
Spezial-Modell (pro Aufgabe/Standort konfiguriert) aufruft.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from ..config import Settings
from .catalog import model_capabilities
from .ollama import OllamaClient
from .router import LLMRouter

logger = logging.getLogger(__name__)

#: Erlaubte Einzelaufgaben.
_SINGLE_TASKS = {"tagging", "translate", "protocol", "reg", "chat"}

#: System-Prompt für den Evaluator (strikt: nur ein Begriff zurück).
SYSTEM_PROMPT = (
    "Du bist ein Klassifizierungs-Router für Chat-Nachrichten. "
    "Antworte **ausschliesslich** mit einem dieser Begriffe, nichts anderes:\n"
    "- tagging   : Sprecher zuordnen, wer sagt was\n"
    "- translate : Text übersetzen\n"
    "- protocol  : Protokoll oder Zusammenfassung erstellen\n"
    "- reg       : Frage über einen Text / Inhalt beantworten\n"
    "- chat      : normales Gespräch, keine Sonderaufgabe\n"
    "- mix       : mehrere Aufgaben auf einmal (z. B. translate + reg)\n"
    "Keine Erklärung, keine Satzzeichen ausser dem Begriff selbst."
)


@dataclass(slots=True)
class RouterDecision:
    task: str
    model: str
    raw: str


class TaskRouter:
    """Ruft das kleine Router-Modell auf und gibt die Entscheidung zurück."""

    def __init__(self, settings: Settings, llm: LLMRouter) -> None:
        self.settings = settings
        self.llm = llm
        # Kleinstes verfügbares Modell für den Router; Fall-back auf ollama_model.
        self._router_model = settings.ollama_model or "llama3.2:3b"

    async def evaluate(self, text: str) -> RouterDecision:
        """Bewertet den Chat-Text und liefert die erkannte Aufgabe."""
        prompt = (
            f"Nachricht:\n{text}\n\n"
            "Antworte nur mit dem passenden Begriff (tagging, translate, protocol, reg, chat, mix)."
        )
        try:
            raw = await self.llm.chat(
                [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": prompt},
                ],
                provider="local",
                model=self._router_model,
                temperature=0.0,
            )
        except Exception as exc:  # noqa: BLE001 - Evaluator darf nie den Chat blockieren
            logger.warning("Task-Router fehlgeschlagen, Fall-back chat: %s", exc)
            return RouterDecision(task="chat", model=self._router_model, raw=str(exc))

        task = self._normalize(raw)
        return RouterDecision(task=task, model=self._router_model, raw=raw)

    @staticmethod
    def _normalize(raw: str) -> str:
        cleaned = (raw or "").strip().lower()
        # Erstes Wort nehmen (falls das Modell doch Text dazu schreibt).
        first = cleaned.split()[0] if cleaned.split() else ""
        if first in _SINGLE_TASKS or first == "mix":
            return first
        # Heuristik: Schlüsselwörter im Text suchen.
        for keyword, task in (
            ("übersetz", "translate"),
            ("translate", "translate"),
            ("protokoll", "protocol"),
            ("zusammenfass", "protocol"),
            ("frage", "reg"),
            ("reg", "reg"),
            ("tagg", "tagging"),
            ("sprecher", "tagging"),
            ("wer sagt", "tagging"),
        ):
            if keyword in cleaned:
                return task
        return "chat"

    async def capabilities(self) -> list[str]:
        """Fähigkeiten des Router-Modells (für UI-Anzeige)."""
        return model_capabilities("ollama", self._router_model)
