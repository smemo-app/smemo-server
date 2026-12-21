"""Task-Modell-Zuordnung on the fly.

Hält eine Map von Aufgabe -> (Provider, Modell) sowie Standort-Defaults.
Änderungen werden sofort im laufenden ``Settings``-Objekt wirksam und optional
in ``config.json`` persistiert. Kein Server-Neustart erforderlich.

Aufgaben:
- ``router_eval``  – kleiner Evaluator im Chat (entscheidet, was gewünscht ist)
- ``tagging``      – Sprecher zuordnen / wer sagt was
- ``translate``    – Übersetzung
- ``protocol``     – Protokoll & Zusammenfassung
- ``reg``          – Fragen über einen Text (RAG)
- ``chat``         – normale Chat-Antwort (Fall-back auf ollama_model)
"""

from __future__ import annotations

import json
import logging
from typing import Any

from ..config import Settings, persist_config_values

logger = logging.getLogger(__name__)

#: Alle bekannten Aufgaben-Klassen.
TASKS = ("router_eval", "tagging", "translate", "protocol", "reg", "chat")

#: Standard-Provider für alle Aufgaben (Ollama).
DEFAULT_PROVIDER = "local"


class TaskModelError(ValueError):
    """Aufgabe oder Modell ungültig."""


class TaskConfig:
    """Verwaltet task_model_map, task_defaults und task_location."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self._map: dict[str, dict[str, str]] = self._parse_map(
            settings.task_model_map or "{}"
        )
        self._defaults: dict[str, dict[str, dict[str, str]]] = self._parse_map(
            settings.task_defaults or "{}"
        )
        self._chat_models: list[str] = self._parse_list(settings.chat_models or "[]")

    # -- Persistente Rohwerte ------------------------------------------------
    @property
    def map(self) -> dict[str, dict[str, str]]:
        """Kopie der aktuellen Aufgabe->(Provider, Modell)-Zuordnung."""
        return {task: dict(entry) for task, entry in self._map.items()}

    @property
    def task_model_map_json(self) -> str:
        return json.dumps(self._map, ensure_ascii=False, sort_keys=True)

    @property
    def task_defaults_json(self) -> str:
        return json.dumps(self._defaults, ensure_ascii=False, sort_keys=True)

    @property
    def chat_models(self) -> list[str]:
        """Modelle, die im Chat auswählbar sind (Reihenfolge = Anzeige)."""
        return list(self._chat_models)

    @property
    def chat_models_json(self) -> str:
        return json.dumps(self._chat_models, ensure_ascii=False)

    # -- Parsing ------------------------------------------------------------
    @staticmethod
    def _parse_map(raw: str) -> dict[str, Any]:
        try:
            data = json.loads(raw or "{}")
        except (ValueError, TypeError):
            logger.warning("Task-Konfig ist kein gültiges JSON, nutze leere Map.")
            return {}
        if not isinstance(data, dict):
            return {}
        return data

    @staticmethod
    def _parse_list(raw: str) -> list[str]:
        """JSON-Liste von Modellnamen (z. B. für die Chat-Auswahl)."""
        try:
            data = json.loads(raw or "[]")
        except (ValueError, TypeError):
            return []
        if not isinstance(data, list):
            return []
        result: list[str] = []
        for item in data:
            name = str(item or "").strip()
            if name and name not in result:
                result.append(name)
        return result

    @staticmethod
    def _normalize_entry(value: Any) -> dict[str, str]:
        if isinstance(value, str):
            return {"provider": DEFAULT_PROVIDER, "model": value.strip()}
        if isinstance(value, dict):
            provider = str(value.get("provider") or DEFAULT_PROVIDER).strip()
            model = str(value.get("model") or "").strip()
            if not model:
                raise TaskModelError("Modellname darf nicht leer sein.")
            return {"provider": provider, "model": model}
        raise TaskModelError("Eintrag muss String oder Objekt sein.")

    # -- Lesender Zugriff ---------------------------------------------------
    def get(
        self, task: str, *, location: str | None = None
    ) -> dict[str, str | None]:
        """Löst Provider + Modell für eine Aufgabe auf.

        Reihenfolge:
        1. Expliziter Eintrag in task_model_map
        2. Standort-Default (task_defaults[location][task])
        3. Globeller Default (task_defaults["*"][task])
        4. Fall-back auf ollama_model / local
        """
        task = (task or "").strip()
        if task not in TASKS:
            raise TaskModelError(f"Unbekannte Aufgabe '{task}'.")

        # 1. Explizite Map
        entry = self._map.get(task)
        if entry:
            return entry

        # 2. Standort-Default
        loc = location or self.settings.task_location or ""
        if loc and loc in self._defaults and task in self._defaults[loc]:
            return self._defaults[loc][task]

        # 3. Wildcard-Standort "*"
        if "*" in self._defaults and task in self._defaults["*"]:
            return self._defaults["*"][task]

        # 4. Fall-back
        return {
            "provider": DEFAULT_PROVIDER,
            "model": self.settings.ollama_model or "",
        }

    def all_for_location(self, *, location: str | None = None) -> dict[str, dict[str, str]]:
        """Gibt die effektive Map für einen Standort zurück (inkl. Fall-backs)."""
        loc = location or self.settings.task_location or ""
        result: dict[str, dict[str, str]] = {}
        for task in TASKS:
            result[task] = self.get(task, location=loc)
        return result

    # -- Schreibender Zugriff (on the fly) ----------------------------------
    def set(
        self,
        task: str,
        *,
        provider: str | None = None,
        model: str | None = None,
        persist: bool = True,
    ) -> dict[str, str]:
        """Setzt einen Eintrag in task_model_map sofort wirksam."""
        task = (task or "").strip()
        if task not in TASKS:
            raise TaskModelError(f"Unbekannte Aufgabe '{task}'.")

        current = self._map.get(task, {})
        new_provider = provider if provider is not None else current.get("provider", DEFAULT_PROVIDER)
        new_model = model if model is not None else current.get("model", "")
        if not new_model:
            raise TaskModelError("Modellname darf nicht leer sein.")

        entry = {"provider": new_provider.strip(), "model": new_model.strip()}
        self._map[task] = entry

        # In-place auf Settings, damit alle Dienste es live sehen.
        self.settings.task_model_map = self.task_model_map_json

        if persist:
            target = persist_config_values(
                {"task_model_map": self.settings.task_model_map}
            )
            if target is None:
                logger.warning("task_model_map konnte nicht in config.json persistiert werden.")

        logger.info("Task-Modell geändert: %s -> %s (%s)", task, new_model, new_provider)
        return entry

    def set_default(
        self,
        *,
        location: str,
        task: str,
        provider: str | None = None,
        model: str | None = None,
        persist: bool = True,
    ) -> dict[str, str]:
        """Setzt einen Standort-Default in task_defaults."""
        location = (location or "").strip()
        task = (task or "").strip()
        if task not in TASKS:
            raise TaskModelError(f"Unbekannte Aufgabe '{task}'.")
        if not location:
            raise TaskModelError("Standort darf nicht leer sein.")

        current = self._defaults.get(location, {}).get(task, {})
        new_provider = provider if provider is not None else current.get("provider", DEFAULT_PROVIDER)
        new_model = model if model is not None else current.get("model", "")
        if not new_model:
            raise TaskModelError("Modellname darf nicht leer sein.")

        self._defaults.setdefault(location, {})[task] = {
            "provider": new_provider.strip(),
            "model": new_model.strip(),
        }
        self.settings.task_defaults = self.task_defaults_json

        if persist:
            persist_config_values({"task_defaults": self.settings.task_defaults})

        logger.info(
            "Standort-Default geändert: %s/%s -> %s (%s)",
            location, task, new_model, new_provider,
        )
        return self._defaults[location][task]

    def set_location(self, location: str, *, persist: bool = True) -> str:
        """Setzt den aktiven Standort (gilt für alle nachfolgenden Aufgaben-Auflösungen)."""
        location = (location or "").strip()
        self.settings.task_location = location
        if persist:
            persist_config_values({"task_location": self.settings.task_location})
        logger.info("Aktiver Task-Standort gesetzt: %s or location")
        return location

    # -- Modell-zentrierte Sicht --------------------------------------------
    def tasks_for_model(self, model: str, *, provider: str | None = None) -> list[str]:
        """Welche Aufgaben erledigt dieses Modell? (aus task_model_map)"""
        name = (model or "").strip()
        if not name:
            return []
        result: list[str] = []
        for task in TASKS:
            entry = self._map.get(task)
            if not entry:
                continue
            if str(entry.get("model") or "") != name:
                continue
            if provider is not None and str(entry.get("provider") or "") != provider:
                continue
            result.append(task)
        return result

    def set_model_tasks(
        self,
        model: str,
        tasks: list[str],
        *,
        provider: str | None = None,
        persist: bool = True,
    ) -> dict[str, list[str]]:
        """Weist einem Modell die angegebenen Aufgaben zu (ein Modell, mehrere Tasks).

        Aufgaben in ``tasks`` zeigen danach auf dieses Modell. Aufgaben, die
        vorher auf dieses Modell zeigten, aber nicht mehr in ``tasks`` stehen,
        werden aus der Map entfernt (sie fallen auf den Standard zurück). So
        bleibt pro Aufgabe genau ein Modell zuständig.
        """
        name = (model or "").strip()
        if not name:
            raise TaskModelError("Modellname darf nicht leer sein.")
        wanted = [t for t in dict.fromkeys(tasks or []) if t in TASKS]
        prov = (provider or DEFAULT_PROVIDER).strip() or DEFAULT_PROVIDER

        for task in TASKS:
            current = self._map.get(task)
            if task in wanted:
                self._map[task] = {"provider": prov, "model": name}
            elif current and str(current.get("model") or "") == name:
                # Nicht mehr zugewiesen -> Eintrag entfernen (Standard greift).
                self._map.pop(task, None)

        self.settings.task_model_map = self.task_model_map_json
        if persist:
            persist_config_values({"task_model_map": self.settings.task_model_map})
        logger.info("Modell %s -> Aufgaben %s", name, ", ".join(wanted) or "keine")
        return {"model": name, "tasks": wanted}

    def remove(self, task: str, *, persist: bool = True) -> None:
        """Entfernt die explizite Zuordnung einer Aufgabe (Standard greift)."""
        task = (task or "").strip()
        if task not in TASKS:
            raise TaskModelError(f"Unbekannte Aufgabe '{task}'.")
        self._map.pop(task, None)
        self.settings.task_model_map = self.task_model_map_json
        if persist:
            persist_config_values({"task_model_map": self.settings.task_model_map})
        logger.info("Task-Zuordnung entfernt: %s", task)

    def set_chat_models(self, models: list[str], *, persist: bool = True) -> list[str]:
        """Setzt die im Chat auswählbaren Modelle (mehrere möglich)."""
        cleaned: list[str] = []
        for item in models or []:
            name = str(item or "").strip()
            if name and name not in cleaned:
                cleaned.append(name)
        self._chat_models = cleaned
        self.settings.chat_models = self.chat_models_json
        if persist:
            persist_config_values({"chat_models": self.settings.chat_models})
        logger.info("Chat-Modelle: %s", ", ".join(cleaned) or "keine")
        return cleaned

    def defaults_for_location(self, location: str) -> dict[str, dict[str, str]]:
        """Gibt alle Defaults für einen Standort zurück."""
        return dict(self._defaults.get(location, {}))

    def all_defaults(self) -> dict[str, dict[str, dict[str, str]]]:
        """Gibt alle Standort-Defaults zurück."""
        return dict(self._defaults)

    def remove_default(self, *, location: str, task: str, persist: bool = True) -> None:
        location = (location or "").strip()
        task = (task or "").strip()
        if location in self._defaults and task in self._defaults[location]:
            del self._defaults[location][task]
            self.settings.task_defaults = self.task_defaults_json
            if persist:
                persist_config_values({"task_defaults": self.settings.task_defaults})
