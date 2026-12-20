"""Sprach-Erkennung: Kanonische Codes, Whisper-Mapping und Dialekt-Heuristik.

Whisper kennt **kein** ``gsw``: Schweizerdeutsch wird als Deutsch transkribiert.
Smemo bildet das ab, indem ``gsw`` auf ``de`` plus einen Mundart-Prompt zeigt und
die Dialekt-Erkennung zusätzlich über typische Wortmarker im Transkript läuft.
"""

from __future__ import annotations

import re

# Anzeigenamen (ISO 639-1 bzw. gsw für Schweizerdeutsch)
LANGUAGE_LABELS: dict[str, str] = {
    "de": "Deutsch",
    "gsw": "Schweizerdeutsch",
    "en": "Englisch",
    "fr": "Französisch",
    "it": "Italienisch",
    "es": "Spanisch",
    "pt": "Portugiesisch",
    "nl": "Niederländisch",
    "pl": "Polnisch",
    "tr": "Türkisch",
    "ru": "Russisch",
    "uk": "Ukrainisch",
    "zh": "Chinesisch",
    "ja": "Japanisch",
    "ar": "Arabisch",
}

# Schreibweisen, die auf denselben Code zeigen (leer = automatisch erkennen)
ALIASES: dict[str, str] = {
    "": "",
    "auto": "",
    "automatisch": "",
    "automatic": "",
    "none": "",
    "unknown": "",
    "de": "de",
    "deu": "de",
    "ger": "de",
    "gsw": "gsw",
    "de-ch": "gsw",
    "de_ch": "gsw",
    "dech": "gsw",
    "ch": "gsw",
    "schweizerdeutsch": "gsw",
    "schwiizerduetsch": "gsw",
    "schwiizerdütsch": "gsw",
    "swiss german": "gsw",
    "swiss": "gsw",
    "en": "en",
    "eng": "en",
    "fr": "fr",
    "fra": "fr",
    "fre": "fr",
    "it": "it",
    "ita": "it",
    "es": "es",
    "spa": "es",
    "pt": "pt",
    "por": "pt",
    "nl": "nl",
    "nld": "nl",
    "pl": "pl",
    "pol": "pl",
    "tr": "tr",
    "tur": "tr",
    "ru": "ru",
    "rus": "ru",
    "uk": "uk",
    "ukr": "uk",
    "zh": "zh",
    "zho": "zh",
    "ja": "ja",
    "jpn": "ja",
    "ar": "ar",
    "ara": "ar",
}

# Whisper-Sprachcode je Smemo-Code (gsw -> de, weil Whisper gsw nicht kennt)
WHISPER_LANGUAGE: dict[str, str] = {"gsw": "de"}

# Prompt-Hinweis, damit Whisper Mundart eher in Lautschrift/Original notiert.
SWISS_PROMPT = (
    "Schweizerdeutsch (Mundart). Beispiel: «Grüezi, wie gaht's? Mir händ hüt öppis "
    "Bsunderes beredet, das isch nöd eifach gsi.»"
)

# Starke Mundart-Marker (bewusst konservativ gewählt, um Hochdeutsch nicht zu treffen)
SWISS_MARKERS: frozenset[str] = frozenset(
    """
    nöd nid isch bisch gsi gsii gseit gits öppis öpper chunnt chunt chönd chönt
    muesch mues müesst gäll grüezi grüessech mersi amigs susch sösch eifach viu
    hüt geschter morn zmorge znacht züri bärn basel luzern chind chli chlii chopf
    huere seich tschutt gopfertami hätti hetti wetti wöu chönnti muessti geng
    niene uf uffe abe füre use inne zäme zeme lueg lueget lose ghörsch chum
    chumet gönd gönd gaht gahsch händ hät chöi chöi wölle wöt hüt
    """.split()
)

SWISS_THRESHOLD = 0.5
_WORD = re.compile(r"[A-Za-zÄÖÜäöüß]+")


def normalize_language(value: str | None) -> str:
    """Sprachcode vereinheitlichen (``""`` = automatisch erkennen)."""
    text = (value or "").strip().lower().replace("_", "-")
    if not text:
        return ""
    if text in ALIASES:
        return ALIASES[text]
    compact = text.replace("-", "")
    if compact in ALIASES:
        return ALIASES[compact]
    # Unbekannte Codes werden verworfen (sonst reicht Whisper sie an ein
    # unbekanntes Sprach-Token weiter). Unterstützt sind die Codes aus
    # ``LANGUAGE_LABELS``.
    if compact in LANGUAGE_LABELS:
        return compact
    return ""


