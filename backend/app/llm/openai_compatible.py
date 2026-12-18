"""OpenAI-kompatibler LLM-Client (OpenRouter, LM Studio, vLLM, Ollama /v1 …).

Der Client spricht ausschließlich das Chat-Completions-Protokoll über die
konfigurierte URL. Ein API-Key kommt aus der Umgebung (``.env``) und wird nur als
``Authorization: Bearer``-Header gesendet – er steht nie im Code und wird nie
geloggt.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator

import httpx

from ..config import Settings
from .base import ChatChunk, ChatMessage, LLMError, LLMStatus
from .catalog import model_capabilities
from .guard import is_local_llm_url


def _message_payload(message: ChatMessage) -> dict[str, object]:
    """Nachricht im OpenAI-Format bauen (Bilder als ``content``-Array)."""
    if not message.images:
        return {"role": message.role, "content": message.content}
    parts: list[dict[str, object]] = [{"type": "text", "text": message.content}]
    for image in message.images:
        parts.append(
            {
                "type": "image_url",
                "image_url": {"url": f"data:{image.mime};base64,{image.data_b64}"},
            }
        )
    return {"role": message.role, "content": parts}


class OpenAICompatibleClient:
    def __init__(
        self,
        settings: Settings,
        *,
        name: str,
        base_url: str,
        api_key: str,
        default_model: str,
        timeout: float | None = None,
    ) -> None:
        self.settings = settings
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = (api_key or "").strip()
        self.default_model = (default_model or "").strip()
        self._client = httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(timeout or settings.remote_llm_timeout_seconds, connect=10.0),
            headers={"accept": "application/json"},
        )

    # -- intern --------------------------------------------------------------
    def _guard(self) -> tuple[bool, str]:
        return is_local_llm_url(self.base_url, allow_remote=self.settings.allow_remote_llm)

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}

    # -- Health/Modelle ------------------------------------------------------
    async def list_models(self) -> list[str]:
        allowed, reason = self._guard()
        if not allowed:
            raise LLMError(reason)
        response = await self._client.get("/models", headers=self._headers())
        response.raise_for_status()
        payload = response.json()
        models: list[str] = []
        for entry in payload.get("data") or []:
            identifier = entry.get("id") if isinstance(entry, dict) else None
            if identifier:
                models.append(str(identifier))
        return sorted(models)

    async def health(self) -> LLMStatus:
        allowed, reason = self._guard()
        if not allowed:
            return LLMStatus(self.name, False, reason, [], self.default_model)
        try:
            models = await self.list_models()
        except httpx.HTTPStatusError as exc:
            code = exc.response.status_code
            hint = (
                "API-Key fehlt oder ist ungültig."
                if code in (401, 403)
                else exc.response.text[:200]
            )
            return LLMStatus(self.name, False, f"HTTP {code}: {hint}", [], self.default_model)
        except httpx.HTTPError as exc:
            return LLMStatus(
                self.name,
                False,
                f"{self.base_url} nicht erreichbar ({exc.__class__.__name__}).",
                [],
                self.default_model,
            )
        except (ValueError, LLMError) as exc:
            return LLMStatus(self.name, False, str(exc), [], self.default_model)

        if self.default_model and models and self.default_model not in models:
            return LLMStatus(
                self.name,
                True,
                f"Modell '{self.default_model}' ist nicht in der Modellliste – bitte prüfen.",
                models,
                self.default_model,
            )
        return LLMStatus(
            self.name, True, f"{len(models)} Modell(e) verfügbar.", models, self.default_model
        )

    async def capabilities(self, model: str | None = None) -> list[str]:
        """Fähigkeiten heuristisch aus dem Modellnamen ableiten (kein Probelauf)."""
        return model_capabilities("openai", (model or self.default_model or "").strip())

    async def embed(self, texts: list[str], *, model: str | None = None) -> list[list[float]]:
        allowed, reason = self._guard()
        if not allowed:
            raise LLMError(reason)
        selected = (model or self.default_model).strip()
        if not selected:
            raise LLMError(f"Kein Embedding-Modell für Provider '{self.name}' konfiguriert.")
        try:
            response = await self._client.post(
                "/embeddings",
                json={"model": selected, "input": list(texts)},
                headers=self._headers(),
            )
        except httpx.HTTPError as exc:
            raise LLMError(
                f"Provider '{self.name}' nicht erreichbar: {exc.__class__.__name__}"
            ) from exc
        if response.status_code >= 400:
            raise LLMError(
                f"Provider '{self.name}' Embedding-Fehler {response.status_code}: "
                f"{response.text[:200]}"
            )
        data = response.json()
        return [list(map(float, item["embedding"])) for item in data.get("data") or []]

    async def chat_stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        num_ctx: int | None = None,
    ) -> AsyncIterator[ChatChunk]:
        """Antwort stückweise über ``/chat/completions`` (``stream: true``).

        ``num_ctx`` wird hier nicht unterstützt (nicht Teil des OpenAI-Protokolls).
        Reasoning liefern manche Provider als ``delta.reasoning_content`` oder
        ``delta.reasoning``.
        """
        allowed, reason = self._guard()
        if not allowed:
            raise LLMError(reason)
        selected = (model or self.default_model).strip()
        if not selected:
            raise LLMError(
                f"Kein Modell für Provider '{self.name}' konfiguriert "
                "(SMEMO_REMOTE_LLM_MODEL oder im Template angeben)."
            )
        payload: dict[str, object] = {
            "model": selected,
            "messages": [_message_payload(item) for item in messages],
            "stream": True,
            "temperature": (
                self.settings.ollama_temperature if temperature is None else temperature
            ),
        }
        try:
            async with self._client.stream(
                "POST",
                "/chat/completions",
                json=payload,
                headers=self._headers(),
                timeout=httpx.Timeout(self.settings.remote_llm_timeout_seconds, connect=10.0),
            ) as response:
                if response.status_code in (401, 403):
                    raise LLMError(
                        f"Provider '{self.name}': API-Key fehlt oder ist ungültig "
                        "(SMEMO_REMOTE_LLM_API_KEY)."
                    )
                if response.status_code >= 400:
                    detail = (await response.aread()).decode("utf-8", "replace")[:400]
                    raise LLMError(
                        f"Provider '{self.name}' meldet {response.status_code}: {detail}"
                    )
                async for line in response.aiter_lines():
                    text = line.strip()
                    if not text or not text.startswith("data:"):
                        continue
                    data_text = text[len("data:") :].strip()
                    if data_text == "[DONE]":
                        break
                    try:
                        data = json.loads(data_text)
                    except ValueError:
                        continue
                    choices = data.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    reasoning = delta.get("reasoning_content") or delta.get("reasoning") or ""
                    content = delta.get("content") or ""
                    if reasoning or content:
                        yield ChatChunk(content=content, reasoning=reasoning)
        except httpx.HTTPError as exc:
            raise LLMError(
                f"Provider '{self.name}' nicht erreichbar: {exc.__class__.__name__}: {exc}"
            ) from exc

    # -- Chat ----------------------------------------------------------------
    async def chat(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        num_ctx: int | None = None,
    ) -> str:
        allowed, reason = self._guard()
        if not allowed:
            raise LLMError(reason)
        selected = (model or self.default_model).strip()
        if not selected:
            raise LLMError(
                f"Kein Modell für Provider '{self.name}' konfiguriert "
                "(SMEMO_REMOTE_LLM_MODEL oder im Template angeben)."
            )
        payload: dict[str, object] = {
            "model": selected,
            "messages": [_message_payload(item) for item in messages],
            "stream": False,
        }
        payload["temperature"] = (
            self.settings.ollama_temperature if temperature is None else temperature
        )
        try:
            response = await self._client.post(
                "/chat/completions", json=payload, headers=self._headers()
            )
        except httpx.TimeoutException as exc:
            raise LLMError(
                f"Provider '{self.name}' antwortete nicht innerhalb von "
                f"{float(self.settings.remote_llm_timeout_seconds):.0f} s "
                f"(Modell {selected}). SMEMO_REMOTE_LLM_TIMEOUT_SECONDS erhöhen "
                f"oder kleineres Modell/num_ctx wählen ({exc.__class__.__name__})."
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMError(
                f"Provider '{self.name}' nicht erreichbar: {exc.__class__.__name__}: {exc}"
            ) from exc
        if response.status_code in (401, 403):
            raise LLMError(
                f"Provider '{self.name}': API-Key fehlt oder ist ungültig "
                "(SMEMO_REMOTE_LLM_API_KEY)."
            )
        if response.status_code >= 400:
            raise LLMError(
                f"Provider '{self.name}' meldet {response.status_code}: {response.text[:400]}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise LLMError(f"Ungültige JSON-Antwort von '{self.name}': {exc}") from exc
        choices = data.get("choices") or []
        if not choices:
            raise LLMError(f"Provider '{self.name}' lieferte keine Antwort.")
        message = choices[0].get("message") or {}
        content = (message.get("content") or "").strip()
        if not content:
            raise LLMError(f"Provider '{self.name}' lieferte eine leere Antwort.")
        return content

    async def aclose(self) -> None:
        await self._client.aclose()
