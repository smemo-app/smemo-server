"""LLM-Interface (bewusst schmal, damit weitere Backends leicht ergänzbar sind)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


class LLMError(RuntimeError):
    """LLM nicht erreichbar, Modell fehlt oder Antwort unbrauchbar."""


@dataclass(slots=True)
class ChatImage:
    """Ein Bild als Base64 (ohne Präfix) plus MIME-Typ.

    Die Clients wandeln das in das jeweilige Format um (Ollama ``images`` bzw.
    OpenAI ``content``-Array mit Data-URL).
    """

    data_b64: str
    mime: str = "image/png"


@dataclass(slots=True)
class ChatMessage:
    role: str  # "system" | "user" | "assistant"
    content: str
    #: Optionale Bilder (Vision-Modelle). Leer = reine Textnachricht.
    images: list[ChatImage] = field(default_factory=list)


@dataclass(slots=True)
class ChatChunk:
    """Ein Streaming-Stück einer Antwort.

    ``reasoning`` enthält den „Denk“-Text von Reasoning-Modellen (falls der
    Provider so etwas liefert und das Modell es ausgibt), ``content`` den
    sichtbaren Antworttext.
    """

    content: str = ""
    reasoning: str = ""


@dataclass(slots=True)
class LLMStatus:
    name: str
    available: bool
    detail: str = ""
    models: list[str] = field(default_factory=list)
    active_model: str = ""


@runtime_checkable
class LLMClient(Protocol):
    name: str

    async def health(self) -> LLMStatus: ...

    async def list_models(self) -> list[str]: ...

    async def chat(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        num_ctx: int | None = None,
    ) -> str:
        """Liefert die komplette Antwort (nicht gestreamt) als Text."""

    def chat_stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        num_ctx: int | None = None,
    ) -> AsyncIterator[ChatChunk]:
        """Liefert die Antwort stückweise (inkl. Reasoning, falls vorhanden)."""

    async def embed(self, texts: list[str], *, model: str | None = None) -> list[list[float]]:
        """Erzeugt Embeddings (für RAG/Retrieval)."""

    async def aclose(self) -> None: ...


__all__ = [
    "ChatChunk",
    "ChatImage",
    "ChatMessage",
    "LLMClient",
    "LLMError",
    "LLMStatus",
]
