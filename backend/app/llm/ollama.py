"""Ollama-Client (``/api/tags`` und ``/api/chat``).

Das Modell bleibt lokal: der Client spricht ausschließlich mit dem konfigurierten
Ollama-Server (Default: Container ``smemo-ollama`` bzw. ``127.0.0.1:11434``).
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable

import httpx

from ..config import Settings
from .base import ChatChunk, ChatMessage, LLMError, LLMStatus
from .catalog import model_capabilities
from .guard import is_local_llm_url


def _message_payload(message: ChatMessage) -> dict[str, object]:
    """Nachricht für ``/api/chat`` bauen (Bilder als Base64-Liste)."""
    payload: dict[str, object] = {"role": message.role, "content": message.content}
    if message.images:
        payload["images"] = [image.data_b64 for image in message.images]
    return payload


class OllamaClient:
    name = "ollama"

    def __init__(self, settings: Settings, client: httpx.AsyncClient | None = None) -> None:
        self.settings = settings
        self.base_url = settings.ollama_base_url
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            base_url=self.base_url,
            timeout=httpx.Timeout(settings.ollama_timeout_seconds, connect=10.0),
            headers={"accept": "application/json"},
        )

    # -- intern --------------------------------------------------------------
    def _guard(self) -> tuple[bool, str]:
        return is_local_llm_url(self.base_url, allow_remote=self.settings.allow_remote_llm)

    # -- Health/Modelle ------------------------------------------------------
    async def list_models(self) -> list[str]:
        response = await self._client.get("/api/tags")
        response.raise_for_status()
        payload = response.json()
        models = payload.get("models") or []
        return [str(entry.get("name", "")) for entry in models if entry.get("name")]

    async def health(self) -> LLMStatus:
        allowed, reason = self._guard()
        if not allowed:
            return LLMStatus(self.name, False, reason, [], self.settings.ollama_model)
        try:
            models = await self.list_models()
        except httpx.HTTPError as exc:
            return LLMStatus(
                self.name,
                False,
                f"Ollama unter {self.base_url} nicht erreichbar ({exc.__class__.__name__}).",
                [],
                self.settings.ollama_model,
            )
        except ValueError as exc:
            return LLMStatus(self.name, False, f"Ungültige Antwort von Ollama: {exc}", [], self.settings.ollama_model)

        active = self.settings.ollama_model
        if models and active not in models:
            detail = f"Modell '{active}' fehlt – 'ollama pull {active}' ausführen."
            return LLMStatus(self.name, True, detail, models, active)
        return LLMStatus(self.name, True, f"{len(models)} lokale Modell(e) verfügbar.", models, active)

    async def capabilities(self, model: str | None = None) -> list[str]:
        """Fähigkeiten eines Modells über ``/api/show`` abfragen.

        Neuere Ollama-Versionen melden ``capabilities`` (z. B. ``completion``,
        ``tools``, ``vision``). Schlägt der Aufruf fehl, greift die Namensheuristik.
        """
        name = (model or self.settings.ollama_model or "").strip()
        if not name:
            return ["text"]
        try:
            response = await self._client.post("/api/show", json={"model": name})
        except httpx.HTTPError:
            return model_capabilities("ollama", name)
        if response.status_code < 400:
            try:
                data = response.json()
            except ValueError:
                data = {}
            reported = data.get("capabilities") if isinstance(data, dict) else None
            if isinstance(reported, list) and reported:
                return model_capabilities("ollama", name, reported=reported)
        return model_capabilities("ollama", name)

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
        payload = {
            "model": model or self.settings.ollama_model,
            "messages": [_message_payload(message) for message in messages],
            "stream": False,
            "options": {
                "temperature": (
                    self.settings.ollama_temperature if temperature is None else temperature
                ),
                "num_ctx": self.settings.ollama_num_ctx if num_ctx is None else num_ctx,
            },
        }
        try:
            response = await self._client.post("/api/chat", json=payload)
        except httpx.TimeoutException as exc:
            # 5-Minuten-Timeout? Dann steht hier die konkrete Grenze im Log.
            raise LLMError(
                "Ollama antwortete nicht innerhalb von "
                f"{float(self.settings.ollama_timeout_seconds):.0f} s "
                f"(Modell {model or self.settings.ollama_model}). "
                "Zeitlimit per SMEMO_OLLAMA_TIMEOUT_SECONDS erhöhen, "
                "kleineres Modell oder kleineres num_ctx verwenden; "
                f"Details: docker compose logs ollama ({exc.__class__.__name__})."
            ) from exc
        except httpx.HTTPError as exc:
            raise LLMError(f"Ollama nicht erreichbar: {exc.__class__.__name__}: {exc}") from exc
        if response.status_code >= 400:
            detail = response.text[:500].strip()
            lowered = detail.lower()
            if "not found" in lowered or "no such model" in lowered:
                raise LLMError(
                    f"Modell '{model or self.settings.ollama_model}' ist in Ollama nicht "
                    "vorhanden. In der Web-UI unter Einstellungen → "
                    "„Ollama-Modell herunterladen“ laden, ein anderes Modell als "
                    "Standard wählen oder die Aufgabe einem installierten Modell "
                    f"zuordnen. Original: {detail}"
                )
            if (
                "signal: killed" in lowered
                or "process has terminated" in lowered
                or "out of memory" in lowered
            ):
                raise LLMError(
                    "Ollama hat das Modell beendet (signal: killed) – meist zu "
                    "wenig RAM/VRAM oder ein zu großer Kontext. Bitte ein "
                    "kleineres Modell wählen (z. B. llama3.2:3b), num_ctx "
                    "reduzieren (config.json: ollama_num_ctx, z. B. 4096), "
                    "OLLAMA_MAX_LOADED_MODELS=1/OLLAMA_NUM_PARALLEL=1 setzen "
                    "oder RAM/Swap erhöhen. Details: docker compose logs ollama. "
                    f"Original: {detail}"
                )
            raise LLMError(f"Ollama-Fehler {response.status_code}: {detail}")
        try:
            data = response.json()
        except ValueError as exc:
            raise LLMError(f"Ungültige JSON-Antwort von Ollama: {exc}") from exc
        content = (data.get("message") or {}).get("content", "")
        if not content.strip():
            raise LLMError("Ollama lieferte eine leere Antwort.")
        return content.strip()

    async def chat_stream(
        self,
        messages: list[ChatMessage],
        *,
        model: str | None = None,
        temperature: float | None = None,
        num_ctx: int | None = None,
    ) -> AsyncIterator[ChatChunk]:
        """Antwort stückweise über ``/api/chat`` (``stream: true``) liefern.

        Reasoning-Modelle melden ihren Denktext in ``message.thinking`` (ältere
        Versionen ``message.reasoning``); dieser wird als ``ChatChunk.reasoning``
        durchgereicht.
        """
        allowed, reason = self._guard()
        if not allowed:
            raise LLMError(reason)
        payload = {
            "model": model or self.settings.ollama_model,
            "messages": [_message_payload(message) for message in messages],
            "stream": True,
            "options": {
                "temperature": (
                    self.settings.ollama_temperature if temperature is None else temperature
                ),
                "num_ctx": self.settings.ollama_num_ctx if num_ctx is None else num_ctx,
            },
        }
        try:
            async with self._client.stream(
                "POST",
                "/api/chat",
                json=payload,
                timeout=httpx.Timeout(self.settings.ollama_timeout_seconds, connect=10.0),
            ) as response:
                if response.status_code >= 400:
                    detail = (await response.aread()).decode("utf-8", "replace")[:500].strip()
                    if "not found" in detail.lower() or "no such model" in detail.lower():
                        raise LLMError(
                            f"Modell '{model or self.settings.ollama_model}' ist in Ollama "
                            "nicht vorhanden. In der Web-UI unter Einstellungen → "
                            "„Ollama-Modell herunterladen“ laden oder ein anderes Modell "
                            f"wählen. Original: {detail}"
                        )
                    raise LLMError(f"Ollama-Fehler {response.status_code}: {detail}")
                async for line in response.aiter_lines():
                    text = line.strip()
                    if not text:
                        continue
                    try:
                        data = json.loads(text)
                    except ValueError:
                        continue
                    if data.get("error"):
                        raise LLMError(str(data["error"]))
                    message = data.get("message") or {}
                    reasoning = (
                        message.get("thinking") or message.get("reasoning") or ""
                    )
                    content = message.get("content") or ""
                    if reasoning or content:
                        yield ChatChunk(content=content, reasoning=reasoning)
                    if data.get("done"):
                        break
        except httpx.HTTPError as exc:
            raise LLMError(
                f"Ollama nicht erreichbar: {exc.__class__.__name__}: {exc}"
            ) from exc

    async def embed(self, texts: list[str], *, model: str | None = None) -> list[list[float]]:
        """Embeddings über ``/api/embed`` erzeugen (RAG/Retrieval)."""
        allowed, reason = self._guard()
        if not allowed:
            raise LLMError(reason)
        name = (
            (model or self.settings.rag_embedding_model or "").strip()
            or self.settings.ollama_model
        )
        if not name:
            raise LLMError("Kein Embedding-Modell konfiguriert (rag_embedding_model).")
        try:
            response = await self._client.post(
                "/api/embed", json={"model": name, "input": list(texts)}
            )
        except httpx.HTTPError as exc:
            raise LLMError(
                f"Ollama nicht erreichbar: {exc.__class__.__name__}: {exc}"
            ) from exc
        if response.status_code >= 400:
            raise LLMError(
                f"Ollama-Embedding-Fehler {response.status_code}: {response.text[:200]}"
            )
        try:
            data = response.json()
        except ValueError as exc:
            raise LLMError("Ungültige Embedding-Antwort von Ollama.") from exc
        embeddings = data.get("embeddings") or []
        if not embeddings:
            raise LLMError(
                f"Ollama lieferte keine Embeddings (Modell '{name}' vorhanden?)"
            )
        return [[float(value) for value in vector] for vector in embeddings]

    async def delete_model(self, name: str) -> None:
        """Modell beim lokalen Ollama löschen (``/api/delete``)."""
        allowed, reason = self._guard()
        if not allowed:
            raise LLMError(reason)
        model = (name or "").strip()
        if not model:
            raise LLMError("Kein Modellname angegeben.")
        try:
            response = await self._client.request(
                "DELETE", "/api/delete", json={"model": model}
            )
        except httpx.HTTPError as exc:
            raise LLMError(
                f"Ollama nicht erreichbar: {exc.__class__.__name__}: {exc}"
            ) from exc
        if response.status_code >= 400:
            raise LLMError(
                f"Ollama-Fehler {response.status_code}: {response.text[:200].strip()}"
            )

    async def pull_model(
        self, name: str, *, progress: Callable[[dict], None] | None = None
    ) -> None:
        """Modell über ``/api/pull`` laden (aktualisiert auch vorhandene).

        Ollama meldet je Zeile ``{"status": ..., "completed": ..., "total": ...}``;
        das letzte Ereignis ist ``{"status": "success"}``. Fehler kommen als
        ``{"error": ...}`` oder als HTTP-Fehler – beides wird zu ``LLMError``.
        Downloads können lange dauern, deshalb gilt hier bewusst **kein**
        Zeitlimit (nur der Verbindungsaufbau ist begrenzt).
        """
        allowed, reason = self._guard()
        if not allowed:
            raise LLMError(reason)
        model = (name or "").strip()
        if not model:
            raise LLMError("Kein Modellname angegeben.")
        try:
            async with self._client.stream(
                "POST",
                "/api/pull",
                json={"name": model, "stream": True},
                timeout=httpx.Timeout(None, connect=15.0),
            ) as response:
                if response.status_code >= 400:
                    detail = (await response.aread()).decode("utf-8", "replace")
                    raise LLMError(
                        f"Ollama-Fehler {response.status_code}: {detail[:500].strip()}"
                    )
                async for line in response.aiter_lines():
                    text = line.strip()
                    if not text:
                        continue
                    try:
                        data = json.loads(text)
                    except ValueError:
                        continue
                    if data.get("error"):
                        raise LLMError(str(data["error"]))
                    if progress is not None:
                        progress(
                            {
                                "status": str(data.get("status") or ""),
                                "completed": int(data.get("completed") or 0),
                                "total": int(data.get("total") or 0),
                            }
                        )
        except httpx.HTTPError as exc:
            raise LLMError(
                f"Ollama nicht erreichbar: {exc.__class__.__name__}: {exc}"
            ) from exc

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()
