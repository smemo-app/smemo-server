"""RAG (Plan 03): Transkript-Segmente einbetten und relevante Stellen abrufen.

Alles lokal (Ollama-Embeddings). Vektoren werden versiegelt in der DB abgelegt;
die Suche ist brute-force über die eigenen (und ausgewählten) Segmente.
"""

from __future__ import annotations

import asyncio
import base64
from typing import Any

import numpy as np

from .. import repository as repo
from ..config import Settings
from ..db import Database
from ..llm import LLMError, LLMRouter, is_local_llm_url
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
        self._index_lock = asyncio.Lock()

    @property
    def enabled(self) -> bool:
        return bool(self.settings.rag_enabled)

    @property
    def model(self) -> str:
        return (self.settings.rag_embedding_model or "").strip()

    def _owned_sessions(self, session_ids: list[str], owner_id: str | None) -> list[str]:
        # IDs im Chat sind Benutzereingaben. Vor jedem Zugriff prüfen, auch
        # beim Volltext-Fallback und nach einem asynchronen Modellaufruf.
        return [
            sid for sid in dict.fromkeys(session_ids)
            if self.db.query_one(
                "SELECT 1 FROM sessions WHERE id = ? AND COALESCE(user_id, '') = ?",
                (sid, owner_id or ""),
            )
        ]

    async def _embed(self, texts: list[str], model: str) -> list[list[float]]:
        # Das Chatmodell kann wechseln. Der Index bleibt beim lokalen Ollama.
        provider = "mock" if self.llm.provider_type() == "mock" else "local"
        if provider == "local" and (
            self.llm.provider_type(provider) != "ollama"
            or not is_local_llm_url(self.llm.info(provider).url)[0]
        ):
            raise LLMError("RAG benötigt ein lokales Ollama.")
        return await self.llm.embed(texts, provider=provider, model=model)

    async def index_session(
        self, session_id: str, *, only_if_needed: bool = False
    ) -> dict[str, Any]:
        # Pipeline und Chat können dieselbe Aufnahme zeitgleich anfordern.
        owner = repo.session_owner(self.db, session_id)
        async with self._index_lock:
            model = self.model
            skipped = {"indexed": 0, "model": model}
            if only_if_needed and repo.indexed_session_ids(self.db, model, session_id):
                return skipped
            session = repo.get_session(self.db, session_id)
            if not session or (only_if_needed and session["status"] != "completed"):
                return skipped
            if (session.get("user_id") or None) != owner:
                raise LLMError("Eigentümer der Aufnahme geändert.")
            segments = repo.list_segments(self.db, session_id)
            if not segments:
                return skipped
            vectors = []
            for offset in range(0, len(segments), 64):
                batch = segments[offset:offset + 64]
                values = await self._embed([self._segment_text(s) for s in batch], model)
                if len(values) != len(batch) or any(not vector for vector in values):
                    raise LLMError("Unvollständige Embeddings von Ollama.")
                vectors.extend(
                    (int(segment["id"]), encode_vector(vector), len(vector))
                    for segment, vector in zip(batch, values, strict=True)
                )
            if (
                not self._owned_sessions([session_id], owner)
                or repo.list_segments(self.db, session_id) != segments
            ):
                raise LLMError("Transkript während der Indexierung geändert.")
            repo.replace_session_embeddings(
                self.db, session_id=session_id, model=model, owner_id=owner, vectors=vectors,
            )
            return {"indexed": len(vectors), "model": model}

    async def retrieve(
        self,
        question: str,
        *,
        session_ids: list[str],
        owner_id: str | None,
        top_k: int | None = None,
    ) -> list[dict[str, Any]]:
        session_ids = self._owned_sessions(session_ids, owner_id)
        if not self.enabled or not session_ids:
            return []
        used = self.model
        for sid in session_ids:
            if not repo.indexed_session_ids(self.db, used, sid):
                if not self._owned_sessions([sid], owner_id):
                    return []
                await self.index_session(sid, only_if_needed=True)
        query = await self._embed([question], used)
        if any(not repo.indexed_session_ids(self.db, used, sid) for sid in session_ids):
            return []
        if not query:
            return []
        query_vec = _normalize(np.asarray(query[0], dtype=np.float32))
        rows = repo.list_segment_embeddings(
            self.db, owner_id=owner_id, model=used, session_ids=session_ids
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

    def full_context(
        self, session_ids: list[str], *, owner_id: str | None
    ) -> tuple[str, list[dict[str, Any]]]:
        """Volltext-Kontext: die ganzen Transkripte der Aufnahmen (ohne Embeddings).

        Funktioniert mit **jedem** Chat-Modell; die Gesamtlänge wird auf
        ``rag_max_context_chars`` begrenzt.
        """
        blocks: list[str] = []
        sources: list[dict[str, Any]] = []
        used = 0
        limit = max(1000, int(self.settings.rag_max_context_chars))
        for session_id in self._owned_sessions(session_ids, owner_id):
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