def label(code: str | None) -> str:
    key = (code or "").strip().lower()
    if not key:
        return "automatisch"
    return LANGUAGE_LABELS.get(key, key.upper())


def whisper_language(code: str | None) -> str | None:
    """Code für Whisper (``None`` = automatische Erkennung)."""
    key = normalize_language(code)
    if not key:
        return None
    return WHISPER_LANGUAGE.get(key, key)


def initial_prompt(code: str | None, custom: str | None = None) -> str | None:
    """Startprompt für Whisper: Mundart-Hinweis und/oder eigene Fachbegriffe.

    ``custom`` (``whisper_initial_prompt``) hilft Whisper bei Eigennamen,
    Fachbegriffen und Schreibweisen der jeweiligen Domäne. Ohne ``custom`` bleibt
    das Verhalten unverändert (nur Schweizerdeutsch erhält einen Prompt).
    """
    key = normalize_language(code)
    parts: list[str] = []
    if key == "gsw":
        parts.append(SWISS_PROMPT)
    if custom and custom.strip():
        parts.append(custom.strip())
    return " ".join(parts) if parts else None


def dialect_markers(text: str | None) -> list[str]:
    """Typische Mundart-Wörter im Transkript (Reihenfolge wie im Text)."""
    words = [word.lower() for word in _WORD.findall(text or "")]
    return [word for word in words if word in SWISS_MARKERS]


def dialect_score(text: str | None) -> float:
    """0..1 – wie deutlich der Text nach Schweizerdeutsch klingt."""
    words = _WORD.findall(text or "")
    if len(words) < 3:
        return 0.0
    hits = len(dialect_markers(text))
    if hits == 0:
        return 0.0
    reference = max(4.0, len(words) * 0.04)
    return round(min(1.0, hits / reference), 3)


def build_report(
    *,
    requested: str = "",
    probabilities: dict[str, float] | None = None,
    texts: list[str] | None = None,
    tracks: dict[str, dict[str, float]] | None = None,
    whisper_used: str | None = None,
) -> dict:
    """Sprachbericht einer Aufnahme (Sprachen + Dialekt-Einschätzung)."""
    requested_code = normalize_language(requested)
    values = {
        normalize_language(code) or (code or "").strip().lower(): float(probability or 0.0)
        for code, probability in (probabilities or {}).items()
        if float(probability or 0.0) > 0
    }
    ranked = sorted(values.items(), key=lambda item: item[1], reverse=True)
    transcript = " ".join(text for text in (texts or []) if text)
    hits = dialect_markers(transcript)
    score = dialect_score(transcript)
    top_code = ranked[0][0] if ranked else ""
    resolved = requested_code or top_code
    german_context = requested_code in {"de", "gsw"} or top_code == "de" or resolved == "de"
    swiss = bool(german_context and score >= SWISS_THRESHOLD)
    if swiss:
        resolved = "gsw"
    return {
        "requested": requested_code,
        "resolved": resolved,
        "label": label(resolved) if resolved else "unbekannt",
        "whisper_language": whisper_language(resolved) if whisper_used is None else whisper_used,
        "languages": [
            {"code": code, "label": label(code), "probability": round(probability, 3)}
            for code, probability in ranked[:5]
        ],
        "dialect": {"score": score, "swiss": swiss, "markers": hits[:12]},
        "tracks": {
            role: {
                (normalize_language(code) or code): round(float(value), 3)
                for code, value in probs.items()
            }
            for role, probs in (tracks or {}).items()
        },
    }


def describe_report(report: dict) -> str:
    """Kurztext für Ereignis-Liste und Protokoll."""
    resolved = str(report.get("resolved") or "")
    parts = [label(resolved) if resolved else "unbekannt"]
    if report.get("dialect", {}).get("swiss"):
        parts.append(f"Mundart-Marker: {len(report['dialect'].get('markers') or [])}")
    languages = report.get("languages") or []
    if languages:
        share = ", ".join(
            f"{item['label']} {round(float(item['probability']) * 100)} %"
            for item in languages[:3]
        )
        parts.append(share)
    return " · ".join(parts)


__all__ = [
    "ALIASES",
    "LANGUAGE_LABELS",
    "SWISS_MARKERS",
    "SWISS_PROMPT",
    "SWISS_THRESHOLD",
    "build_report",
    "describe_report",
    "dialect_markers",
    "dialect_score",
    "initial_prompt",
    "label",
    "normalize_language",
    "whisper_language",
]
