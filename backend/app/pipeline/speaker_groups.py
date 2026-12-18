"""Sprecher-Gruppierung: Cluster über Abschnitte/Spuren zu Personen zusammenfassen.

Die Diarization liefert pro Spur Cluster-Kürzel (``S1``, ``S2`` …). Diese sind
lokal und können dieselbe Person mehrfach enthalten (z. B. wenn eine Stimme in
mehreren Abschnitten oder in zwei Spuren auftaucht). Hier werden Cluster über
ihre **Stimm-Embeddings** zusammengeführt und sehr kurze Cluster geglättet, damit
die Zuordnung „das ist dieselbe Person“ stabiler wird.

Die Mikrofon-Spur (aufnehmende Person) wird bewusst **nicht** mit anderen Spuren
verschmolzen, damit Remote-Stimmen nicht versehentlich zum eigenen Label werden.
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from ..profiles import MIN_VOICE_SAMPLE_MS, normalize_voice
from .speakers import AssignedSegment, cosine_similarity

OWNER_ROLE = "microphone"


@dataclass(slots=True)
class ClusterDraft:
    """Ein Diarization-Cluster einer Spur."""

    track_id: str
    role: str
    key: str
    assignments: list[AssignedSegment]
    embedding: np.ndarray | None = None
    voice_sample_ms: int | None = None

    @property
    def duration_ms(self) -> int:
        return sum(
            int(max(0.0, item.segment.end - item.segment.start) * 1000)
            for item in self.assignments
        )

    @property
    def first_start(self) -> float:
        return min((item.segment.start for item in self.assignments), default=float("inf"))

    @property
    def is_owner(self) -> bool:
        return self.role == OWNER_ROLE


@dataclass(slots=True)
class SpeakerGroup:
    """Eine Person (ggf. aus mehreren Clustern zusammengeführt)."""

    drafts: list[ClusterDraft] = field(default_factory=list)
    key: str = ""
    label: str = ""
    profile_id: str | None = None
    embedding: np.ndarray | None = None

    @property
    def assignments(self) -> list[AssignedSegment]:
        return [item for draft in self.drafts for item in draft.assignments]

    @property
    def duration_ms(self) -> int:
        return sum(draft.duration_ms for draft in self.drafts)

    @property
    def voice_sample_ms(self) -> int:
        return sum(draft.voice_sample_ms or 0 for draft in self.drafts if draft.embedding is not None)

    @property
    def first_start(self) -> float:
        starts = [draft.first_start for draft in self.drafts if draft.assignments]
        return min(starts) if starts else float("inf")

    @property
    def is_owner(self) -> bool:
        return any(draft.is_owner for draft in self.drafts)

    @property
    def track_ids(self) -> set[str]:
        return {draft.track_id for draft in self.drafts}


def combine_embeddings(vectors: list[np.ndarray | None]) -> np.ndarray | None:
    """Mittelt Embeddings (L2-normalisiert); ``None``, wenn keins vorhanden ist."""
    usable = [voice for vector in vectors if (voice := normalize_voice(vector)) is not None]
    if not usable or len({v.size for v in usable}) != 1:
        return None
    return normalize_voice(np.mean(np.stack(usable), axis=0))


def merge_drafts(
    drafts: list[ClusterDraft],
    *,
    threshold: float = 0.72,
    preserve_tracks: bool = False,
) -> list[SpeakerGroup]:
    """Verbinde zuerst die ähnlichsten Paare, sofern alle Gruppenmitglieder passen.

    So verbindet eine Zwischenstimme A und C nicht allein über A≈B und B≈C.
    Bei vorgegebener Sprecherzahl bleiben getrennte Stimmen einer Spur getrennt.
    """
    usable = [draft for draft in drafts if draft.assignments]
    members = [{index} for index in range(len(usable))]
    pairs = []
    compatible = [set() for _ in usable]
    for left, first in enumerate(usable):
        if first.embedding is None:
            continue
        for right in range(left + 1, len(usable)):
            second = usable[right]
            if second.embedding is None or first.is_owner != second.is_owner:
                continue
            if preserve_tracks and first.track_id == second.track_id:
                continue
            if any(d.voice_sample_ms is not None and d.voice_sample_ms < MIN_VOICE_SAMPLE_MS
                   for d in (first, second)):
                continue
            score = cosine_similarity(first.embedding, second.embedding)
            if score >= threshold:
                compatible[left].add(right)
                compatible[right].add(left)
                pairs.append((score, left, right))

    for _, left, right in sorted(pairs, reverse=True):
        a, b = members[left], members[right]
        if a is b or not all(b <= compatible[i] for i in a):
            continue
        joined = a | b
        for index in joined:
            members[index] = joined
    return [
        SpeakerGroup(drafts=[usable[i] for i in sorted(group)])
        for index, group in enumerate(members) if index == min(group)
    ]


def smooth_groups(groups: list[SpeakerGroup], *, min_duration_ms: int = 800) -> list[SpeakerGroup]:
    """Glättet sehr kurze Cluster, indem sie dem zeitlich nächsten Sprecher zugeordnet werden.

    Ohne eine andere Person in derselben Spur bleibt die Gruppe unverändert –
    es wird nie Audio verworfen.
    """
    if not groups:
        return []
    survivors = [group for group in groups if group.duration_ms >= min_duration_ms]
    dropped = [group for group in groups if group.duration_ms < min_duration_ms]
    if not dropped or not survivors:
        return groups

    copied = [
        SpeakerGroup(
            drafts=[
                ClusterDraft(
                    track_id=draft.track_id,
                    role=draft.role,
                    key=draft.key,
                    assignments=list(draft.assignments),
                    embedding=draft.embedding,
                    voice_sample_ms=draft.voice_sample_ms,
                )
                for draft in group.drafts
            ],
            key=group.key,
        )
        for group in survivors
    ]

    for group in dropped:
        for draft in group.drafts:
            for assignment in draft.assignments:
                center = (assignment.segment.start + assignment.segment.end) / 2
                best: tuple[float, ClusterDraft] | None = None
                for candidate in copied:
                    for candidate_draft in candidate.drafts:
                        if candidate_draft.track_id != draft.track_id:
                            continue
                        for other in candidate_draft.assignments:
                            other_center = (other.segment.start + other.segment.end) / 2
                            distance = abs(other_center - center)
                            if best is None or distance < best[0]:
                                best = (distance, candidate_draft)
                if best is None:
                    # Keine Vergleichsperson in dieser Spur: Glättung abbrechen,
                    # damit keine Zuordnung verloren geht.
                    return groups
                best[1].assignments.append(assignment)

    return [group for group in copied if group.assignments]


__all__ = [
    "ClusterDraft",
    "OWNER_ROLE",
    "SpeakerGroup",
    "combine_embeddings",
    "merge_drafts",
    "smooth_groups",
]

