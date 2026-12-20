"""Optionale LLM-Nachbearbeitung des Transkripts.

Korrigiert nach der Spracherkennung Zeichensetzung, Groß-/Kleinschreibung und
offensichtliche Erkennungsfehler – **ohne** Inhalte zu verändern. Das ist
bewusst konservativ: Der Prompt verbietet das Hinzufügen/Entfernen von Inhalten,
und der Rückweg ist robust (stimmt die Zeilenzahl nicht, bleibt der Originaltext).

Standardmässig ist die Nachbearbeitung aus (``stt_postprocess``), weil sie je
nach Modell/Provider deutlich Zeit kostet.
"""

from __future__ import annotations

import logging
import re

from ..config import Settings
from ..engines.base import TranscriptSegment
from ..llm import ChatMessage, LLMError, LLMRouter, is_local_llm_url

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "Du korrigierst ein maschinell erzeugtes Transkript. Ändere ausschliesslich "
    "Zeichensetzung, Gross-/Kleinschreibung und offensichtliche Erkennungsfehler. "
    "Entferne keine Inhalte, füge nichts hinzu und ändere keine Namen, Zahlen oder "
    "Fachbegriffe. Antworte mit genau einer Zeile je Eingabezeile, in derselben "
    "Reihenfolge, im Format 'N| Text' – ohne Kommentare oder Erklärungen."
)

_LINE = re.compile(r"^\s*(\d+)\s*[|.):\-]\s?(.*)$")


def _build_prompt(batch: list[tuple[int, str]], custom: str) -> str:
    lines = [f"{index + 1}| {text}" for index, (_offset, text) in enumerate(batch)]
    instruction = custom.strip() or "Korrigiere die folgenden Transkript-Zeilen:"
    return instruction + "\n\n" + "\n".join(lines)


def _parse_response(response: str, size: int) -> dict[int, str]:
    """Antwort in ``{index: text}`` wandeln; fehlende Zeilen bleiben offen."""
    parsed: dict[int, str] = {}
    for raw_line in (response or "").splitlines():
        match = _LINE.match(raw_line)
        if not match:
            continue
        number = int(match.group(1)) - 1
        if 0 <= number < size:
            parsed[number] = match.group(2).strip()
    return parsed


async def postprocess_segments(
    llm: LLMRouter,
    settings: Settings,
    segments: list[TranscriptSegment],
    *,
    language: str = "",
) -> int:
    """Transkript-Segmente per LLM nachbearbeiten. Rückgabe: geänderte Anzahl.

    Es werden nur Segmente mit Text und höchstens ``stt_postprocess_max_segments``
    verarbeitet (Schutz vor Endlosläufen bei sehr langen Aufnahmen). Fehler sind
    nie fatal – im Zweifel bleibt der Originaltext stehen.
    """
    limit = max(1, int(settings.stt_postprocess_max_segments))
    targets = [
        (offset, segment)
        for offset, segment in enumerate(segments)
        if str(segment.text or "").strip()
    ][:limit]
    if not targets:
        return 0

    # Remote-LLM nur mit ausdrücklicher Freigabe (Transkripte verlassen sonst den Rechner).
    info = llm.info(None)
    if info.url:
        allowed, reason = is_local_llm_url(
            info.url, allow_remote=settings.allow_remote_llm
        )
        if not allowed:
            logger.warning("KI-Nachbearbeitung übersprungen: %s", reason)
            return 0

    batch_size = max(1, int(settings.stt_postprocess_batch_size))
    model = llm.default_model(None) or None
    language_hint = (
        f"\nDie Sprache ist: {language}." if language else ""
    )
    system = SYSTEM_PROMPT + language_hint
    changed = 0

    for start in range(0, len(targets), batch_size):
        chunk = targets[start : start + batch_size]
        batch = [(offset, str(segment.text)) for offset, segment in chunk]
        prompt = _build_prompt(batch, settings.stt_postprocess_prompt)
        try:
            response = await llm.chat(
                [
                    ChatMessage(role="system", content=system),
                    ChatMessage(role="user", content=prompt),
                ],
                model=model,
            )
        except LLMError as exc:
            logger.warning("KI-Nachbearbeitung fehlgeschlagen: %s", exc)
            return changed
        except Exception as exc:  # noqa: BLE001 - Nachbearbeitung ist optional
            logger.warning("KI-Nachbearbeitung fehlgeschlagen (%s)", type(exc).__name__)
            return changed

        corrected = _parse_response(response, len(batch))
        for index, (offset, segment) in enumerate(chunk):
            new_text = corrected.get(index)
            if new_text and new_text != segment.text:
                segment.text = new_text
                changed += 1
    if changed:
        logger.info("KI-Nachbearbeitung: %d Segment(e) angepasst.", changed)
    return changed


__all__ = ["SYSTEM_PROMPT", "postprocess_segments"]
