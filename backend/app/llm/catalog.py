"""Modell-Katalog: ordnet bekannte Modelle nach Stärke/Geschwindigkeit ein.

Die Liste ist bewusst nur eine **Hilfe für die Auswahl** – jedes andere Modell
lässt sich weiterhin frei eintragen. ``strength`` dient der Sortierung/Anzeige im
UI („schnell“ bis „sehr stark“).

Neben der Stärke wird je Modell eine grobe **Fähigkeitsliste**
(``capabilities``) mitgeliefert. Sie steuert im Chat, welche Anhänge erlaubt sind
(z. B. nur Text vs. zusätzlich Bilder). Die Erkennung ist eine Heuristik über den
Modellnamen; Ollama liefert die Fähigkeiten zusätzlich direkt über ``/api/show``
(siehe ``OllamaClient.capabilities``).
"""

from __future__ import annotations

STRENGTH_ORDER = ["sehr schnell", "schnell", "ausgewogen", "stark", "sehr stark"]

#: Reihenfolge/Labels der Fähigkeiten für die Anzeige im UI.
CAPABILITY_ORDER = ["text", "vision", "audio", "tools"]
CAPABILITY_LABELS = {
    "text": "Text",
    "vision": "Bilder",
    "audio": "Audio",
    "tools": "Werkzeuge",
}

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

#: Namensbestandteile, die auf Bildverständnis (Vision) hindeuten.
_VISION_HINTS = (
    "llava",
    "vision",
    "minicpm-v",
    "moondream",
    "bakllava",
    "internvl",
    "smolvlm",
    "qwen2.5-vl",
    "qwen2-vl",
    "qwen-vl",
    "qwen3-vl",
    "pixtral",
    "gemma3",
    "gemma-3",
    "phi-3.5-vision",
    "phi4-multimodal",
    "gpt-4o",
    "gpt-4.1",
    "gpt-4-turbo",
    "gpt-5",
    "o4",
    "claude-3",
    "claude-4",
    "claude-sonnet",
    "claude-opus",
    "claude-haiku",
    "gemini",
    "llama3.2-vision",
    "llama-3.2-vision",
)

#: Namensbestandteile, die auf Audioverständnis hindeuten.
_AUDIO_HINTS = ("qwen2-audio", "qwen-audio", "ultravox", "audio", "omni")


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


def _normalize_capabilities(values: object) -> list[str]:
    """Fähigkeiten normalisieren (immer ``text`` enthalten, feste Reihenfolge)."""
    found: set[str] = {"text"}
    if isinstance(values, (list, tuple, set)):
        for item in values:
            key = str(item).strip().lower()
            if key in CAPABILITY_LABELS:
                found.add(key)
            # Ollama meldet z. B. "completion"/"tools"/"vision".
            if key in {"completion", "chat"}:
                found.add("text")
    return [key for key in CAPABILITY_ORDER if key in found]


def model_capabilities(
    provider_type: str,
    model: str,
    *,
    reported: object | None = None,
) -> list[str]:
    """Fähigkeiten eines Modells bestimmen.

    ``reported`` (z. B. aus Ollamas ``/api/show``) hat Vorrang; sonst wird der
    Modellname heuristisch ausgewertet. ``text`` ist immer dabei.
    """
    if isinstance(reported, (list, tuple, set)) and len(reported) > 0:
        return _normalize_capabilities(reported)
    name = (model or "").strip().lower()
    caps = {"text"}
    if any(hint in name for hint in _VISION_HINTS):
        caps.add("vision")
    if any(hint in name for hint in _AUDIO_HINTS):
        caps.add("audio")
    return [key for key in CAPABILITY_ORDER if key in caps]


def annotate_models(provider_type: str, models: list[str]) -> list[dict[str, object]]:
    """Ergänzt jedes Modell um ``strength`` (Stärke), ``note`` und ``capabilities``.

    ``installed`` ist hier immer ``True`` – diese Liste kommt direkt vom
    Provider (bei Ollama aus ``/api/tags``), die Modelle sind also vorhanden.
    """
    annotated: list[dict[str, object]] = []
    for model in models:
        strength, note = _lookup(provider_type, model)
        annotated.append(
            {
                "id": model,
                "strength": strength,
                "note": note,
                "installed": True,
                "capabilities": model_capabilities(provider_type, model),
            }
        )
    order = {value: index for index, value in enumerate(STRENGTH_ORDER)}
    annotated.sort(key=lambda item: (order.get(str(item["strength"]), len(order)), str(item["id"])))
    return annotated


def suggested_models(provider_type: str, limit: int = 8) -> list[dict[str, object]]:
    """Vorschlagsliste (falls der Provider keine Modelle meldet).

    ``installed=False``: Diese Modelle sind **nicht** als vorhanden bestätigt –
    sie stammen nur aus dem Katalog und müssen ggf. erst geladen werden.
    """
    entries = _catalog_for(provider_type)[:limit]
    return [
        {
            "id": model,
            "strength": strength,
            "note": note,
            "installed": False,
            "capabilities": model_capabilities(provider_type, model),
        }
        for model, strength, note in entries
    ]


__all__ = [
    "CAPABILITY_LABELS",
    "CAPABILITY_ORDER",
    "STRENGTH_ORDER",
    "annotate_models",
    "model_capabilities",
    "suggested_models",
]
