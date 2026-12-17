"""LLM-Auswertung: Prompt bauen, Modell aufrufen, Ergebnis persistieren."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from .. import repository as repo
from ..config import Settings
from ..db import Database
from ..llm import ChatMessage, LLMError, LLMRouter, is_local_llm_url
from ..prompts import load_prompts, render_prompt
from ..utils import human_duration, ms_to_timestamp, utcnow_iso

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = (
    "Du bist ein präziser Assistent für Besprechungsnotizen. "
    "Du erhältst ein maschinell erzeugtes Transkript und antwortest ausschließlich "
    "auf Basis dieses Transkripts. Erfinde keine Fakten."
)


class AnalysisService:
    def __init__(self, settings: Settings, db: Database, llm: LLMRouter) -> None:
        self.settings = settings
        self.db = db
        self.llm = llm
        self._tasks: set[asyncio.Task] = set()

    # -- API -----------------------------------------------------------------
    async def create(
        self,
        session_id: str,
        template_key: str,
        *,
        model: str | None = None,
        provider: str | None = None,
        schedule: bool = True,
    ) -> dict[str, Any]:
        session = repo.get_session(self.db, session_id)
        if session is None:
            raise KeyError("Session nicht gefunden.")
        templates = load_prompts(self.db)
        template = templates.get(template_key)
        if template is None:
            raise KeyError(f"Unbekanntes Prompt-Template '{template_key}'.")

        # Reihenfolge: explizite Auswahl > Template-Vorgabe > Standard-Provider
        provider_name = self.llm.resolve_name(provider or template.provider or None)
        info = self.llm.info(provider_name)
        if info.url:
            allowed, reason = is_local_llm_url(
                info.url, allow_remote=self.settings.allow_remote_llm
            )
            if not allowed:
                raise LLMError(reason)
        active_model = (model or template.model or "").strip() or self.llm.default_model(
            provider_name
        )
        analysis = repo.create_analysis(
            self.db,
            session_id=session_id,
            template_key=template_key,
            title=template.title,
            model=active_model,
            provider=provider_name,
        )
        repo.update_session(
            self.db, session_id, stage_message=f"KI-Auswertung läuft ({template.title}) ..."
        )
        logger.info(
            "KI-Auswertung angefordert (Session %s, Template %s, Provider %s, Modell %s)",
            session_id,
            template_key,
            provider_name,
            active_model,
        )
        if schedule:
            task = asyncio.create_task(self.run(analysis["id"]))
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)
        return analysis

    async def run(self, analysis_id: str) -> None:
        started = time.monotonic()
        analysis = repo.get_analysis(self.db, analysis_id)
        if analysis is None:
            return
        session_id = analysis["session_id"]
        try:
            session = repo.get_session(self.db, session_id)
            if session is None:
                raise LLMError("Session wurde gelöscht.")
            segments = repo.list_segments(self.db, session_id)
            if not segments:
                raise LLMError("Kein Transkript vorhanden – bitte zuerst transkribieren.")
            template = load_prompts(self.db).get(analysis["template_key"])
            if template is None:
                raise LLMError(f"Prompt-Template '{analysis['template_key']}' nicht gefunden.")
            context = self._context(session, segments)
            context["transcript"] = self._transcript(segments)
            prompt = render_prompt(template, context)
            logger.info(
                "KI-Auswertung %s gestartet (Session %s, Provider %s, Modell %s, "
                "Prompt %s Zeichen)",
                analysis_id,
                session_id,
                analysis.get("provider") or "-",
                analysis.get("model") or "-",
                len(prompt),
            )
            content = await self.llm.chat(
                [
                    ChatMessage(role="system", content=SYSTEM_PROMPT),
                    ChatMessage(role="user", content=prompt),
                ],
                provider=analysis["provider"] or None,
                model=analysis["model"] or None,
            )
        except (LLMError, KeyError) as exc:
            # Auch in die Logdatei (/logs): genau hier steht die Ursache für
            # Timeouts (z. B. ReadTimeout nach SMEMO_OLLAMA_TIMEOUT_SECONDS).
            logger.warning(
                "KI-Auswertung %s fehlgeschlagen (Session %s, Provider %s, Modell %s): %s",
                analysis_id,
                session_id,
                analysis.get("provider") or "-",
                analysis.get("model") or "-",
                exc,
            )
            repo.finish_analysis(
                self.db,
                analysis_id,
                status="failed",
                error=str(exc),
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            repo.update_session(self.db, session_id, stage_message="")
            repo.add_event(self.db, session_id, f"LLM-Auswertung fehlgeschlagen: {exc}", "error")
            return
        except Exception as exc:  # noqa: BLE001 - Job darf den Server nicht killen
            logger.exception("Unerwarteter Fehler bei der LLM-Auswertung")
            repo.finish_analysis(
                self.db,
                analysis_id,
                status="failed",
                error=f"Unerwarteter Fehler: {exc}",
                duration_ms=int((time.monotonic() - started) * 1000),
            )
            repo.update_session(self.db, session_id, stage_message="")
            return

        repo.finish_analysis(
            self.db,
            analysis_id,
            status="completed",
            content=content,
            duration_ms=int((time.monotonic() - started) * 1000),
        )
        repo.update_session(self.db, session_id, stage_message="")
        repo.add_event(self.db, session_id, f"Auswertung '{template.title}' fertig.")
        logger.info(
            "KI-Auswertung %s fertig in %.1f s", analysis_id, time.monotonic() - started
        )

    # -- Helfer --------------------------------------------------------------
    def _context(self, session: dict[str, Any], segments: list[dict[str, Any]]) -> dict[str, str]:
        speakers = sorted({segment["speaker_label"] for segment in segments if segment["speaker_label"]})
        return {
            "title": session.get("title") or "Ohne Titel",
            "date": (session.get("created_at") or utcnow_iso())[:10],
            "duration": human_duration(session.get("duration_ms") or 0),
            "participants": ", ".join(speakers) if speakers else "nicht genannt",
            "language": (session.get("language") or self.settings.whisper_language or "auto"),
        }

    def _transcript(self, segments: list[dict[str, Any]]) -> str:
        lines = []
        for segment in segments:
            speaker = segment.get("speaker_label") or "Sprecher"
            lines.append(
                f"[{ms_to_timestamp(segment['start_ms'])}] {speaker}: {segment['text']}"
            )
        text = "\n".join(lines)
        limit = max(2000, self.settings.transcript_max_chars)
        if len(text) > limit:
            head = text[: int(limit * 0.75)]
            tail = text[-int(limit * 0.2) :]
            text = f"{head}\n\n[... Transkript aus Platzgründen gekürzt ...]\n\n{tail}"
        return text
