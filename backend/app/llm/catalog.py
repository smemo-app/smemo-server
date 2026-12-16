"""Modell-Katalog: ordnet bekannte Modelle nach Stärke/Geschwindigkeit ein.

Die Liste ist bewusst nur eine **Hilfe für die Auswahl** – jedes andere Modell
lässt sich weiterhin frei eintragen. ``strength`` dient der Sortierung/Anzeige im
UI („schnell“ bis „sehr stark“).
"""

from __future__ import annotations

STRENGTH_ORDER = ["sehr schnell", "schnell", "ausgewogen", "stark", "sehr stark"]

# (Modell-Präfix, Stärke, Hinweis)
LOCAL_MODELS: list[tuple[str, str, str]] = [
    ("llama3.2:1b", "sehr schnell", "sehr klein, nur kurze Zusammenfassungen"),
    ("llama3.2:3b", "schnell", "klein, alltagstauglich für kurze Notizen"),
    ("phi3", "schnell", "kompakt, gute Kurzfassungen"),
    ("llama3.1:8b", "ausgewogen", "guter Standard für Protokolle"),
    ("qwen2.5:7b", "ausgewogen", "mehrsprachig, solide Zusammenfassungen"),
    ("mistral:7b", "ausgewogen", "solide Kurzfassungen"),
    ("gemma2:9b", "ausgewogen", "gute deutsche Zusammenfassungen"),
    ("qwen2.5:14b", "stark", "bessere Struktur und Aufgaben-Erkennung"),
    ("llama3.1:70b", "sehr stark", "beste Qualität, braucht viel RAM/GPU"),
    ("qwen2.5:32b", "sehr stark", "sehr gute Protokolle, hoher Speicherbedarf"),
    ("mixtral:8x7b", "sehr stark", "MoE-Modell, hoher Speicherbedarf"),
]

REMOTE_MODELS: list[tuple[str, str, str]] = [
    ("openai/gpt-4o-mini", "schnell", "günstig und schnell"),
    ("google/gemini-flash-1.5", "schnell", "günstig, langes Kontextfenster"),
    ("mistralai/mistral-small", "schnell", "preiswert"),
    ("openai/gpt-4o", "stark", "hohe Qualität, höhere Kosten"),
    ("anthropic/claude-3.5-sonnet", "sehr stark", "sehr gute Protokolle"),
    ("anthropic/claude-3-opus", "sehr stark", "höchste Qualität, teuer"),
    ("meta-llama/llama-3.1-70b-instruct", "stark", "starkes Open-Source-Modell"),
]


def _catalog_for(provider_type: str) -> list[tuple[str, str, str]]:
    if provider_type in {"openai", "openai_compatible", "remote"}:
        return REMOTE_MODELS
    if provider_type == "mock":
        return [("mock", "schnell", "Test-Antworten ohne Modell")]
    return LOCAL_MODELS


def _lookup(provider_type: str, model: str) -> tuple[str, str]:
    name = model.strip()
    candidates = _catalog_for(provider_type)
    for prefix, strength, note in candidates:
        if name == prefix or name.startswith(prefix):
            return strength, note
    base = name.split(":")[0].split("/")[-1]
    for prefix, strength, note in candidates:
        if base and base in prefix:
            return strength, note
    return "unbekannt", ""


def annotate_models(provider_type: str, models: list[str]) -> list[dict[str, str | bool]]:
    """Ergänzt jedes Modell um ``strength`` (Stärke) und ``note``.

    ``installed`` ist hier immer ``True`` – diese Liste kommt direkt vom
    Provider (bei Ollama aus ``/api/tags``), die Modelle sind also vorhanden.
    """
    annotated = []
    for model in models:
        strength, note = _lookup(provider_type, model)
        annotated.append(
            {"id": model, "strength": strength, "note": note, "installed": True}
        )
    order = {value: index for index, value in enumerate(STRENGTH_ORDER)}
    annotated.sort(key=lambda item: (order.get(item["strength"], len(order)), item["id"]))
    return annotated


def suggested_models(provider_type: str, limit: int = 8) -> list[dict[str, str | bool]]:
    """Vorschlagsliste (falls der Provider keine Modelle meldet).

    ``installed=False``: Diese Modelle sind **nicht** als vorhanden bestätigt –
    sie stammen nur aus dem Katalog und müssen ggf. erst geladen werden.
    """
    entries = _catalog_for(provider_type)[:limit]
    return [
        {"id": model, "strength": strength, "note": note, "installed": False}
        for model, strength, note in entries
    ]


__all__ = ["STRENGTH_ORDER", "annotate_models", "suggested_models"]
