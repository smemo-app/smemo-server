"""LLM-Router: mehrere Provider (lokal/remote) und Modellwahl pro Auswertung.

``local``  = Ollama (Standard, ``SMEMO_OLLAMA_URL``)
``remote`` = beliebiger OpenAI-kompatibler Endpunkt (OpenRouter, LM Studio, vLLM …)
             aktiviert durch ``SMEMO_REMOTE_LLM_URL``

Pro Prompt-Template (Schritt) lässt sich Provider + Modell festlegen; ein
expliziter Aufruf (UI) hat Vorrang. Damit kann z. B. die Zusammenfassung mit einem
starken Remote-Modell laufen und die Aufgabenliste mit dem lokalen Modell.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

from ..config import Settings
from .base import ChatChunk, ChatMessage, LLMClient, LLMError, LLMStatus
from .catalog import annotate_models, model_capabilities, suggested_models
from .mock import MockLLM
from .ollama import OllamaClient
from .openai_compatible import OpenAICompatibleClient


@dataclass(slots=True)
class ProviderInfo:
    name: str
    type: str
    url: str = ""
    default_model: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "name": self.name,
            "type": self.type,
            "url": self.url,
            "default_model": self.default_model,
        }


@dataclass(slots=True)
class LLMRouter:
    settings: Settings
    clients: dict[str, LLMClient] = field(default_factory=dict)
    types: dict[str, str] = field(default_factory=dict)
    default_provider: str = "local"

    # -- Auswahl -------------------------------------------------------------
    def provider_names(self) -> list[str]:
        return list(self.clients)

    def resolve_name(self, provider: str | None = None) -> str:
        name = (provider or self.default_provider or "").strip()
        if not name:
            name = next(iter(self.clients), "")
        if name not in self.clients:
            raise LLMError(
                f"Unbekannter LLM-Provider '{name}'. Verfügbar: {', '.join(self.clients) or '–'}."
            )
        return name

    def provider_type(self, provider: str | None = None) -> str:
        return self.types.get(self.resolve_name(provider), "unknown")

    def get(self, provider: str | None = None) -> LLMClient:
        return self.clients[self.resolve_name(provider)]

    def info(self, provider: str | None = None) -> ProviderInfo:
        name = self.resolve_name(provider)
        client = self.clients[name]
        url = str(getattr(client, "base_url", "") or "")
        default_model = str(getattr(client, "default_model", "") or "")
        if not default_model and self.types.get(name) == "ollama":
            default_model = self.settings.ollama_model
        return ProviderInfo(name, self.types.get(name, "unknown"), url, default_model)

    def default_model(self, provider: str | None = None) -> str:
        return self.info(provider).default_model

    # -- Health/Modelle ------------------------------------------------------
    async def health(self, provider: str | None = None) -> LLMStatus:
        try:
            return await self.get(provider).health()
        except LLMError as exc:
            return LLMStatus(provider or "?", False, str(exc))

    async def health_all(self) -> dict[str, LLMStatus]:
        result: dict[str, LLMStatus] = {}
        for name, client in self.clients.items():
            try:
                result[name] = await client.health()
            except Exception as exc:  # noqa: BLE001 - Statusanzeige darf nie werfen
                result[name] = LLMStatus(name, False, f"Fehler: {exc}")
        return result

    async def models(self, provider: str | None = None) -> list[dict[str, str | bool]]:
        """Modelle mit Stärke-Einordnung (fällt auf Vorschläge zurück)."""
        name = self.resolve_name(provider)
        provider_type = self.types.get(name, "unknown")
        try:
            models = await self.clients[name].list_models()
        except Exception:  # noqa: BLE001 - Vorschläge statt Fehler
            models = []
        if not models:
            return suggested_models(provider_type)
        return annotate_models(provider_type, models)

    async def capabilities(
        self, provider: str | None = None, model: str | None = None
    ) -> list[str]:
        """Fähigkeiten eines Modells (Ollama fragt ``/api/show``, sonst Heuristik)."""
        name = self.resolve_name(provider)
        client = self.clients[name]
        probe = getattr(client, "capabilities", None)
        if callable(probe):
            try:
                caps = await probe(model)
            except Exception:  # noqa: BLE001 - Erkennung darf nie werfen
                caps = None
            if caps:
                return [str(item) for item in caps]
        return model_capabilities(self.types.get(name, "unknown"), model or "")

    async def pull_model(
        self,
        model: str,
        *,
        provider: str | None = None,
        progress: Callable[[dict], None] | None = None,
    ) -> None:
        """Modell beim lokalen Ollama-Provider laden (nur Typ ``ollama``)."""
        name = self.resolve_name(provider)
        if self.types.get(name) != "ollama":
            raise LLMError(
                "Modell-Download ist nur für den lokalen Ollama-Provider möglich."
            )
        client = self.clients[name]
        pull = getattr(client, "pull_model", None)
        if not callable(pull):
            raise LLMError("Dieser Provider unterstützt keinen Modell-Download.")
        await pull(model, progress=progress)

    async def delete_model(self, model: str, *, provider: str | None = None) -> None:
        """Modell beim lokalen Ollama-Provider löschen (nur Typ ``ollama``)."""
        name = self.resolve_name(provider)
        if self.types.get(name) != "ollama":
            raise LLMError(
                "Modell-Löschen ist nur für den lokalen Ollama-Provider möglich."
            )
        client = self.clients[name]
        remove = getattr(client, "delete_model", None)
        if not callable(remove):
            raise LLMError("Dieser Provider unterstützt kein Löschen von Modellen.")
        await remove(model)

    # -- Chat ----------------------------------------------------------------
    async def chat(
        self,
        messages: list[ChatMessage],
        *,
        provider: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
        num_ctx: int | None = None,
    ) -> str:
        client = self.get(provider)
        return await client.chat(
            messages,
            model=(model or "").strip() or None,
            temperature=temperature,
            num_ctx=num_ctx,
        )

    def chat_stream(
        self,
        messages: list[ChatMessage],
        *,
        provider: str | None = None,
        model: str | None = None,
        temperature: float | None = None,
        num_ctx: int | None = None,
    ) -> AsyncIterator[ChatChunk]:
        client = self.get(provider)
        return client.chat_stream(
            messages,
            model=(model or "").strip() or None,
            temperature=temperature,
            num_ctx=num_ctx,
        )

    async def embed(
        self,
        texts: list[str],
        *,
        provider: str | None = None,
        model: str | None = None,
    ) -> list[list[float]]:
        client = self.get(provider)
        method = getattr(client, "embed", None)
        if not callable(method):
            raise LLMError("Dieser Provider unterstützt keine Embeddings.")
        return await method(texts, model=(model or "").strip() or None)

    async def aclose(self) -> None:
        for client in self.clients.values():
            try:
                await client.aclose()
            except Exception:  # noqa: BLE001 - Shutdown
                pass


def build_llm_router(settings: Settings) -> LLMRouter:
    backend = (settings.llm_backend or "").strip().lower()
    if settings.mock_pipeline or backend == "mock":
        return LLMRouter(
            settings=settings,
            clients={"mock": MockLLM()},
            types={"mock": "mock"},
            default_provider="mock",
        )

    clients: dict[str, LLMClient] = {"local": OllamaClient(settings)}
    types: dict[str, str] = {"local": "ollama"}

    if settings.remote_llm_enabled:
        name = (settings.remote_llm_name or "remote").strip()
        clients[name] = OpenAICompatibleClient(
            settings,
            name=name,
            base_url=settings.remote_llm_base_url,
            api_key=settings.remote_llm_api_key,
            default_model=settings.remote_llm_model,
        )
        types[name] = "openai"

    default = (settings.llm_provider or "").strip() or "local"
    if default not in clients:
        default = next(iter(clients))
    return LLMRouter(settings=settings, clients=clients, types=types, default_provider=default)


__all__ = ["LLMRouter", "ProviderInfo", "build_llm_router"]
