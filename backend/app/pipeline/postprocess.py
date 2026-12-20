"""Optionale LLM-Nachbearbeitung des Transkripts.

Korrigiert nach der Spracherkennung Zeichensetzung, Groß-/Kleinschreibung und
offensichtliche Erkennungsfehler – **ohne** Inhalte zu verändern. Das ist
bewusst konservativ: Der Prompt verbietet das Hinzufügen/Entfernen von Inhalten,
und der Rückweg ist robust (stimmt die Zeilenzahl nicht, bleibt der Originaltext).

Standardmässig ist die Nachbearbeitung an (``stt_postprocess``). Weil sie je
nach Modell/Provider deutlich Zeit kostet, lässt sie sich pro Aufnahme
abschalten (Web-UI: Häkchen „KI-Nachbearbeitung“).
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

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

SPEAKER_SYSTEM_PROMPT = (
    "Du hilfst, ein Gesprächstranskript zu verstehen. Du bekommst Abschnitte im "
    "Format '[Nummer] Schlüssel: Text' (Schlüssel wie S1, S2 …) und eine Liste der "
    "Sprecher-Schlüssel. Bestimme – ausschliesslich aus dem Inhalt – möglichst:\n"
    "- den Namen einer Person, wenn sie im Gespräch genannt oder angesprochen wird,\n"
    "- ihre Rolle im Gespräch (z. B. 'Kurs Teilnehmerin', 'Kursleitung', 'Moderation'),\n"
    "- ob zwei Schlüssel dieselbe Person sind (gleiche Stimme/Person) und "
    "zusammengeführt werden sollten,\n"
    "- ob ein einzelner Abschnitt offensichtlich der falschen Person zugeordnet ist "
    "(z. B. wenn jemand direkt angesprochen wird) und einem anderen Schlüssel gehört.\n"
    "Erfinde keine Namen und ändere niemals den Text. Gib zu jedem Vorschlag eine "
    "Sicherheit zwischen 0 und 1 an (confidence). Antworte ausschliesslich mit "
    "einem JSON-Objekt, ohne Erklärungen, im Format:\n"
    '{"speakers":[{"key":"S1","name":"Sophie","role":"Kurs Teilnehmerin",'
    '"confidence":0.9}],"merges":[{"from":"S5","to":"S1","confidence":0.8}],'
    '"reassign":[{"line":12,"to":"S2","confidence":0.85}]}\n'
    "Lass Felder weg, wenn du unsicher bist; 'name' darf leer bleiben, wenn nur "
    "die Rolle klar ist."
)

TITLE_SYSTEM_PROMPT = (
    "Du erfindest einen kurzen, prägnanten Titel für ein Gespräch. Antworte mit "
    "genau einer Zeile: nur den Titel (3–8 Wörter), ohne Anführungszeichen, ohne "
    "abschliessenden Punkt und ohne Präfix wie „Titel:“. Keine Erklärungen."
)

_LINE = re.compile(r"^\s*(\d+)\s*[|.):\-]\s?(.*)$")


def remote_block_reason(
    llm: LLMRouter, settings: Settings, provider: str | None
) -> str:
    """Blockier-Grund für ein Remote-LLM oder ``""`` (erlaubt/lokal).

    Remote-Endpunkte bleiben nur mit ausdrücklicher Freigabe nutzbar, damit
    Transkripte standardmässig lokal verarbeitet werden.
    """
    info = llm.info(provider)
    if not info.url:
        return ""
    allowed, reason = is_local_llm_url(info.url, allow_remote=settings.allow_remote_llm)
    return "" if allowed else reason


def _remote_blocked(
    llm: LLMRouter, settings: Settings, provider: str | None
) -> str:
    """Wie :func:`remote_block_reason`, protokolliert den Grund aber als Warnung."""
    reason = remote_block_reason(llm, settings, provider)
    if reason:
        logger.warning("KI-Nachbearbeitung übersprungen: %s", reason)
    return reason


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
    model: str = "",
    provider: str | None = None,
) -> int:
    """Transkript-Segmente per LLM nachbearbeiten. Rückgabe: geänderte Anzahl.

    Es werden nur Segmente mit Text und höchstens ``stt_postprocess_max_segments``
    verarbeitet (Schutz vor Endlosläufen bei sehr langen Aufnahmen). Fehler sind
    nie fatal – im Zweifel bleibt der Originaltext stehen. ``model``/``provider``
    erlauben ein eigenes Modell nur für die Nachbearbeitung (leer = Standard).
    """
    limit = max(1, int(settings.stt_postprocess_max_segments))
    targets = [
        (offset, segment)
        for offset, segment in enumerate(segments)
        if str(segment.text or "").strip()
    ][:limit]
    if not targets:
        return 0

    if _remote_blocked(llm, settings, provider):
        return 0

    batch_size = max(1, int(settings.stt_postprocess_batch_size))
    resolved_model = (model or "").strip() or llm.default_model(provider) or None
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
                provider=provider,
                model=resolved_model,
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


# --- Sprecher-Nachbearbeitung (wer sagt was, Namen, Rollen, Zusammenführen) --

@dataclass(slots=True)
class SpeakerRefinement:
    """Ergebnis der Sprecher-Nachbearbeitung (noch nicht angewendet)."""

    speakers: list[dict] = field(default_factory=list)
    merges: list[dict] = field(default_factory=list)
    reassignments: list[dict] = field(default_factory=list)
    #: Grund, warum nichts ermittelt wurde (blockiert/Fehler) – für UI/Events.
    notice: str = ""

    @property
    def empty(self) -> bool:
        return not self.speakers and not self.merges and not self.reassignments


def _extract_json(text: str) -> dict:
    """Erstes JSON-Objekt aus einer Antwort holen (tolerant gegen Code-Fences)."""
    raw = (text or "").strip()
    if not raw:
        return {}
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z0-9]*\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw).strip()
    start = raw.find("{")
    end = raw.rfind("}")
    if start == -1 or end == -1 or end <= start:
        return {}
    try:
        parsed = json.loads(raw[start : end + 1])
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _clamp_confidence(value: object) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0
    if number > 1.0 and number <= 100.0:  # Modelle liefern teils Prozent.
        number /= 100.0
    return max(0.0, min(1.0, number))


def parse_refinement(
    response: str, valid_keys: set[str], line_count: int = 0
) -> SpeakerRefinement:
    """LLM-Antwort in ein sauberes :class:`SpeakerRefinement` wandeln."""
    payload = _extract_json(response)
    result = SpeakerRefinement()
    speakers = payload.get("speakers")
    if isinstance(speakers, list):
        for entry in speakers:
            if not isinstance(entry, dict):
                continue
            key = str(entry.get("key") or "").strip().upper()
            if key not in valid_keys:
                continue
            name = str(entry.get("name") or "").strip()[:80]
            role = str(entry.get("role") or "").strip()[:80]
            if not name and not role:
                continue
            result.speakers.append(
                {
                    "key": key,
                    "name": name,
                    "role": role,
                    "confidence": _clamp_confidence(entry.get("confidence")),
                }
            )
    merges = payload.get("merges")
    if isinstance(merges, list):
        for entry in merges:
            if not isinstance(entry, dict):
                continue
            source = str(entry.get("from") or entry.get("source") or "").strip().upper()
            target = str(entry.get("to") or entry.get("target") or "").strip().upper()
            if source not in valid_keys or target not in valid_keys or source == target:
                continue
            result.merges.append(
                {
                    "from": source,
                    "to": target,
                    "confidence": _clamp_confidence(entry.get("confidence")),
                }
            )
    reassign = payload.get("reassign")
    if isinstance(reassign, list) and line_count > 0:
        for entry in reassign:
            if not isinstance(entry, dict):
                continue
            target = str(entry.get("to") or entry.get("key") or "").strip().upper()
            try:
                line = int(entry.get("line") or entry.get("index") or 0)
            except (TypeError, ValueError):
                continue
            if target not in valid_keys or not 1 <= line <= line_count:
                continue
            result.reassignments.append(
                {
                    "line": line,
                    "to": target,
                    "confidence": _clamp_confidence(entry.get("confidence")),
                }
            )
    return result


def _build_speaker_prompt(
    rows: list[dict], clusters: list[dict], *, limit: int, max_chars: int
) -> tuple[str, list[dict]]:
    keys: list[str] = []
    for cluster in clusters:
        key = str(cluster.get("cluster_key") or "").strip().upper()
        if key and key not in keys:
            keys.append(key)
    lines: list[str] = []
    used_rows: list[dict] = []
    used = 0
    for row in rows:
        text = str(row.get("text") or "").strip()
        key = str(row.get("speaker_key") or "").strip().upper()
        if not text or not key:
            continue
        if len(lines) >= limit or used + len(text) > max_chars:
            break
        lines.append(f"[{len(lines) + 1}] {key}: {text}")
        used_rows.append(row)
        used += len(text)
    header = "Sprecher-Schlüssel: " + ", ".join(keys)
    return header + "\n\n" + "\n".join(lines), used_rows


async def analyze_speakers_llm(
    llm: LLMRouter,
    settings: Settings,
    *,
    rows: list[dict],
    clusters: list[dict],
    language: str = "",
    model: str = "",
    provider: str | None = None,
    custom_prompt: str = "",
) -> SpeakerRefinement:
    """Transkript per LLM auf Namen/Rollen/zusammengehörige Stimmen prüfen.

    Rein lesend: das Ergebnis wird **nicht** angewendet. Fehler sind nie fatal.
    """
    valid_keys = {
        str(cluster.get("cluster_key") or "").strip().upper()
        for cluster in clusters
        if str(cluster.get("cluster_key") or "").strip()
    }
    if not valid_keys or not rows:
        return SpeakerRefinement()
    blocked = _remote_blocked(llm, settings, provider)
    if blocked:
        return SpeakerRefinement(notice=f"Remote-LLM blockiert: {blocked}")

    prompt, used_rows = _build_speaker_prompt(
        rows,
        clusters,
        limit=max(1, int(settings.stt_postprocess_max_segments)),
        max_chars=max(1000, int(settings.transcript_max_chars)),
    )
    if custom_prompt.strip():
        prompt = custom_prompt.strip() + "\n\n" + prompt
    language_hint = f"\nDie Sprache ist: {language}." if language else ""
    system = SPEAKER_SYSTEM_PROMPT + language_hint
    resolved_model = (model or "").strip() or llm.default_model(provider) or None
    try:
        response = await llm.chat(
            [
                ChatMessage(role="system", content=system),
                ChatMessage(role="user", content=prompt),
            ],
            provider=provider,
            model=resolved_model,
        )
    except LLMError as exc:
        logger.warning("Sprecher-Nachbearbeitung fehlgeschlagen: %s", exc)
        return SpeakerRefinement(notice=f"LLM-Fehler: {exc}")
    except Exception as exc:  # noqa: BLE001 - Nachbearbeitung ist optional
        logger.warning("Sprecher-Nachbearbeitung fehlgeschlagen (%s)", type(exc).__name__)
        return SpeakerRefinement(notice=f"LLM-Fehler ({type(exc).__name__})")
    result = parse_refinement(response, valid_keys, len(used_rows))
    # Zeilennummern der Antwort auf konkrete Segment-IDs abbilden.
    mapped: list[dict] = []
    for item in result.reassignments:
        row = used_rows[item["line"] - 1]
        segment_id = row.get("id")
        if segment_id is None:
            continue
        mapped.append(
            {"segment_id": segment_id, "to": item["to"], "confidence": item["confidence"]}
        )
    result.reassignments = mapped
    return result


# --- Titelvorschlag ---------------------------------------------------------

def _clean_title(response: str) -> str:
    """Erste sinnvolle Zeile einer Antwort als Titel aufbereiten (leer = keiner)."""
    for raw in (response or "").splitlines():
        line = raw.strip().strip("\"'“”„«»").strip()
        line = re.sub(r"^(titel|title)\s*[:\-–]\s*", "", line, flags=re.IGNORECASE).strip()
        if line:
            return line.strip(" .")[:120]
    return ""


async def suggest_title(
    llm: LLMRouter,
    settings: Settings,
    rows: list[dict],
    *,
    language: str = "",
    model: str = "",
    provider: str | None = None,
) -> str:
    """Aus dem Transkript einen Titel vorschlagen (nur Text, wird nicht gesetzt).

    Fehler sind nie fatal – im Zweifel kommt ein leerer String zurück.
    """
    if _remote_blocked(llm, settings, provider):
        return ""
    limit = max(200, int(settings.transcript_max_chars))
    lines: list[str] = []
    used = 0
    for row in rows:
        text = str(row.get("text") or "").strip()
        if not text:
            continue
        speaker = str(row.get("speaker_label") or "").strip()
        line = f"{speaker}: {text}" if speaker else text
        if used + len(line) > limit:
            break
        lines.append(line)
        used += len(line)
    if not lines:
        return ""
    language_hint = f"\nDie Sprache ist: {language}." if language else ""
    resolved_model = (model or "").strip() or llm.default_model(provider) or None
    try:
        response = await llm.chat(
            [
                ChatMessage(role="system", content=TITLE_SYSTEM_PROMPT + language_hint),
                ChatMessage(role="user", content="\n".join(lines)),
            ],
            provider=provider,
            model=resolved_model,
        )
    except LLMError as exc:
        logger.warning("Titelvorschlag fehlgeschlagen: %s", exc)
        return ""
    except Exception as exc:  # noqa: BLE001 - Titelvorschlag ist optional
        logger.warning("Titelvorschlag fehlgeschlagen (%s)", type(exc).__name__)
        return ""
    return _clean_title(response)


__all__ = [
    "SPEAKER_SYSTEM_PROMPT",
    "SYSTEM_PROMPT",
    "TITLE_SYSTEM_PROMPT",
    "SpeakerRefinement",
    "analyze_speakers_llm",
    "parse_refinement",
    "postprocess_segments",
    "suggest_title",
]
