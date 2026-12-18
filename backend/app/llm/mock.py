"""Mock-LLM für Tests und UI-Demos (kein Ollama nötig)."""

from __future__ import annotations

from collections.abc import AsyncIterator

from .base import ChatChunk, ChatMessage, LLMStatus


class MockLLM:
    name = "mock"
    default_model = "mock"

    async def health(self) -> LLMStatus:
        return LLMStatus(self.name, True, "Mock-LLM aktiv (kein Ollama).", ["mock"], "mock")

    async def list_models(self) -> list[str]:
        return ["mock"]

    async def capabilities(self, model: str | None = None) -> list[str]:
        return ["text"]

    def _reply(self, messages: list[ChatMessage]) -> str:
        prompt = messages[-1].content if messages else ""
        excerpt = " ".join(prompt.split())[:200]
        return (
            "## Mock-Analyse\n\n"
            "**Hinweis:** Dies ist eine Demo-Antwort ohne Ollama "
            "(`SMEMO_MOCK_PIPELINE=true` oder `SMEMO_LLM_BACKEND=mock`).\n\n"
            "### Zusammenfassung\n"
            "- Das Gespräch wurde lokal transkribiert und Sprecher wurden zugeordnet.\n"
            "- Ohne LLM-Backend werden hier keine inhaltlichen Aussagen erzeugt.\n\n"
            "### Action Items\n"
            "- [ ] Ollama starten und ein Modell ziehen (`docker compose exec ollama ollama pull llama3.1:8b`).\n"
            "- [ ] `SMEMO_OLLAMA_MODEL` auf das vorhandene Modell setzen.\n\n"
            f"### Prompt-Auszug\n{excerpt}\n"
        )

    async def chat(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        num_ctx: int | None = None,
    ) -> str:
        return self._reply(messages)

    async def chat_stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        num_ctx: int | None = None,
    ) -> AsyncIterator[ChatChunk]:
        """Demo-Streaming: erst ein „Denk“-Text, dann die Antwort in Häppchen."""
        yield ChatChunk(reasoning="(Demo) Ich überlege kurz … ")
        reply = self._reply(messages)
        for start in range(0, len(reply), 40):
            yield ChatChunk(content=reply[start : start + 40])

    async def embed(self, texts: list[str], *, model: str | None = None) -> list[list[float]]:
        """Deterministische Pseudo-Embeddings (Tests ohne Ollama)."""
        import hashlib

        vectors: list[list[float]] = []
        for text in texts:
            digest = hashlib.sha256(str(text).encode("utf-8")).digest()
            raw = [((byte / 255.0) - 0.5) for byte in digest[:16]]
            norm = sum(value * value for value in raw) ** 0.5 or 1.0
            vectors.append([value / norm for value in raw])
        return vectors

    async def aclose(self) -> None:
        return None
