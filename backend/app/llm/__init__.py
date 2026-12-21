"""LLM-Anbindung: Ollama, OpenAI-kompatible Endpunkte und Provider-Router."""

from __future__ import annotations

from ..config import Settings
from .base import ChatChunk, ChatImage, ChatMessage, LLMClient, LLMError, LLMStatus
from .catalog import (
    CAPABILITY_LABELS,
    CAPABILITY_ORDER,
    STRENGTH_ORDER,
    annotate_models,
    model_capabilities,
    suggested_models,
)
from .guard import is_local_llm_url
from .mock import MockLLM
from .ollama import OllamaClient
from .openai_compatible import OpenAICompatibleClient
from .router import LLMRouter, ProviderInfo, build_llm_router
from .task_config import TaskConfig, TaskModelError, TASKS
from .task_router import RouterDecision, TaskRouter

LLM_ALIASES: dict[str, str] = {"ollama": "ollama", "openai": "openai", "mock": "mock"}


def build_llm(settings: Settings) -> LLMClient:
    """Kompatibilitäts-Helfer: Standard-Provider als einzelner Client."""
    return build_llm_router(settings).get(None)


__all__ = [
    "CAPABILITY_LABELS",
    "CAPABILITY_ORDER",
    "ChatChunk",
    "ChatImage",
    "ChatMessage",
    "LLMClient",
    "LLMError",
    "LLMRouter",
    "LLMStatus",
    "OllamaClient",
    "OpenAICompatibleClient",
    "ProviderInfo",
    "MockLLM",
    "RouterDecision",
    "STRENGTH_ORDER",
    "TaskConfig",
    "TaskModelError",
    "TaskRouter",
    "TASKS",
    "annotate_models",
    "build_llm",
    "build_llm_router",
    "is_local_llm_url",
    "model_capabilities",
    "suggested_models",
]
