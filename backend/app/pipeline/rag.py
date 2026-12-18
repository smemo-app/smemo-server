"""RAG (Plan 03): Transkript-Segmente einbetten und relevante Stellen abrufen.

Alles lokal (Ollama-Embeddings). Vektoren werden versiegelt in der DB abgelegt;
die Suche ist brute-force über die eigenen (und ausgewählten) Segmente.
"""

from __future__ import annotations

import asyncio
import base64
import re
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
            score = float(np.dot(query_vec, vector))
            if np.isfinite(score):
                scored.append((score, row))
        scored.sort(key=lambda item: item[0], reverse=True)
        count = max(1, int(top_k or self.settings.rag_top_k))
        seen = set()
        hits = []
        for score, row in scored:
            hit = self._hit(score, row)
            # Gleichlautende Wiederholungen derselben Person nicht mehrfach anzeigen.
            text = " ".join(hit["text"].split()).casefold()
            key = (hit["session_id"], hit["speaker"], text)
            if text and key not in seen:
                hits.append(hit)
                seen.add(key)
                if len(hits) == count:
                    break
        return hits

    def build_context(
        self, hits: list[dict[str, Any]]
    ) -> tuple[str, list[dict[str, Any]]]:
        """Nummeriere nur die Treffer, deren Text im Modellkontext steht."""
        titles: dict[str, str] = {}
        passages = []
        for hit in hits:
            sid = str(hit["session_id"])
            if sid not in titles:
                session = repo.get_session(self.db, sid) or {}
                titles[sid] = str(session.get("title") or "Aufnahme")
            passages.append({**hit, "title": titles[sid]})
        return _render_passages(passages, "retrieval", self.settings.rag_max_context_chars)

    def full_context(
        self, session_ids: list[str], *, owner_id: str | None
    ) -> tuple[str, list[dict[str, Any]]]:
        """Alle gewählten Aufnahmen berücksichtigen, auch bei langer erster Aufnahme."""
        passages = []
        limit = max(1000, int(self.settings.rag_max_context_chars))
        owned = self._owned_sessions(session_ids, owner_id)
        for sid in owned:
            session = repo.get_session(self.db, sid)
            if session is None:
                continue
            title = str(session.get("title") or "Aufnahme")
            chars = 0
            for segment in repo.list_segments(self.db, sid):
                if not str(segment.get("text") or "").strip():
                    continue
                chars += len(segment["text"])
                passages.append({
                    "session_id": sid,
                    "title": title,
                    "speaker": segment.get("speaker_label"),
                    "start_ms": segment.get("start_ms"),
                    "text": segment.get("text"),
                })
                if chars > limit:
                    break
        return _render_passages(passages, "full", limit)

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


def _render_passages(
    passages: list[dict[str, Any]], kind: str, limit: int
) -> tuple[str, list[dict[str, Any]]]:
    """Teilt das Zeichenbudget zwischen Aufnahmen auf. Kurze Texte geben Platz frei."""
    limit = max(1000, int(limit))
    groups: dict[str, list[tuple[str, str, dict]]] = {}
    for item in passages:
        text = " ".join(str(item.get("text") or "").split())
        if not text:
            continue
        sid = str(item["session_id"])
        title = " ".join(str(item["title"]).split())[:200]
        speaker = " ".join(str(item.get("speaker") or "Sprecher").split())[:165]
        start = int(item.get("start_ms") or 0)
        header = f"{title} · {ms_to_timestamp(start)} · {speaker}"
        source = {"session_id": sid, "title": title, "start_ms": start, "speaker": speaker, "kind": kind}
        # Bei semantischer Suche die Relevanzreihenfolge beibehalten.
        groups.setdefault(sid if kind == "full" else "", []).append((header, text, source))

    remaining = limit
    budget = {}
    sizes = {
        key: sum(len(header) + len(text) + 12 for header, text, _ in entries)
        for key, entries in groups.items()
    }
    for index, key in enumerate(sorted(sizes, key=sizes.get)):
        budget[key] = min(sizes[key], remaining // (len(sizes) - index))
        remaining -= budget[key]

    blocks = []
    sources = []
    truncated = False
    for key, entries in groups.items():
        remaining = budget[key]
        for header, text, source in entries:
            number = len(sources) + 1
            prefix = f"[{number}] {header}\n"
            room = remaining - len(prefix) - (2 if blocks else 0)
            if room <= 0:
                truncated = True
                break
            # Ein überlanger Treffer soll das übrige Ergebnis nicht verdrängen.
            if kind == "retrieval" and len(entries) > 1:
                room = min(room, limit // 2)
            if len(text) > room:
                truncated = True
                text = text[:room].rstrip()
            block = prefix + text
            remaining -= len(block) + (2 if blocks else 0)
            blocks.append(block)
            sources.append({**source, "citation": number, "text": text[:300]})
    if truncated:
        for item in sources:
            item["truncated"] = True
    return "\n\n".join(blocks), sources


def answer_sources(answer: str, sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Markiert nur gültige Verweise. Volltext ohne Zitat hat keinen Zeitanker."""
    if not sources:
        return []
    prose = re.sub(r"`+[^`]*`+", "", answer)
    markers = {
        int(m) for m in re.findall(
            r"(?<![!\\\[])\[([1-9][0-9]{0,7})\](?![\](]|\[(?![1-9][0-9]{0,7}\]))", prose
        )
    }
    cited = []
    context = []
    recordings = {}
    for source in sources:
        if source["citation"] in markers:
            cited.append({**source, "cited": True})
        elif source["kind"] == "retrieval":
            context.append({**source, "cited": False})
        else:
            recordings.setdefault(source["session_id"], source)
    referenced = {s["session_id"] for s in cited}
    for sid, item in recordings.items():
        if sid not in referenced:
            context.append({
                "session_id": sid, "title": item["title"], "kind": "full", "cited": False,
                "truncated": item.get("truncated", False), "start_ms": None, "speaker": "", "text": "",
            })
    return cited + context


__all__ = ["RAGService", "answer_sources", "decode_vector", "encode_vector"]
