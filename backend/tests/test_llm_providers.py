"""LLM-Provider: OpenAI-kompatibler Client, Router und Modell-Stärke-Katalog."""

from __future__ import annotations

import asyncio
import json

import httpx
import pytest

from app.config import Settings
from app.llm import ChatMessage, LLMError
from app.llm.catalog import annotate_models, suggested_models
from app.llm.ollama import OllamaClient
from app.llm.openai_compatible import OpenAICompatibleClient
from app.llm.router import build_llm_router


def _settings(tmp_path, **overrides) -> Settings:
    values = {"data_dir": tmp_path / "data", "models_dir": tmp_path / "models"}
    values.update(overrides)
    return Settings(**values)


def _remote_client(settings: Settings, transport: httpx.MockTransport) -> OpenAICompatibleClient:
    client = OpenAICompatibleClient(
        settings,
        name="remote",
        base_url="https://openrouter.ai/api/v1",
        api_key="test-key",
        default_model="anthropic/claude-3.5-sonnet",
    )
    client._client = httpx.AsyncClient(base_url=client.base_url, transport=transport)
    return client


def test_remote_url_is_blocked_without_opt_in(tmp_path) -> None:
    settings = _settings(tmp_path)  # allow_remote_llm bleibt False
    client = _remote_client(settings, httpx.MockTransport(lambda request: httpx.Response(200, json={})))

    status = asyncio.run(client.health())
    assert status.available is False
    assert "Remote" in status.detail or "blockiert" in status.detail

    with pytest.raises(LLMError):
        asyncio.run(client.chat([ChatMessage(role="user", content="hallo")]))


def test_remote_chat_and_models(tmp_path) -> None:
    settings = _settings(tmp_path, allow_remote_llm=True)
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["authorization"] = request.headers.get("authorization")
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200, json={"data": [{"id": "openai/gpt-4o"}, {"id": "openai/gpt-4o-mini"}]}
            )
        payload = json.loads(request.content)
        seen["payload"] = payload
        return httpx.Response(
            200,
            json={"choices": [{"message": {"role": "assistant", "content": "Antwort"}}]},
        )

    client = _remote_client(settings, httpx.MockTransport(handler))

    assert asyncio.run(client.list_models()) == ["openai/gpt-4o", "openai/gpt-4o-mini"]
    content = asyncio.run(
        client.chat([ChatMessage(role="user", content="hallo")], model="openai/gpt-4o-mini")
    )

    assert content == "Antwort"
    assert seen["authorization"] == "Bearer test-key"
    assert seen["payload"]["model"] == "openai/gpt-4o-mini"
    assert seen["payload"]["messages"][0]["content"] == "hallo"


def test_remote_401_reports_api_key_hint(tmp_path) -> None:
    settings = _settings(tmp_path, allow_remote_llm=True)
    client = _remote_client(
        settings, httpx.MockTransport(lambda request: httpx.Response(401, json={"error": "nope"}))
    )

    with pytest.raises(LLMError) as excinfo:
        asyncio.run(client.chat([ChatMessage(role="user", content="x")]))
    assert "API-Key" in str(excinfo.value)


def test_router_builds_local_and_remote(tmp_path) -> None:
    settings = _settings(
        tmp_path,
        allow_remote_llm=True,
        remote_llm_url="https://openrouter.ai/api/v1",
        remote_llm_model="anthropic/claude-3.5-sonnet",
        remote_llm_name="openrouter",
        llm_provider="local",
    )
    router = build_llm_router(settings)

    assert set(router.provider_names()) == {"local", "openrouter"}
    assert router.default_provider == "local"
    assert router.provider_type("openrouter") == "openai"
    assert router.provider_type("local") == "ollama"
    assert router.info("openrouter").url == "https://openrouter.ai/api/v1"
    assert router.default_model("openrouter") == "anthropic/claude-3.5-sonnet"

    with pytest.raises(LLMError):
        router.resolve_name("gibtsnicht")


def test_router_models_fall_back_to_suggestions(tmp_path) -> None:
    settings = _settings(
        tmp_path,
        allow_remote_llm=True,
        remote_llm_url="https://openrouter.ai/api/v1",
        remote_llm_model="openai/gpt-4o-mini",
        remote_llm_name="openrouter",
    )
    router = build_llm_router(settings)
    # Offline-Client: Modellliste schlägt fehl -> Vorschläge mit Stärke
    router.clients["openrouter"]._client = httpx.AsyncClient(
        base_url="https://openrouter.ai/api/v1",
        transport=httpx.MockTransport(lambda request: httpx.Response(503)),
    )
    models = asyncio.run(router.models("openrouter"))
    assert models
    assert all("strength" in item for item in models)
    assert all(item.get("installed") is False for item in models)
    assert any(item["id"] == "openai/gpt-4o-mini" for item in models)


def test_catalog_annotations_are_sorted_by_strength() -> None:
    models = annotate_models("ollama", ["llama3.1:70b", "llama3.2:1b", "unbekannt:1"])
    strengths = [item["strength"] for item in models]
    assert strengths[0] == "sehr schnell"
    assert "sehr stark" in strengths
    assert "unbekannt" in strengths
    assert all(item["installed"] is True for item in models)
    suggestions = suggested_models("openai")
    assert suggestions
    assert all(item["installed"] is False for item in suggestions)


def test_ollama_killed_model_reports_memory_hint(tmp_path) -> None:
    """``signal: killed`` ist fast immer Speichermangel – mit konkreter Hilfe."""
    settings = _settings(tmp_path, ollama_model="llama3.1:8b")
    client = OllamaClient(settings)
    client._client = httpx.AsyncClient(
        base_url=client.base_url,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                500,
                json={
                    "error": "llama-server process has terminated: signal: killed"
                },
            )
        ),
    )

    with pytest.raises(LLMError) as excinfo:
        asyncio.run(client.chat([ChatMessage(role="user", content="hallo")]))

    text = str(excinfo.value)
    assert "signal: killed" in text
    assert "RAM" in text and "VRAM" in text
    assert "llama3.2:3b" in text
    assert "docker compose logs ollama" in text


def test_ollama_missing_model_reports_pull_hint(tmp_path) -> None:
    """Fehlendes Modell -> klarer Hinweis, wo man es lädt/ändert."""
    settings = _settings(tmp_path, ollama_model="llama3.1:8b")
    client = OllamaClient(settings)
    client._client = httpx.AsyncClient(
        base_url=client.base_url,
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                404,
                json={"error": "model 'llama3.1:8b' not found, try pulling it first"},
            )
        ),
    )

    with pytest.raises(LLMError) as excinfo:
        asyncio.run(client.chat([ChatMessage(role="user", content="hallo")]))

    text = str(excinfo.value)
    assert "llama3.1:8b" in text
    assert "nicht vorhanden" in text
    assert "Einstellungen" in text
