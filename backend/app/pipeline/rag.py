"""RAG (Plan 03): Transkript-Segmente einbetten und relevante Stellen abrufen.

Alles lokal (Ollama-Embeddings). Vektoren werden versiegelt in der DB abgelegt;
die Suche ist brute-force über die eigenen (und ausgewählten) Segmente.
"""

from __future__ import annotations

import base64
from typing import Any

import numpy as np

from .. import repository as repo
from ..config import Settings
from ..db import Database
from ..llm import LLMRouter
from ..utils import ms_to_timestamp


def encode_vector(vector: list[float]) -> str:
    array = np.asarray(vector, dtype=np.float32)
    return base64.b64encode(array.tobytes()).decode("ascii")


def decode_vector(value: str) -> np.ndarray:
    raw = base64.b64decode(str(value).encode("ascii"))
    return np.frombuffer(raw, dtype=np.float32)


def _normalize(vector: np.ndarray) -> np.ndarray:
    norm = float(np.linalg.norm(vector)) or 1.0
    return vector / norm


class RAGService:
    def __init__(self, settings: Settings, db: Database, llm: LLMRouter) -> None:
        self.settings = settings
        self.db = db
        self.llm = llm

    @property
    def enabled(self) -> bool:
        return bool(self.settings.rag_enabled)

    @property
    def model(self) -> str:
        return (self.settings.rag_embedding_model or "").strip()

    async def index_session(
        self, session_id: str, *, provider: str | None = None, model: str | None = None
    ) -> dict[str, Any]:
        segments = repo.list_segments(self.db, session_id)
        used = (model or self.model).strip()
        if not segments:
            return {"indexed": 0, "model": used}
        owner = repo.session_owner(self.db, session_id)
        texts = [self._segment_text(segment) for segment in segments]
        vectors = await self.llm.embed(texts, provider=provider, model=model)
        repo.delete_session_embeddings(self.db, session_id, used)
        for segment, vector in zip(segments, vectors, strict=False):
            repo.add_segment_embedding(
                self.db,
                segment_id=int(segment["id"]),
                session_id=session_id,
                owner_id=owner,
                model=used,
                vector_b64=encode_vector(vector),
                dim=len(vector),
            )
        repo.set_index_state(
            self.db, session_id=session_id, model=used, owner_id=owner
        )
        return {"indexed": len(segments), "model": used}

    async def retrieve(
        self,
        question: str,
        *,
        session_ids: list[str],
        owner_id: str | None,
        provider: str | None = None,
        model: str | None = None,
        top_k: int | None = None,
    ) -> list[dict[str, Any]]:
        used = (model or self.model).strip()
        query = await self.llm.embed([question], provider=provider, model=model)
        if not query:
            return []
        query_vec = _normalize(np.asarray(query[0], dtype=np.float32))
        rows = repo.list_segment_embeddings(
            self.db, owner_id=owner_id, model=used, session_ids=session_ids or None
        )
        scored: list[tuple[float, dict[str, Any]]] = []
        for row in rows:
            vector = _normalize(decode_vector(str(row.get("vector") or "")))
            if vector.shape != query_vec.shape:
                continue
            scored.append((float(np.dot(query_vec, vector)), row))
        scored.sort(key=lambda item: item[0], reverse=True)
        count = top_k or self.settings.rag_top_k
        return [self._hit(score, row) for score, row in scored[: max(1, int(count))]]

    def build_context(
        self, hits: list[dict[str, Any]]
    ) -> tuple[str, list[dict[str, Any]]]:
        blocks: list[str] = []
        sources: list[dict[str, Any]] = []
        used = 0
        limit = max(1000, int(self.settings.rag_max_context_chars))
        for hit in hits:
            session = repo.get_session(self.db, str(hit["session_id"])) or {}
            title = str(session.get("title") or "Aufnahme")
            speaker = str(hit.get("speaker") or "Sprecher")
            citation = f"[{title} – {ms_to_timestamp(int(hit.get('start_ms') or 0))} – {speaker}]"
            block = f"{citation}\n{hit.get('text') or ''}"
            if used + len(block) > limit:
                break
            blocks.append(block)
            used += len(block)
            sources.append(
                {
                    "session_id": hit["session_id"],
                    "title": title,
                    "start_ms": int(hit.get("start_ms") or 0),
                    "speaker": speaker,
                    "text": str(hit.get("text") or "")[:300],
                }
            )
        return "\n\n".join(blocks), sources

    def full_context(self, session_ids: list[str]) -> tuple[str, list[dict[str, Any]]]:
        """Volltext-Kontext: die ganzen Transkripte der Aufnahmen (ohne Embeddings).

        Funktioniert mit **jedem** Chat-Modell; die Gesamtlänge wird auf
        ``rag_max_context_chars`` begrenzt.
        """
        blocks: list[str] = []
        sources: list[dict[str, Any]] = []
        used = 0
        limit = max(1000, int(self.settings.rag_max_context_chars))
        for session_id in session_ids:
            session = repo.get_session(self.db, str(session_id))
            if session is None:
                continue
            title = str(session.get("title") or "Aufnahme")
            segments = repo.list_segments(self.db, str(session_id))
            lines = [f"### {title}"]
            for segment in segments:
                speaker = str(segment.get("speaker_label") or "Sprecher")
                lines.append(
                    f"[{ms_to_timestamp(int(segment.get('start_ms') or 0))}] "
                    f"{speaker}: {segment.get('text') or ''}"
                )
            block = "\n".join(lines)
            if used + len(block) > limit:
                block = block[: max(0, limit - used)]
            if not block.strip():
                continue
            blocks.append(block)
            used += len(block)
            sources.append(
                {
                    "session_id": str(session_id),
                    "title": title,
                    "start_ms": 0,
                    "speaker": "",
                    "text": " ".join(str(segments[0].get("text") or "").split())[:300]
                    if segments
                    else "",
                }
            )
            if used >= limit:
                break
        return "\n\n".join(blocks), sources

    @staticmethod
    def _segment_text(segment: dict[str, Any]) -> str:
        speaker = str(segment.get("speaker_label") or "").strip()
        text = str(segment.get("text") or "").strip()
        return f"{speaker}: {text}".strip() or text

    def _hit(self, score: float, row: dict[str, Any]) -> dict[str, Any]:
        segment = repo.get_segment(self.db, int(row["segment_id"]))
        return {
            "score": score,
            "session_id": str(row["session_id"]),
            "segment_id": int(row["segment_id"]),
            "start_ms": int((segment or {}).get("start_ms") or 0),
            "speaker": str((segment or {}).get("speaker_label") or ""),
            "text": str((segment or {}).get("text") or ""),
        }


__all__ = ["RAGService", "decode_vector", "encode_vector"]
