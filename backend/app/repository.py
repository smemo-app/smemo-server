"""DB-Repository: alle SQL-Zugriffe an einer Stelle (sync, im Threadpool genutzt).

Inhaltliche Textspalten werden über ``db.codec`` versiegelt (AES-256-GCM,
Stufe 3): Schreiben versiegelt, Lesen entsiegelt – Aufrufer sehen Klartext.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import re
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

from .crypto.errors import CryptoError
from .db import Database
from .db_crypto import sealed_columns
from .utils import utcnow, utcnow_iso

logger = logging.getLogger(__name__)


def _seal(
    db: Database, table: str, column: str, value: Any, *, owner_id: str | None = None
) -> Any:
    return db.codec.seal(table, column, value, owner_id=owner_id)


def _seal_fields(
    db: Database, table: str, fields: dict[str, Any], *, owner_id: str | None = None
) -> dict[str, Any]:
    sealed = sealed_columns(table)
    return {
        key: _seal(db, table, key, value, owner_id=owner_id) if key in sealed else value
        for key, value in fields.items()
    }


#: Tabellen, deren Inhalt über ``session_id`` einem Benutzer gehört.
SESSION_OWNED = ("segments", "speaker_clusters", "analyses", "events")

#: Tabellen, deren Inhalt über ``chat_id`` einem Benutzer gehört.
CHAT_OWNED = ("chat_messages", "chat_attachments")


def session_owner(db: Database, session_id: str | None) -> str | None:
    """Besitzer einer Session (``None`` = Altbestand/System)."""
    if not session_id:
        return None
    row = db.query_one("SELECT user_id FROM sessions WHERE id = ?", (str(session_id),))
    return str((row or {}).get("user_id") or "") or None


def chat_owner(db: Database, chat_id: str | None) -> str | None:
    """Besitzer eines Chats (``None`` = Altbestand/System)."""
    if not chat_id:
        return None
    row = db.query_one("SELECT user_id FROM chats WHERE id = ?", (str(chat_id),))
    return str((row or {}).get("user_id") or "") or None


def owner_for_row(db: Database, table: str, row: dict[str, Any] | None) -> str | None:
    """Owner eines Datensatzes (für Envelope-Verschlüsselung pro Nutzer)."""
    if not row:
        return None
    if row.get("user_id"):
        return str(row["user_id"])
    # Tabellen mit eigener Owner-Spalte (z. B. ``tags``, ``segment_embeddings``).
    if row.get("owner_id"):
        return str(row["owner_id"])
    if table in SESSION_OWNED:
        return session_owner(db, str(row.get("session_id") or "") or None)
    if table in CHAT_OWNED:
        return chat_owner(db, str(row.get("chat_id") or "") or None)
    return None


def owner_for_path(db: Database, relative: str) -> str | None:
    """Besitzer einer Datei anhand des relativen Pfads (Session/Profil/Chat)."""
    parts = Path(relative).parts
    if not parts:
        return None
    if parts[0] in {"raw", "work", "exports"} and len(parts) > 1:
        return session_owner(db, parts[1])
    if parts[0] == "chats" and len(parts) > 1:
        return chat_owner(db, parts[1])
    if parts[0] == "profiles" and len(parts) > 1:
        row = db.query_one(
            "SELECT user_id FROM voice_profiles WHERE id = ?", (Path(parts[1]).stem,)
        )
        return str((row or {}).get("user_id") or "") or None
    return None


def _open_row(db: Database, table: str, row: dict[str, Any] | None) -> dict[str, Any] | None:
    if row is None:
        return None
    owner = owner_for_row(db, table, row)
    for column in sealed_columns(table):
        if column in row:
            try:
                row[column] = db.codec.open(table, column, row[column], owner_id=owner)
            except CryptoError:
                # Ein einzelner nicht entschlüsselbarer Wert (z. B. Waise nach
                # gelöschter Session) darf keine ganze Liste/Übersicht sprengen.
                logger.warning(
                    "Versiegelter Wert konnte nicht entschlüsselt werden: %s.%s (owner=%s)",
                    table,
                    column,
                    owner or "-",
                )
                row[column] = ""
    return row


def _open_rows(db: Database, table: str, rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    for row in rows:
        _open_row(db, table, row)
    return rows

SESSION_FIELDS = {
    "title",
    "status",
    "stage_message",
    "progress",
    "error",
    "language",
    "detected_language",
    "language_report",
    "duration_ms",
    "diarization_used",
    "completed_at",
    "started_at",
    "live",
    "original_filename",
    "capture_source",
    "speaker_count",
    "speaker_mode",
    "active_variant",
    "processed_language",
    "processed_speaker_count",
    "language_mode",
    "processed_language_mode",
    "stt_options",
    "processed_stt_options",
    "suggested_title",
    "analyze_template",
    "favorite",
    "notes",
    "folder_id",
    "priority",
}

TRACK_FIELDS = {
    "role",
    "position",
    "pcm_path",
    "wav_path",
    "source_path",
    "duration_ms",
    "chunk_seq",
}


def new_id() -> str:
    return uuid.uuid4().hex


# --- Sessions ---------------------------------------------------------------
def create_session(
    db: Database,
    *,
    title: str,
    status: str,
    source: str,
    session_id: str | None = None,
    language: str = "",
    language_mode: str = "single",
    capture_source: str = "",
    live: bool = False,
    original_filename: str = "",
    speaker_count: int = 0,
    recording_pauses: str = "",
    stt_options: str = "",
    analyze_template: str = "",
    user_id: str | None = None,
) -> dict[str, Any]:
    now = utcnow_iso()
    identifier = session_id or new_id()
    db.execute(
        """
        INSERT INTO sessions (id, title, status, stage_message, error, language, source,
                              capture_source, live, speaker_count, duration_ms,
                              original_filename, diarization_used, user_id, recording_pauses,
                              language_mode, stt_options, analyze_template, created_at, updated_at)
        VALUES (?, ?, ?, '', '', ?, ?, ?, ?, ?, 0, ?, 0, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            identifier,
            _seal(db, "sessions", "title", title, owner_id=user_id),
            status,
            language,
            source,
            capture_source,
            int(bool(live)),
            max(0, int(speaker_count or 0)),
            original_filename,
            user_id,
            _seal(db, "sessions", "recording_pauses", recording_pauses, owner_id=user_id),
            "multi"
            if (not language and str(language_mode or "single").lower() == "multi")
            else "single",
            stt_options or "",
            (analyze_template or "").strip()[:80],
            now,
            now,
        ),
    )
    return get_session(db, identifier) or {}


def get_session(db: Database, session_id: str) -> dict[str, Any] | None:
    return _open_row(db, "sessions", db.query_one("SELECT * FROM sessions WHERE id = ?", (session_id,)))


SESSION_SORT_COLUMNS = {
    "created_at": "s.created_at",
    # Titel sind versiegelt (Stufe 3) – Sortierung nach Titel läuft entschlüsselt
    # im Router (routes_sessions.list_sessions), nicht in SQL.
    "duration": "s.duration_ms",
    "status": "s.status",
    "user": "lower(COALESCE(u.username, ''))",
}


def list_sessions(
    db: Database,
    limit: int = 200,
    *,
    user_id: str | None = None,
    search: str = "",
    created_from: str = "",
    created_to: str = "",
    owner: str = "",
    sort: str = "created_at",
    direction: str = "desc",
    tag_id: str = "",
    favorite: bool = False,
    folder_id: str | None = None,
    root_only: bool = False,
) -> list[dict[str, Any]]:
    """Sessions auflisten – mit Datumsbereich, Benutzer und Sortierung.

    ``user_id`` erzwingt die Mandantentrennung (Benutzer sieht nur eigene),
    ``owner`` filtert zusätzlich nach Benutzername (Admin-Ansicht).

    ``search`` wird hier **nicht** ausgewertet: Titel sind versiegelt und lassen
    sich nicht per SQL durchsuchen. Der Router filtert die bereits autorisierten
    (eigenen) Zeilen nach dem Entschlüsseln.
    """
    clauses: list[str] = []
    params: list[Any] = []
    if user_id is not None:
        clauses.append("s.user_id = ?")
        params.append(user_id)
    if favorite:
        clauses.append("s.favorite = 1")
    if folder_id is not None:
        clauses.append("s.folder_id = ?")
        params.append(str(folder_id))
    elif root_only:
        clauses.append("s.folder_id IS NULL")
    if tag_id:
        clauses.append(
            "EXISTS (SELECT 1 FROM entity_tags et WHERE et.entity_kind = 'session'"
            " AND et.entity_id = s.id AND et.tag_id = ?)"
        )
        params.append(str(tag_id))
    owner_name = (owner or "").strip()
    if owner_name:
        clauses.append("lower(u.username) = lower(?)")
        params.append(owner_name)
    date_from = (created_from or "").strip()[:10]
    if date_from:
        clauses.append("s.created_at >= ?")
        params.append(f"{date_from}T00:00:00")
    date_to = (created_to or "").strip()[:10]
    if date_to:
        clauses.append("s.created_at <= ?")
        params.append(f"{date_to}T23:59:59.999999")
    order = SESSION_SORT_COLUMNS.get(str(sort), SESSION_SORT_COLUMNS["created_at"])
    order_dir = "ASC" if str(direction).lower() == "asc" else "DESC"
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(max(1, min(int(limit), 1000)))
    rows = db.query(
        f"""
        SELECT s.*, u.username AS owner_name,
               (SELECT COUNT(*) FROM segments g WHERE g.session_id = s.id AND g.is_partial = 0) AS segment_count,
               (SELECT COUNT(*) FROM analyses a WHERE a.session_id = s.id) AS analysis_count
        FROM sessions s
        LEFT JOIN users u ON u.id = s.user_id
        {where}
        ORDER BY {order} {order_dir}, s.id DESC
        LIMIT ?
        """,
        tuple(params),
    )
    # Pausenzeiten nur im Detail entschlüsseln und ausgeben.
    for row in rows:
        row.pop("recording_pauses", None)
    return _open_rows(db, "sessions", rows)


def update_session(db: Database, session_id: str, **fields: Any) -> None:
    updates = {key: value for key, value in fields.items() if key in SESSION_FIELDS}
    if not updates:
        return
    updates = _seal_fields(
        db, "sessions", updates, owner_id=session_owner(db, session_id)
    )
    updates["updated_at"] = utcnow_iso()
    assignments = ", ".join(f"{key} = ?" for key in updates)
    db.execute(
        f"UPDATE sessions SET {assignments} WHERE id = ?",
        (*updates.values(), session_id),
    )


def delete_session(db: Database, session_id: str) -> None:
    """Session samt abhängiger Zeilen löschen.

    ``tracks``/``segments``/``speaker_clusters``/``analyses`` hängen per
    ``ON DELETE CASCADE`` an der Session. ``events``, ``uploads``,
    ``rag_index_state`` und die Session-Tags haben (noch) keinen Fremdschlüssel –
    sie blieben sonst als Waisen zurück. Besonders ``events`` brach danach das
    Dashboard: Die versiegelte Meldung ließ sich ohne die Session keinem
    Schlüssel mehr zuordnen (Entschlüsselung schlug fehl).
    """
    for table in ("events", "uploads", "rag_index_state"):
        db.execute(f"DELETE FROM {table} WHERE session_id = ?", (session_id,))
    db.execute(
        "DELETE FROM entity_tags WHERE entity_kind = 'session' AND entity_id = ?",
        (session_id,),
    )
    db.execute("DELETE FROM sessions WHERE id = ?", (session_id,))


# --- Ordner (Dateiverwaltung) ------------------------------------------------
FOLDER_FIELDS = {"name", "parent_id"}


def create_folder(
    db: Database,
    *,
    name: str,
    parent_id: str | None = None,
    owner_id: str | None = None,
    folder_id: str | None = None,
) -> dict[str, Any]:
    identifier = folder_id or new_id()
    now = utcnow_iso()
    db.execute(
        "INSERT INTO folders (id, owner_id, name, parent_id, created_at, updated_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (
            identifier,
            str(owner_id or ""),
            _seal(db, "folders", "name", str(name or ""), owner_id=owner_id),
            str(parent_id) if parent_id else None,
            now,
            now,
        ),
    )
    return get_folder(db, identifier) or {}


def get_folder(db: Database, folder_id: str) -> dict[str, Any] | None:
    return _open_row(
        db, "folders", db.query_one("SELECT * FROM folders WHERE id = ?", (folder_id,))
    )


def list_folders(db: Database, *, owner_id: str | None = None) -> list[dict[str, Any]]:
    owner = str(owner_id or "")
    rows = db.query("SELECT * FROM folders WHERE owner_id = ?", (owner,))
    return _open_rows(db, "folders", rows)


def update_folder(db: Database, folder_id: str, **fields: Any) -> None:
    updates = {key: value for key, value in fields.items() if key in FOLDER_FIELDS}
    if not updates:
        return
    owner = folder_owner(db, folder_id)
    updates = _seal_fields(db, "folders", updates, owner_id=owner)
    if "parent_id" in updates:
        updates["parent_id"] = str(updates["parent_id"]) if updates["parent_id"] else None
    updates["updated_at"] = utcnow_iso()
    assignments = ", ".join(f"{key} = ?" for key in updates)
    db.execute(
        f"UPDATE folders SET {assignments} WHERE id = ?", (*updates.values(), folder_id)
    )


def folder_owner(db: Database, folder_id: str | None) -> str | None:
    if not folder_id:
        return None
    row = db.query_one("SELECT owner_id FROM folders WHERE id = ?", (str(folder_id),))
    return str((row or {}).get("owner_id") or "") or None


def delete_folder(db: Database, folder_id: str) -> None:
    """Ordner löschen: Unterordner und Aufnahmen wandern in den Elternordner."""
    folder = db.query_one("SELECT parent_id, owner_id FROM folders WHERE id = ?", (folder_id,))
    if folder is None:
        return
    parent = folder.get("parent_id") or None
    db.execute("UPDATE folders SET parent_id = ? WHERE parent_id = ?", (parent, folder_id))
    db.execute("UPDATE sessions SET folder_id = ? WHERE folder_id = ?", (parent, folder_id))
    db.execute("DELETE FROM folders WHERE id = ?", (folder_id,))


# --- Tracks -----------------------------------------------------------------
def add_track(
    db: Database,
    *,
    session_id: str,
    role: str,
    position: int,
    pcm_path: str | None = None,
    wav_path: str | None = None,
    source_path: str | None = None,
    sample_rate: int = 16_000,
    channels: int = 1,
    duration_ms: int = 0,
    track_id: str | None = None,
) -> dict[str, Any]:
    identifier = track_id or new_id()
    db.execute(
        """
        INSERT INTO tracks (id, session_id, role, position, pcm_path, wav_path,
                            source_path, sample_rate, channels, duration_ms, chunk_seq, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)
        """,
        (
            identifier,
            session_id,
            role,
            position,
            pcm_path,
            wav_path,
            source_path,
            sample_rate,
            channels,
            duration_ms,
            utcnow_iso(),
        ),
    )
    return db.query_one("SELECT * FROM tracks WHERE id = ?", (identifier,)) or {}


def list_tracks(db: Database, session_id: str) -> list[dict[str, Any]]:
    return db.query(
        "SELECT * FROM tracks WHERE session_id = ? ORDER BY position, created_at",
        (session_id,),
    )


def get_track(db: Database, track_id: str) -> dict[str, Any] | None:
    return db.query_one("SELECT * FROM tracks WHERE id = ?", (track_id,))


def update_track(db: Database, track_id: str, **fields: Any) -> None:
    updates = {key: value for key, value in fields.items() if key in TRACK_FIELDS}
    if not updates:
        return
    assignments = ", ".join(f"{key} = ?" for key in updates)
    db.execute(f"UPDATE tracks SET {assignments} WHERE id = ?", (*updates.values(), track_id))



# --- Segmente ---------------------------------------------------------------
def delete_segments(
    db: Database,
    session_id: str,
    *,
    partial_only: bool = False,
    variant: str | None = None,
) -> None:
    """Segmente löschen – optional nur eine Variante (``fast``/``word``)."""
    clauses = ["session_id = ?"]
    params: list[Any] = [session_id]
    if partial_only:
        clauses.append("is_partial = 1")
    if variant is not None:
        clauses.append("variant = ?")
        params.append(str(variant))
    db.execute(f"DELETE FROM segments WHERE {' AND '.join(clauses)}", tuple(params))


def insert_segments(db: Database, session_id: str, rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    owner = session_owner(db, session_id)
    db.execute_many(
        """
        INSERT INTO segments (session_id, track_id, start_ms, end_ms, text,
                              speaker_key, speaker_label, is_partial, variant, language)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                session_id,
                row["track_id"],
                int(row["start_ms"]),
                int(row["end_ms"]),
                _seal(db, "segments", "text", row["text"], owner_id=owner),
                row.get("speaker_key", ""),
                _seal(
                    db,
                    "segments",
                    "speaker_label",
                    row.get("speaker_label", ""),
                    owner_id=owner,
                ),
                int(bool(row.get("is_partial", False))),
                str(row.get("variant") or "fast"),
                str(row.get("language") or ""),
            )
            for row in rows
        ],
    )


def list_segments(
    db: Database,
    session_id: str,
    *,
    include_partial: bool = False,
    variant: str | None = None,
) -> list[dict[str, Any]]:
    """Segmente einer Session laden.

    ``variant=None`` bedeutet: die **aktive** Variante der Session
    (``sessions.active_variant``). Wird ``include_partial`` gesetzt (Live/
    Aufnahme), entfällt der Variantenfilter, damit Vorschau-Zeilen sichtbar
    bleiben.
    """
    if variant is None and not include_partial:
        row = db.query_one("SELECT active_variant FROM sessions WHERE id = ?", (session_id,))
        variant = str((row or {}).get("active_variant") or "fast") or "fast"
    clauses = ["session_id = ?"]
    params: list[Any] = [session_id]
    if not include_partial:
        clauses.append("is_partial = 0")
    if variant is not None and not include_partial:
        clauses.append("variant = ?")
        params.append(str(variant))
    rows = db.query(
        f"SELECT * FROM segments WHERE {' AND '.join(clauses)} ORDER BY start_ms, end_ms",
        tuple(params),
    )
    return _open_rows(db, "segments", rows)


def list_segment_variants(db: Database, session_id: str) -> list[str]:
    """Berechnete Varianten einer Session (``fast``/``word``), die Zeilen haben."""
    rows = db.query(
        "SELECT DISTINCT variant FROM segments WHERE session_id = ? AND is_partial = 0"
        " ORDER BY variant",
        (session_id,),
    )
    return [str(row["variant"]) for row in rows]


# --- Sprecher-Cluster -------------------------------------------------------
def speaker_label(label: str, role: str) -> str:
    """Nur die Anzeige im Transkript kombiniert Name und Gesprächsrolle."""
    return f"{label} · {role}" if role else label


def set_segment_labels(db: Database, session_id: str, speaker_key: str, label: str) -> None:
    """Alle Spuren gemeinsam aktualisieren; SQLite invalidiert den RAG-Index."""
    sealed = _seal(db, "segments", "speaker_label", label, owner_id=session_owner(db, session_id))
    db.execute(
        "UPDATE segments SET speaker_label = ? WHERE session_id = ? AND speaker_key = ?",
        (sealed, session_id, speaker_key),
    )


def upsert_cluster(
    db: Database,
    *,
    session_id: str,
    track_id: str,
    cluster_key: str,
    label: str,
    profile_id: str | None = None,
    suggested_profile_id: str | None = None,
    voice_sample_ms: int | None = None,
    embedding_path: str | None = None,
    segment_count: int = 0,
    duration_ms: int = 0,
) -> str:
    existing = db.query_one(
        "SELECT id FROM speaker_clusters WHERE session_id = ? AND track_id = ? AND cluster_key = ?",
        (session_id, track_id, cluster_key),
    )
    owner = session_owner(db, session_id)
    if existing:
        db.execute(
            """
            UPDATE speaker_clusters
               SET label = ?, profile_id = ?, embedding_path = ?,
                   segment_count = ?, duration_ms = ?, suggested_profile_id = ?, voice_sample_ms = ?
             WHERE id = ?
            """,
            (
                _seal(db, "speaker_clusters", "label", label, owner_id=owner),
                profile_id,
                embedding_path,
                segment_count,
                duration_ms,
                suggested_profile_id,
                voice_sample_ms,
                existing["id"],
            ),
        )
        return str(existing["id"])
    identifier = new_id()
    db.execute(
        """
        INSERT INTO speaker_clusters (id, session_id, track_id, cluster_key, label,
                                      profile_id, embedding_path, segment_count, duration_ms,
                                      suggested_profile_id, voice_sample_ms)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            identifier,
            session_id,
            track_id,
            cluster_key,
            _seal(db, "speaker_clusters", "label", label, owner_id=owner),
            profile_id,
            embedding_path,
            segment_count,
            duration_ms,
            suggested_profile_id,
            voice_sample_ms,
        ),
    )
    return identifier


def list_clusters(db: Database, session_id: str) -> list[dict[str, Any]]:
    # Verwaiste Cluster (kein Abschnitt der aktiven Variante mehr, z. B. nach dem
    # Umhängen im Transkript) gehören nicht zur Stimmen-Liste – sonst zeigen
    # „Stimmen erkennen“/Sprecher-Panel dieselbe Person erneut.
    rows = db.query(
        """SELECT c.*, p.id AS owned_profile_id, hint.id AS owned_suggestion
           FROM speaker_clusters c
           JOIN sessions s ON s.id = c.session_id
           LEFT JOIN voice_profiles p ON p.id = c.profile_id AND p.user_id IS s.user_id
           LEFT JOIN voice_profiles hint ON hint.id = c.suggested_profile_id
                                        AND hint.user_id IS s.user_id
           WHERE c.session_id = ?
             AND EXISTS (
               SELECT 1 FROM segments g
                WHERE g.session_id = c.session_id
                  AND g.speaker_key = c.cluster_key
                  AND g.variant = COALESCE(NULLIF(s.active_variant, ''), 'fast')
             )
           ORDER BY c.track_id, c.cluster_key""",
        (session_id,),
    )
    for row in rows:
        row["profile_id"] = row.pop("owned_profile_id")
        row["suggested_profile_id"] = row.pop("owned_suggestion")
    return _open_rows(db, "speaker_clusters", rows)


def get_cluster(db: Database, cluster_id: str) -> dict[str, Any] | None:
    return _open_row(
        db,
        "speaker_clusters",
        db.query_one("SELECT * FROM speaker_clusters WHERE id = ?", (cluster_id,)),
    )


def update_cluster(
    db: Database,
    cluster_id: str,
    *,
    label: str,
    profile_id: str | None,
    role: str | None = None,
) -> None:
    """Benennt eine Person um – inklusive aller Spur-Zeilen und Segmente.

    Ein Sprecher kann über mehrere Clustereinträge verfügen (eine Zeile je Spur,
    gleicher ``cluster_key``). Umbenennen wirkt deshalb auf die gesamte Person.
    """
    cluster = get_cluster(db, cluster_id)
    if cluster is None:
        return
    session_id = str(cluster["session_id"])
    owner = session_owner(db, session_id)
    if role is None:
        role = cluster["role"]
    db.execute(
        "UPDATE speaker_clusters SET label = ?, role = ?, profile_id = ?, suggested_profile_id = NULL,"
        " suggested_label = NULL, suggested_role = NULL, suggestion_confidence = NULL"
        " WHERE session_id = ? AND cluster_key = ?",
        (
            _seal(db, "speaker_clusters", "label", label, owner_id=owner),
            _seal(db, "speaker_clusters", "role", role, owner_id=owner),
            profile_id, session_id, cluster["cluster_key"],
        ),
    )
    if (label, role) != (cluster["label"], cluster["role"]):
        set_segment_labels(db, session_id, cluster["cluster_key"], speaker_label(label, role))


def delete_clusters(db: Database, session_id: str) -> None:
    """Entfernt alle Sprecher-Cluster einer Session (vor Neuverarbeitung)."""
    db.execute("DELETE FROM speaker_clusters WHERE session_id = ?", (session_id,))
    db.execute("DELETE FROM speaker_merge_suggestions WHERE session_id = ?", (session_id,))
    db.execute("DELETE FROM segment_speaker_suggestions WHERE session_id = ?", (session_id,))


def merge_clusters(
    db: Database,
    *,
    session_id: str,
    source_key: str,
    target_key: str,
    target_label: str,
) -> None:
    """Führt zwei Personen zusammen: Segmente umhängen, Quell-Cluster löschen."""
    set_segment_labels(db, session_id, source_key, target_label)
    db.execute(
        "UPDATE segments SET speaker_key = ? WHERE session_id = ? AND speaker_key = ?",
        (target_key, session_id, source_key),
    )
    db.execute(
        "DELETE FROM speaker_clusters WHERE session_id = ? AND cluster_key = ?",
        (session_id, source_key),
    )
    # Vorschläge zum Zusammenführen dieser Stimmen sind damit erledigt.
    db.execute(
        "DELETE FROM speaker_merge_suggestions WHERE session_id = ?"
        " AND (source_key IN (?, ?) OR target_key IN (?, ?))",
        (session_id, source_key, target_key, source_key, target_key),
    )
    db.execute(
        "DELETE FROM segment_speaker_suggestions WHERE session_id = ? AND target_key = ?",
        (session_id, source_key),
    )
    db.execute(
        "UPDATE speaker_clusters SET segment_count = ("
        "  SELECT COUNT(*) FROM segments g WHERE g.session_id = speaker_clusters.session_id"
        "  AND g.speaker_key = speaker_clusters.cluster_key"
        "), duration_ms = ("
        "  SELECT COALESCE(SUM(g.end_ms - g.start_ms), 0) FROM segments g"
        "  WHERE g.session_id = speaker_clusters.session_id"
        "  AND g.speaker_key = speaker_clusters.cluster_key"
        ") WHERE session_id = ? AND cluster_key = ?",
        (session_id, target_key),
    )


# --- KI-Vorschläge (Sprecher-Nachbearbeitung) -------------------------------
def set_cluster_suggestion(
    db: Database,
    session_id: str,
    cluster_key: str,
    *,
    label: str,
    role: str,
    confidence: int,
) -> None:
    """Vorschlag für Name/Rolle einer Stimme hinterlegen (nicht anwenden)."""
    owner = session_owner(db, session_id)
    db.execute(
        "UPDATE speaker_clusters SET suggested_label = ?, suggested_role = ?,"
        " suggestion_confidence = ? WHERE session_id = ? AND cluster_key = ?",
        (
            _seal(db, "speaker_clusters", "suggested_label", label, owner_id=owner),
            _seal(db, "speaker_clusters", "suggested_role", role, owner_id=owner),
            int(confidence),
            session_id,
            cluster_key,
        ),
    )


def clear_speaker_suggestions(db: Database, session_id: str) -> None:
    """Alle KI-Vorschläge einer Session entfernen (vor Neuberechnung)."""
    db.execute(
        "UPDATE speaker_clusters SET suggested_label = NULL, suggested_role = NULL,"
        " suggestion_confidence = NULL WHERE session_id = ?",
        (session_id,),
    )
    db.execute(
        "DELETE FROM speaker_merge_suggestions WHERE session_id = ?", (session_id,)
    )
    db.execute(
        "DELETE FROM segment_speaker_suggestions WHERE session_id = ?", (session_id,)
    )


def clear_cluster_suggestion(db: Database, session_id: str, cluster_key: str) -> None:
    """Vorschlag (Name/Rolle) einer einzelnen Stimme verwerfen."""
    db.execute(
        "UPDATE speaker_clusters SET suggested_label = NULL, suggested_role = NULL,"
        " suggestion_confidence = NULL WHERE session_id = ? AND cluster_key = ?",
        (session_id, cluster_key),
    )


def add_merge_suggestion(
    db: Database,
    session_id: str,
    *,
    source_key: str,
    target_key: str,
    confidence: int,
) -> None:
    """Vorschlag zum Zusammenführen zweier Stimmen speichern (ersetzen)."""
    db.execute(
        "DELETE FROM speaker_merge_suggestions WHERE session_id = ? AND source_key = ?"
        " AND target_key = ?",
        (session_id, source_key, target_key),
    )
    db.execute(
        "INSERT INTO speaker_merge_suggestions"
        " (id, session_id, source_key, target_key, confidence, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (new_id(), session_id, source_key, target_key, int(confidence), utcnow_iso()),
    )


def list_merge_suggestions(db: Database, session_id: str) -> list[dict[str, Any]]:
    return db.query(
        "SELECT * FROM speaker_merge_suggestions WHERE session_id = ?"
        " ORDER BY confidence DESC, created_at",
        (session_id,),
    )


def delete_merge_suggestion(db: Database, session_id: str, suggestion_id: str) -> bool:
    row = db.query_one(
        "SELECT 1 AS ok FROM speaker_merge_suggestions WHERE id = ? AND session_id = ?",
        (suggestion_id, session_id),
    )
    if row is None:
        return False
    db.execute(
        "DELETE FROM speaker_merge_suggestions WHERE id = ? AND session_id = ?",
        (suggestion_id, session_id),
    )
    return True


def add_segment_suggestion(
    db: Database,
    session_id: str,
    *,
    segment_id: int,
    target_key: str,
    confidence: int,
) -> None:
    """Vorschlag speichern, einen Abschnitt einer anderen Stimme zuzuordnen."""
    db.execute(
        "DELETE FROM segment_speaker_suggestions WHERE session_id = ? AND segment_id = ?",
        (session_id, int(segment_id)),
    )
    db.execute(
        "INSERT INTO segment_speaker_suggestions"
        " (id, session_id, segment_id, target_key, confidence, created_at)"
        " VALUES (?, ?, ?, ?, ?, ?)",
        (new_id(), session_id, int(segment_id), target_key, int(confidence), utcnow_iso()),
    )


def list_segment_suggestions(db: Database, session_id: str) -> list[dict[str, Any]]:
    return db.query(
        "SELECT * FROM segment_speaker_suggestions WHERE session_id = ?"
        " ORDER BY confidence DESC, created_at",
        (session_id,),
    )


def delete_segment_suggestion(db: Database, session_id: str, suggestion_id: str) -> bool:
    row = db.query_one(
        "SELECT 1 AS ok FROM segment_speaker_suggestions WHERE id = ? AND session_id = ?",
        (suggestion_id, session_id),
    )
    if row is None:
        return False
    db.execute(
        "DELETE FROM segment_speaker_suggestions WHERE id = ? AND session_id = ?",
        (suggestion_id, session_id),
    )
    return True


# --- Segmente: Sprecher pro Abschnitt korrigieren ---------------------------
def get_segment(db: Database, segment_id: int) -> dict[str, Any] | None:
    return _open_row(
        db, "segments", db.query_one("SELECT * FROM segments WHERE id = ?", (segment_id,))
    )


def update_segment_speaker(
    db: Database,
    *,
    session_id: str,
    segment_id: int,
    speaker_key: str,
    speaker_label: str,
) -> bool:
    segment = get_segment(db, segment_id)
    if segment is None or segment["session_id"] != session_id:
        return False
    db.execute(
        "UPDATE segments SET speaker_key = ?, speaker_label = ? WHERE id = ?",
        (
            speaker_key,
            _seal(
                db,
                "segments",
                "speaker_label",
                speaker_label,
                owner_id=session_owner(db, session_id),
            ),
            segment_id,
        ),
    )
    db.execute(
        "UPDATE speaker_clusters SET segment_count = ("
        "  SELECT COUNT(*) FROM segments g WHERE g.session_id = speaker_clusters.session_id"
        "  AND g.speaker_key = speaker_clusters.cluster_key"
        ") WHERE session_id = ?",
        (session_id,),
    )
    return True


# --- Voice-Profile ----------------------------------------------------------
def add_profile(
    db: Database,
    *,
    name: str,
    embedding_path: str,
    sample_seconds: float = 0.0,
    user_id: str | None = None,
) -> dict[str, Any]:
    identifier = new_id()
    db.execute(
        """
        INSERT INTO voice_profiles (id, user_id, name, embedding_path, sample_seconds, created_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            identifier,
            user_id,
            _seal(db, "voice_profiles", "name", name, owner_id=user_id),
            embedding_path,
            float(sample_seconds),
            utcnow_iso(),
        ),
    )
    return get_profile(db, identifier) or {}


def list_profiles(db: Database, *, user_id: str | None = None) -> list[dict[str, Any]]:
    # Auch im Altbetrieb ohne Konto nur die zugehörigen Profile entschlüsseln.
    rows = db.query(
        "SELECT * FROM voice_profiles WHERE user_id IS ? ORDER BY created_at DESC",
        (user_id,),
    )
    return _open_rows(db, "voice_profiles", rows)


def get_profile(db: Database, profile_id: str) -> dict[str, Any] | None:
    return _open_row(
        db,
        "voice_profiles",
        db.query_one("SELECT * FROM voice_profiles WHERE id = ?", (profile_id,)),
    )


def get_owned_profile(
    db: Database, profile_id: str, owner_id: str | None
) -> dict[str, Any] | None:
    # Vor der Entschlüsselung filtern. IS lässt NULL nur für Altbestand
    # ohne Benutzerkonto zu, nie als Platzhalter für beliebige Nutzer.
    return _open_row(
        db, "voice_profiles",
        db.query_one(
            "SELECT * FROM voice_profiles WHERE id = ? AND user_id IS ?", (profile_id, owner_id)
        ),
    )


def find_profile_by_name(
    db: Database, name: str, *, user_id: str | None = None
) -> dict[str, Any] | None:
    """Profil nach Namen suchen (Namen sind versiegelt – Vergleich in Python)."""
    needle = (name or "").strip().lower()
    if not needle:
        return None
    candidates = list_profiles(db, user_id=user_id)
    for row in sorted(candidates, key=lambda item: str(item.get("created_at") or "")):
        if str(row.get("name") or "").strip().lower() == needle:
            return row
    return None


def update_profile_embedding(
    db: Database,
    profile_id: str,
    *,
    embedding_path: str,
    sample_seconds: float | None = None,
) -> None:
    if sample_seconds is None:
        db.execute(
            "UPDATE voice_profiles SET embedding_path = ? WHERE id = ?",
            (embedding_path, profile_id),
        )
    else:
        db.execute(
            "UPDATE voice_profiles SET embedding_path = ?, sample_seconds = ? WHERE id = ?",
            (embedding_path, float(sample_seconds), profile_id),
        )



def delete_profile(db: Database, profile_id: str) -> None:
    db.execute("DELETE FROM voice_profiles WHERE id = ?", (profile_id,))
    db.execute("UPDATE speaker_clusters SET profile_id = NULL WHERE profile_id = ?", (profile_id,))
    db.execute(
        "UPDATE speaker_clusters SET suggested_profile_id = NULL WHERE suggested_profile_id = ?",
        (profile_id,),
    )


# --- Analysen ---------------------------------------------------------------
def create_analysis(
    db: Database,
    *,
    session_id: str,
    template_key: str,
    title: str,
    model: str,
    provider: str = "",
    language: str = "",
    status: str = "queued",
    priority: int = 2,
) -> dict[str, Any]:
    identifier = new_id()
    db.execute(
        """
        INSERT INTO analyses (id, session_id, template_key, title, model, provider, language,
                              status, content, error, duration_ms, priority, created_at, started_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, '', '', 0, ?, ?, NULL)
        """,
        (
            identifier,
            session_id,
            template_key,
            title,
            model,
            provider,
            language,
            status,
            int(priority),
            utcnow_iso(),
        ),
    )
    return get_analysis(db, identifier) or {}


def start_analysis(db: Database, analysis_id: str) -> None:
    """Auswertung beginnt: Status ``running`` + Startzeitpunkt setzen."""
    db.execute(
        "UPDATE analyses SET status = 'running', started_at = ? WHERE id = ?",
        (utcnow_iso(), analysis_id),
    )


def set_analysis_priority(db: Database, analysis_id: str, priority: int) -> None:
    db.execute(
        "UPDATE analyses SET priority = ? WHERE id = ?",
        (int(priority), analysis_id),
    )


def list_active_analyses(db: Database) -> list[dict[str, Any]]:
    """Wartende/laufende Auswertungen inkl. Besitzer (für die Admin-Warteschlange)."""
    rows = db.query(
        """
        SELECT a.*, s.user_id AS owner_id, u.username AS owner_name
        FROM analyses a
        JOIN sessions s ON s.id = a.session_id
        LEFT JOIN users u ON u.id = s.user_id
        WHERE a.status IN ('queued', 'running')
        ORDER BY a.created_at ASC
        """
    )
    for row in rows:
        # Inhalte fremder Auswertungen bleiben versiegelt; nur Meta anzeigen.
        row.pop("content", None)
        row.pop("error", None)
    return rows


def get_analysis(db: Database, analysis_id: str) -> dict[str, Any] | None:
    return _open_row(
        db, "analyses", db.query_one("SELECT * FROM analyses WHERE id = ?", (analysis_id,))
    )


def list_analyses(db: Database, session_id: str) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT * FROM analyses WHERE session_id = ? ORDER BY created_at",
        (session_id,),
    )
    return _open_rows(db, "analyses", rows)


def finish_analysis(
    db: Database,
    analysis_id: str,
    *,
    status: str,
    content: str = "",
    error: str = "",
    duration_ms: int = 0,
) -> None:
    row = db.query_one("SELECT session_id FROM analyses WHERE id = ?", (analysis_id,))
    owner = session_owner(db, str((row or {}).get("session_id") or "") or None)
    db.execute(
        "UPDATE analyses SET status = ?, content = ?, error = ?, duration_ms = ? WHERE id = ?",
        (
            status,
            _seal(db, "analyses", "content", content, owner_id=owner),
            error,
            int(duration_ms),
            analysis_id,
        ),
    )


def delete_analysis(db: Database, analysis_id: str) -> None:
    db.execute("DELETE FROM analyses WHERE id = ?", (analysis_id,))


# --- Events (Statusverlauf für UI/Diagnose) ---------------------------------
def add_event(db: Database, session_id: str, message: str, level: str = "info") -> None:
    db.execute(
        "INSERT INTO events (session_id, level, message, created_at) VALUES (?, ?, ?, ?)",
        (
            session_id,
            level,
            _seal(
                db,
                "events",
                "message",
                message[:2000],
                owner_id=session_owner(db, session_id),
            ),
            utcnow_iso(),
        ),
    )


def list_events(db: Database, session_id: str, limit: int = 100) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT * FROM events WHERE session_id = ? ORDER BY id DESC LIMIT ?",
        (session_id, limit),
    )
    return _open_rows(db, "events", rows)


def recent_events(db: Database, limit: int = 15) -> list[dict[str, Any]]:
    """Die jüngsten Ereignisse über alle Sessions (für das Dashboard).

    Der Join auf ``sessions`` blendet Waisen-Ereignisse (Session gelöscht) aus:
    Ohne Session lässt sich die versiegelte Meldung keinem Besitzer-Schlüssel
    mehr zuordnen und würde die Entschlüsselung (und damit das Dashboard) mit
    einem Fehler abbrechen.
    """
    rows = db.query(
        "SELECT e.* FROM events e JOIN sessions s ON s.id = e.session_id"
        " ORDER BY e.id DESC LIMIT ?",
        (max(1, int(limit)),),
    )
    return _open_rows(db, "events", rows)


# --- Benutzerdefinierte Prompt-Templates ------------------------------------
def create_custom_prompt(
    db: Database,
    *,
    key: str,
    title: str,
    description: str,
    body: str,
    provider: str = "",
    model: str = "",
    categories: str = "",
) -> None:
    db.execute(
        """
        INSERT INTO custom_prompts (key, title, description, body, provider, model,
                                    categories, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            title = excluded.title,
            description = excluded.description,
            body = excluded.body,
            provider = excluded.provider,
            model = excluded.model,
            categories = excluded.categories
        """,
        (
            key,
            _seal(db, "custom_prompts", "title", title),
            _seal(db, "custom_prompts", "description", description),
            _seal(db, "custom_prompts", "body", body),
            provider,
            model,
            categories,
            utcnow_iso(),
        ),
    )


def list_custom_prompts(db: Database) -> list[dict[str, Any]]:
    rows = db.query("SELECT * FROM custom_prompts ORDER BY key")
    return _open_rows(db, "custom_prompts", rows)


def delete_custom_prompt(db: Database, key: str) -> None:
    db.execute("DELETE FROM custom_prompts WHERE key = ?", (key,))


# --- Chats ------------------------------------------------------------------
CHAT_FIELDS = {
    "title",
    "provider",
    "model",
    "skills",
    "context_session_ids",
    "favorite",
    "notes",
}


def create_chat(
    db: Database,
    *,
    title: str = "",
    provider: str = "",
    model: str = "",
    skills: str = "",
    context_session_ids: str = "",
    favorite: int = 0,
    notes: str = "",
    user_id: str | None = None,
    chat_id: str | None = None,
) -> dict[str, Any]:
    identifier = chat_id or new_id()
    now = utcnow_iso()
    db.execute(
        """
        INSERT INTO chats (id, user_id, title, provider, model, skills,
                           context_session_ids, favorite, notes, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            identifier,
            user_id,
            _seal(db, "chats", "title", title, owner_id=user_id),
            provider,
            model,
            skills,
            context_session_ids,
            int(bool(favorite)),
            _seal(db, "chats", "notes", notes, owner_id=user_id),
            now,
            now,
        ),
    )
    return get_chat(db, identifier) or {}


def get_chat(db: Database, chat_id: str) -> dict[str, Any] | None:
    return _open_row(db, "chats", db.query_one("SELECT * FROM chats WHERE id = ?", (chat_id,)))


def list_chats(
    db: Database,
    *,
    user_id: str | None = None,
    limit: int = 200,
    tag_id: str = "",
    favorite: bool = False,
) -> list[dict[str, Any]]:
    """Chats auflisten (neueste zuerst) inkl. Nachrichtenanzahl und Vorschau.

    ``search`` läuft nicht in SQL, weil Titel versiegelt sind – der Router filtert
    die bereits autorisierten Zeilen nach dem Entschlüsseln.
    """
    clauses: list[str] = []
    params: list[Any] = []
    if user_id is not None:
        clauses.append("c.user_id = ?")
        params.append(user_id)
    if favorite:
        clauses.append("c.favorite = 1")
    if tag_id:
        clauses.append(
            "EXISTS (SELECT 1 FROM entity_tags et WHERE et.entity_kind = 'chat'"
            " AND et.entity_id = c.id AND et.tag_id = ?)"
        )
        params.append(str(tag_id))
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    params.append(max(1, min(int(limit), 1000)))
    rows = db.query(
        f"""
        SELECT c.*,
               (SELECT COUNT(*) FROM chat_messages m WHERE m.chat_id = c.id) AS message_count
        FROM chats c
        {where}
        ORDER BY c.updated_at DESC, c.id DESC
        LIMIT ?
        """,
        tuple(params),
    )
    opened = _open_rows(db, "chats", rows)
    for row in opened:
        row["preview"] = _chat_preview(db, str(row["id"]))
    return opened


def _chat_preview(db: Database, chat_id: str) -> str:
    """Kurz-Vorschau der letzten Nachricht (entschlüsselt, einzeilig)."""
    row = db.query_one(
        "SELECT role, content FROM chat_messages WHERE chat_id = ? ORDER BY rowid DESC LIMIT 1",
        (chat_id,),
    )
    if not row:
        return ""
    content = db.codec.open(
        "chat_messages", "content", row["content"], owner_id=chat_owner(db, chat_id)
    )
    if row["role"] == "assistant":
        content = re.sub(r"(?m)^#{1,6}\s+|\*\*", "", str(content or ""))
    text = " ".join(str(content or "").split())
    return text[:140]


def update_chat(db: Database, chat_id: str, **fields: Any) -> None:
    updates = {key: value for key, value in fields.items() if key in CHAT_FIELDS}
    if not updates:
        return
    updates = _seal_fields(db, "chats", updates, owner_id=chat_owner(db, chat_id))
    updates["updated_at"] = utcnow_iso()
    assignments = ", ".join(f"{key} = ?" for key in updates)
    db.execute(f"UPDATE chats SET {assignments} WHERE id = ?", (*updates.values(), chat_id))


def touch_chat(db: Database, chat_id: str) -> None:
    db.execute("UPDATE chats SET updated_at = ? WHERE id = ?", (utcnow_iso(), chat_id))


def delete_chat(db: Database, chat_id: str) -> None:
    db.execute("DELETE FROM chat_messages WHERE chat_id = ?", (chat_id,))
    db.execute("DELETE FROM chat_attachments WHERE chat_id = ?", (chat_id,))
    db.execute("DELETE FROM chats WHERE id = ?", (chat_id,))


# --- Chat-Nachrichten -------------------------------------------------------
def add_chat_message(
    db: Database,
    *,
    chat_id: str,
    role: str,
    content: str = "",
    reasoning: str = "",
    provider: str = "",
    model: str = "",
    status: str = "complete",
    error: str = "",
    attachments: str = "[]",
    sources: str = "[]",
    message_id: str | None = None,
) -> dict[str, Any]:
    identifier = message_id or new_id()
    owner = chat_owner(db, chat_id)
    db.execute(
        """
        INSERT INTO chat_messages (id, chat_id, role, content, reasoning, provider, model,
                                   status, error, attachments, sources, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            identifier,
            chat_id,
            role,
            _seal(db, "chat_messages", "content", content, owner_id=owner),
            _seal(db, "chat_messages", "reasoning", reasoning, owner_id=owner),
            provider,
            model,
            status,
            str(error or "")[:2000],
            _seal(db, "chat_messages", "attachments", attachments, owner_id=owner),
            _seal(db, "chat_messages", "sources", sources, owner_id=owner),
            utcnow_iso(),
        ),
    )
    return get_chat_message(db, identifier) or {}


def get_chat_message(db: Database, message_id: str) -> dict[str, Any] | None:
    return _open_row(
        db,
        "chat_messages",
        db.query_one("SELECT * FROM chat_messages WHERE id = ?", (message_id,)),
    )


def list_chat_messages(
    db: Database, chat_id: str, *, limit: int = 500
) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT * FROM chat_messages WHERE chat_id = ? ORDER BY rowid LIMIT ?",
        (chat_id, max(1, min(int(limit), 2000))),
    )
    return _open_rows(db, "chat_messages", rows)


def finish_chat_message(
    db: Database,
    message_id: str,
    *,
    status: str,
    content: str = "",
    reasoning: str = "",
    error: str = "",
) -> None:
    row = db.query_one("SELECT chat_id FROM chat_messages WHERE id = ?", (message_id,))
    owner = chat_owner(db, str((row or {}).get("chat_id") or "") or None)
    db.execute(
        "UPDATE chat_messages SET status = ?, content = ?, reasoning = ?, error = ? WHERE id = ?",
        (
            status,
            _seal(db, "chat_messages", "content", content, owner_id=owner),
            _seal(db, "chat_messages", "reasoning", reasoning, owner_id=owner),
            str(error or "")[:2000],
            message_id,
        ),
    )


# --- Chat-Anhänge -----------------------------------------------------------
def add_chat_attachment(
    db: Database,
    *,
    chat_id: str,
    kind: str,
    mime_type: str,
    filename: str,
    path: str,
    size_bytes: int = 0,
    attachment_id: str | None = None,
) -> dict[str, Any]:
    identifier = attachment_id or new_id()
    db.execute(
        """
        INSERT INTO chat_attachments (id, chat_id, message_id, kind, mime_type, filename,
                                      path, size_bytes, created_at)
        VALUES (?, ?, NULL, ?, ?, ?, ?, ?, ?)
        """,
        (
            identifier,
            chat_id,
            kind,
            mime_type,
            filename,
            path,
            int(size_bytes),
            utcnow_iso(),
        ),
    )
    return get_chat_attachment(db, identifier) or {}


def get_chat_attachment(db: Database, attachment_id: str) -> dict[str, Any] | None:
    return db.query_one("SELECT * FROM chat_attachments WHERE id = ?", (attachment_id,))


def list_chat_attachments(db: Database, chat_id: str) -> list[dict[str, Any]]:
    return db.query(
        "SELECT * FROM chat_attachments WHERE chat_id = ? ORDER BY created_at, id",
        (chat_id,),
    )


def attach_files_to_message(
    db: Database, *, chat_id: str, message_id: str, attachment_ids: list[str]
) -> list[dict[str, Any]]:
    """Anhänge einer Nachricht zuordnen; Rückgabe: die zugeordneten Datensätze."""
    attached: list[dict[str, Any]] = []
    for attachment_id in attachment_ids:
        row = get_chat_attachment(db, attachment_id)
        if row is None or str(row.get("chat_id")) != chat_id:
            continue
        db.execute(
            "UPDATE chat_attachments SET message_id = ? WHERE id = ?",
            (message_id, attachment_id),
        )
        row["message_id"] = message_id
        attached.append(row)
    return attached


# --- Benutzerdefinierte Chat-Skills -----------------------------------------
def create_custom_chat_skill(
    db: Database,
    *,
    key: str,
    title: str,
    description: str,
    instruction: str,
    owner_id: str | None = None,
    is_global: bool = False,
) -> None:
    db.execute(
        """
        INSERT INTO custom_chat_skills (key, owner_id, is_global, title, description,
                                        instruction, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(key) DO UPDATE SET
            owner_id = excluded.owner_id,
            is_global = excluded.is_global,
            title = excluded.title,
            description = excluded.description,
            instruction = excluded.instruction
        """,
        (
            key,
            owner_id,
            int(bool(is_global)),
            _seal(db, "custom_chat_skills", "title", title, owner_id=owner_id),
            _seal(db, "custom_chat_skills", "description", description, owner_id=owner_id),
            _seal(db, "custom_chat_skills", "instruction", instruction, owner_id=owner_id),
            utcnow_iso(),
        ),
    )


def list_custom_chat_skills(
    db: Database, *, owner_id: str | None = None, include_global: bool = True
) -> list[dict[str, Any]]:
    clauses: list[str] = []
    params: list[Any] = []
    if owner_id is not None:
        if include_global:
            clauses.append("(owner_id = ? OR is_global = 1)")
            params.append(str(owner_id))
        else:
            clauses.append("owner_id = ?")
            params.append(str(owner_id))
    where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
    rows = db.query(f"SELECT * FROM custom_chat_skills {where} ORDER BY key", tuple(params))
    return _open_rows(db, "custom_chat_skills", rows)


def get_custom_chat_skill(db: Database, key: str) -> dict[str, Any] | None:
    return _open_row(
        db, "custom_chat_skills",
        db.query_one("SELECT * FROM custom_chat_skills WHERE key = ?", (key,)),
    )


def update_custom_chat_skill(
    db: Database,
    *,
    key: str,
    title: str,
    description: str,
    instruction: str,
    is_global: bool,
) -> dict[str, Any] | None:
    """Eigenen Skill ändern (Besitzer bleibt erhalten, damit die Entschlüsselung passt)."""
    row = db.query_one("SELECT owner_id FROM custom_chat_skills WHERE key = ?", (key,))
    if row is None:
        return None
    owner_id = str(row.get("owner_id") or "") or None
    db.execute(
        """
        UPDATE custom_chat_skills
        SET title = ?, description = ?, instruction = ?, is_global = ?
        WHERE key = ?
        """,
        (
            _seal(db, "custom_chat_skills", "title", title, owner_id=owner_id),
            _seal(db, "custom_chat_skills", "description", description, owner_id=owner_id),
            _seal(db, "custom_chat_skills", "instruction", instruction, owner_id=owner_id),
            int(bool(is_global)),
            key,
        ),
    )
    return get_custom_chat_skill(db, key)


def delete_custom_chat_skill(db: Database, key: str) -> None:
    db.execute("DELETE FROM custom_chat_skills WHERE key = ?", (key,))


# --- Hardware-Schlüssel (FIDO2/WebAuthn) ------------------------------------
WEBAUTHN_CREDENTIAL_FIELDS = {
    "public_key",
    "aaguid",
    "sign_count",
    "last_used_at",
    "label",
    "transports",
    "usage",
}


def create_webauthn_credential(
    db: Database,
    *,
    user_id: str,
    credential_id: str,
    public_key: str,
    aaguid: str = "",
    sign_count: int = 0,
    transports: str = "",
    label: str = "",
    usage: str = "second_factor",
    credential_pk: str | None = None,
) -> dict[str, Any]:
    identifier = credential_pk or new_id()
    now = utcnow_iso()
    db.execute(
        """
        INSERT INTO webauthn_credentials (id, user_id, owner_id, credential_id,
            public_key, aaguid, sign_count, transports, label, usage, created_at, last_used_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            identifier,
            str(user_id),
            str(user_id),
            str(credential_id),
            str(public_key),
            str(aaguid or ""),
            int(sign_count or 0),
            str(transports or ""),
            _seal(db, "webauthn_credentials", "label", str(label or ""), owner_id=str(user_id)),
            str(usage or "second_factor"),
            now,
            "",
        ),
    )
    return get_webauthn_credential(db, identifier) or {}


def get_webauthn_credential(db: Database, identifier: str) -> dict[str, Any] | None:
    return _open_row(
        db, "webauthn_credentials",
        db.query_one("SELECT * FROM webauthn_credentials WHERE id = ?", (str(identifier),)),
    )


def get_webauthn_credential_by_credential_id(
    db: Database, credential_id: str
) -> dict[str, Any] | None:
    return _open_row(
        db, "webauthn_credentials",
        db.query_one(
            "SELECT * FROM webauthn_credentials WHERE credential_id = ?", (str(credential_id),)
        ),
    )


def list_webauthn_credentials(db: Database, user_id: str) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT * FROM webauthn_credentials WHERE user_id = ? ORDER BY created_at",
        (str(user_id),),
    )
    return _open_rows(db, "webauthn_credentials", rows)


def list_all_webauthn_credentials(db: Database) -> list[dict[str, Any]]:
    """Alle Schlüssel (für den passwortlosen Login ohne Benutzernamen)."""
    rows = db.query("SELECT * FROM webauthn_credentials ORDER BY created_at")
    return _open_rows(db, "webauthn_credentials", rows)


def list_webauthn_credentials_by_usage(
    db: Database, user_id: str, usage: str
) -> list[dict[str, Any]]:
    """Schlüssel eines Kontos mit bestimmtem Verwendungszweck."""
    rows = db.query(
        "SELECT * FROM webauthn_credentials WHERE user_id = ? AND usage = ? ORDER BY created_at",
        (str(user_id), str(usage)),
    )
    return _open_rows(db, "webauthn_credentials", rows)


def count_webauthn_credentials_by_usage(db: Database, user_id: str, usage: str) -> int:
    row = db.query_one(
        "SELECT COUNT(*) AS total FROM webauthn_credentials WHERE user_id = ? AND usage = ?",
        (str(user_id), str(usage)),
    )
    return int((row or {}).get("total") or 0)


def count_webauthn_credentials(db: Database, user_id: str) -> int:
    row = db.query_one(
        "SELECT COUNT(*) AS total FROM webauthn_credentials WHERE user_id = ?",
        (str(user_id),),
    )
    return int((row or {}).get("total") or 0)


def update_webauthn_credential(db: Database, identifier: str, **fields: Any) -> None:
    updates = {key: value for key, value in fields.items() if key in WEBAUTHN_CREDENTIAL_FIELDS}
    if not updates:
        return
    owner = str((db.query_one(
        "SELECT user_id FROM webauthn_credentials WHERE id = ?", (str(identifier),)
    ) or {}).get("user_id") or "")
    updates = _seal_fields(db, "webauthn_credentials", updates, owner_id=owner or None)
    assignments = ", ".join(f"{key} = ?" for key in updates)
    db.execute(
        f"UPDATE webauthn_credentials SET {assignments} WHERE id = ?",
        (*updates.values(), str(identifier)),
    )


def delete_webauthn_credential(db: Database, identifier: str) -> None:
    db.execute("DELETE FROM webauthn_credentials WHERE id = ?", (str(identifier),))


def delete_webauthn_credentials_for_user(db: Database, user_id: str) -> int:
    row = db.query_one(
        "SELECT COUNT(*) AS total FROM webauthn_credentials WHERE user_id = ?", (str(user_id),)
    )
    db.execute("DELETE FROM webauthn_credentials WHERE user_id = ?", (str(user_id),))
    return int((row or {}).get("total") or 0)


def create_webauthn_challenge(
    db: Database,
    *,
    user_id: str,
    purpose: str,
    state: dict[str, Any],
    ttl_seconds: int = 300,
    challenge_pk: str | None = None,
) -> str:
    identifier = challenge_pk or new_id()
    now = utcnow()
    db.execute(
        """
        INSERT INTO webauthn_challenges (id, user_id, purpose, state, created_at, expires_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (
            identifier,
            str(user_id or ""),
            str(purpose),
            json.dumps(state, separators=(",", ":")),
            now.isoformat(timespec="seconds"),
            (now + timedelta(seconds=int(ttl_seconds))).isoformat(timespec="seconds"),
        ),
    )
    return identifier


def get_webauthn_challenge(db: Database, identifier: str) -> dict[str, Any] | None:
    return db.query_one("SELECT * FROM webauthn_challenges WHERE id = ?", (str(identifier),))


def delete_webauthn_challenge(db: Database, identifier: str) -> None:
    db.execute("DELETE FROM webauthn_challenges WHERE id = ?", (str(identifier),))


def purge_expired_webauthn_challenges(db: Database, now_iso: str) -> int:
    row = db.query_one(
        "SELECT COUNT(*) AS total FROM webauthn_challenges WHERE expires_at < ?", (str(now_iso),)
    )
    db.execute("DELETE FROM webauthn_challenges WHERE expires_at < ?", (str(now_iso),))
    return int((row or {}).get("total") or 0)


# --- Aktivitätsprotokoll (eigenes Konto) ------------------------------------
def record_activity(
    db: Database,
    *,
    user_id: str,
    kind: str,
    entity_kind: str = "",
    entity_id: str = "",
    client: str = "",
    ip: str = "",
    details: dict[str, Any] | None = None,
) -> None:
    """Aktivität eines Kontos festhalten (``details`` als versiegeltes JSON)."""
    payload = ""
    if details is not None:
        payload = _seal(
            db,
            "user_activity",
            "details",
            json.dumps(details, ensure_ascii=False, separators=(",", ":")),
            owner_id=str(user_id),
        )
    db.execute(
        "INSERT INTO user_activity (user_id, kind, entity_kind, entity_id, client, ip,"
        " details, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            str(user_id),
            str(kind or "")[:60],
            str(entity_kind or "")[:60],
            str(entity_id or "")[:128],
            str(client or "")[:120],
            str(ip or "")[:64],
            str(payload or ""),
            utcnow_iso(),
        ),
    )


def list_user_activity(
    db: Database, user_id: str, cutoff_iso: str, limit: int = 30
) -> list[dict[str, Any]]:
    rows = db.query(
        "SELECT * FROM user_activity WHERE user_id = ? AND created_at >= ?"
        " ORDER BY id DESC LIMIT ?",
        (str(user_id), str(cutoff_iso), max(1, min(int(limit), 500))),
    )
    result: list[dict[str, Any]] = []
    for row in rows:
        params: dict[str, Any] = {}
        raw = str(row.get("details") or "")
        if raw:
            try:
                opened = db.codec.open(
                    "user_activity", "details", raw, owner_id=str(user_id)
                )
                parsed = json.loads(str(opened))
                if isinstance(parsed, dict):
                    params = parsed
            except (CryptoError, ValueError):
                params = {}
        item = dict(row)
        item["details"] = params
        result.append(item)
    return result


def purge_user_activity(db: Database, before_iso: str) -> int:
    row = (
        db.query_one(
            "SELECT COUNT(*) AS total FROM user_activity WHERE created_at < ?",
            (before_iso,),
        )
        or {}
    )
    db.execute("DELETE FROM user_activity WHERE created_at < ?", (before_iso,))
    return int(row.get("total") or 0)


# --- Farbige Tags (Plan 02) -------------------------------------------------
_TAG_SPACE = re.compile(r"\s+")


def normalize_tag(text: str) -> str:
    return _TAG_SPACE.sub(" ", str(text or "").strip()).lower()


def tag_key(db: Database, label: str) -> str:
    """Stabiler, nicht-klartextlicher Schlüssel für den Tag-Namen (HMAC).

    Erlaubt exakte SQL-Filterung, ohne den Tag im Klartext zu speichern. Der
    HMAC-Schlüssel kommt aus dem Feld-Codec (aus dem Master abgeleitet).
    """
    key = getattr(db.codec, "key", b"\x00" * 32) or b"\x00" * 32
    return hmac.new(key, normalize_tag(label).encode("utf-8"), hashlib.sha256).hexdigest()


def get_or_create_tag(
    db: Database, *, owner_id: str | None, label: str
) -> dict[str, Any]:
    owner = str(owner_id or "")
    key = tag_key(db, label)
    row = db.query_one(
        "SELECT * FROM tags WHERE owner_id = ? AND tag_key = ?", (owner, key)
    )
    if row is not None:
        return _open_row(db, "tags", row)
    identifier = new_id()
    db.execute(
        "INSERT INTO tags (id, owner_id, tag_key, label, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (
            identifier,
            owner,
            key,
            _seal(db, "tags", "label", label, owner_id=owner_id),
            utcnow_iso(),
        ),
    )
    return _open_row(db, "tags", db.query_one("SELECT * FROM tags WHERE id = ?", (identifier,)))


def list_tags(db: Database, *, owner_id: str | None = None) -> list[dict[str, Any]]:
    owner = str(owner_id or "")
    rows = _open_rows(
        db, "tags", db.query("SELECT * FROM tags WHERE owner_id = ?", (owner,))
    )
    rows.sort(key=lambda item: str(item.get("label") or "").lower())
    return rows


def update_tag(
    db: Database, tag_id: str, *, owner_id: str | None, label: str | None = None
) -> None:
    owner = str(owner_id or "")
    if label is not None:
        db.execute(
            "UPDATE tags SET label = ?, tag_key = ? WHERE id = ? AND owner_id = ?",
            (
                _seal(db, "tags", "label", label, owner_id=owner_id),
                tag_key(db, label),
                tag_id,
                owner,
            ),
        )


def delete_tag(db: Database, tag_id: str, *, owner_id: str | None = None) -> None:
    owner = str(owner_id or "")
    db.execute("DELETE FROM entity_tags WHERE tag_id = ? AND owner_id = ?", (tag_id, owner))
    db.execute("DELETE FROM tags WHERE id = ? AND owner_id = ?", (tag_id, owner))


def set_entity_tags(
    db: Database,
    *,
    owner_id: str | None,
    entity_kind: str,
    entity_id: str,
    tags: list[dict[str, str]],
) -> None:
    """Ersetzt die Tags einer Entität durch die übergebene Liste ``[{label}]``."""
    owner = str(owner_id or "")
    db.execute(
        "DELETE FROM entity_tags WHERE owner_id = ? AND entity_kind = ? AND entity_id = ?",
        (owner, entity_kind, entity_id),
    )
    for item in tags:
        label = str(item.get("label") or "").strip()
        if not label:
            continue
        tag = get_or_create_tag(db, owner_id=owner_id, label=label)
        db.execute(
            "INSERT OR IGNORE INTO entity_tags"
            " (id, owner_id, entity_kind, entity_id, tag_id, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (new_id(), owner, entity_kind, entity_id, tag["id"], utcnow_iso()),
        )


def list_entity_tags(
    db: Database, *, owner_id: str | None, entity_kind: str, entity_id: str
) -> list[dict[str, Any]]:
    return tags_for_entities(
        db, owner_id=owner_id, entity_kind=entity_kind, entity_ids=[entity_id]
    ).get(str(entity_id), [])


def tags_for_entities(
    db: Database,
    *,
    owner_id: str | None,
    entity_kind: str,
    entity_ids: list[str],
) -> dict[str, list[dict[str, Any]]]:
    """Tags für mehrere Entitäten auf einmal: ``{entity_id: [tag, …]}``."""
    owner = str(owner_id or "")
    result: dict[str, list[dict[str, Any]]] = {str(item): [] for item in entity_ids}
    if not entity_ids:
        return result
    placeholders = ",".join("?" for _ in entity_ids)
    rows = db.query(
        "SELECT e.entity_id AS entity_id, t.* FROM entity_tags e"
        " JOIN tags t ON t.id = e.tag_id"
        f" WHERE e.owner_id = ? AND e.entity_kind = ? AND e.entity_id IN ({placeholders})",
        (owner, entity_kind, *[str(item) for item in entity_ids]),
    )
    opened = _open_rows(db, "tags", rows)
    for row in opened:
        result.setdefault(str(row.get("entity_id")), []).append(
            {"id": row.get("id"), "label": row.get("label")}
        )
    return result


# --- Benutzer ---------------------------------------------------------------
USER_FIELDS = {
    "password_hash",
    "role",
    "is_active",
    "dek_wrapped",
    "must_change_password",
    "failed_attempts",
    "locked_until",
    "last_login",
    "totp_secret",
    "totp_enabled",
    "totp_confirmed_at",
    "context_latest_limit",
    "auth_mode",
}


def create_user(
    db: Database,
    *,
    username: str,
    password_hash: str,
    dek_wrapped: str,
    role: str = "user",
    must_change_password: bool = False,
    user_id: str | None = None,
) -> dict[str, Any]:
    identifier = user_id or new_id()
    db.execute(
        """
        INSERT INTO users (id, username, password_hash, role, dek_wrapped, is_active,
                           must_change_password, failed_attempts, created_at)
        VALUES (?, ?, ?, ?, ?, 1, ?, 0, ?)
        """,
        (
            identifier,
            username,
            password_hash,
            role,
            dek_wrapped,
            int(bool(must_change_password)),
            utcnow_iso(),
        ),
    )
    return get_user(db, identifier) or {}


def get_user(db: Database, user_id: str) -> dict[str, Any] | None:
    return db.query_one("SELECT * FROM users WHERE id = ?", (user_id,))


def get_user_by_name(db: Database, username: str) -> dict[str, Any] | None:
    return db.query_one(
        "SELECT * FROM users WHERE lower(username) = lower(?) LIMIT 1", (username.strip(),)
    )


def list_users(db: Database) -> list[dict[str, Any]]:
    return db.query("SELECT * FROM users ORDER BY lower(username)")


def update_user(db: Database, user_id: str, **fields: Any) -> None:
    updates = {key: value for key, value in fields.items() if key in USER_FIELDS}
    if not updates:
        return
    assignments = ", ".join(f"{key} = ?" for key in updates)
    db.execute(
        f"UPDATE users SET {assignments} WHERE id = ?",
        (*updates.values(), user_id),
    )


def delete_user(db: Database, user_id: str) -> None:
    db.execute("DELETE FROM auth_sessions WHERE user_id = ?", (user_id,))
    # Anmeldeverlauf gehört zum Konto und wird mitgelöscht (Datensparsamkeit).
    db.execute("DELETE FROM login_events WHERE user_id = ?", (user_id,))
    db.execute("DELETE FROM user_activity WHERE user_id = ?", (user_id,))
    db.execute("DELETE FROM users WHERE id = ?", (user_id,))


def count_users(db: Database, *, role: str | None = None) -> int:
    if role is None:
        row = db.query_one("SELECT COUNT(*) AS total FROM users")
    else:
        row = db.query_one("SELECT COUNT(*) AS total FROM users WHERE role = ?", (role,))
    return int((row or {}).get("total") or 0)


def assign_orphan_sessions(db: Database, user_id: str) -> int:
    """Übernimmt Sessions ohne Besitzer (Bestand vor der Benutzerverwaltung)."""
    row = db.query_one("SELECT COUNT(*) AS total FROM sessions WHERE user_id IS NULL") or {}
    total = int(row.get("total") or 0)
    if total:
        db.execute("UPDATE sessions SET user_id = ? WHERE user_id IS NULL", (user_id,))
    return total


# --- Anmelde-Sitzungen (Cookies/Bearer) -------------------------------------
def create_auth_session(
    db: Database,
    *,
    token_hash: str,
    user_id: str,
    csrf_token: str,
    expires_at: str,
    idle_expires_at: str,
) -> None:
    db.execute(
        """
        INSERT INTO auth_sessions (token_hash, user_id, csrf_token, created_at,
                                   expires_at, idle_expires_at)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        (token_hash, user_id, csrf_token, utcnow_iso(), expires_at, idle_expires_at),
    )


def get_auth_session(db: Database, token_hash: str) -> dict[str, Any] | None:
    return db.query_one("SELECT * FROM auth_sessions WHERE token_hash = ?", (token_hash,))


def touch_auth_session(db: Database, token_hash: str, idle_expires_at: str) -> None:
    db.execute(
        "UPDATE auth_sessions SET idle_expires_at = ? WHERE token_hash = ?",
        (idle_expires_at, token_hash),
    )


def delete_auth_session(db: Database, token_hash: str) -> None:
    db.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (token_hash,))


def delete_user_sessions(db: Database, user_id: str) -> None:
    db.execute("DELETE FROM auth_sessions WHERE user_id = ?", (user_id,))


def count_user_sessions(db: Database, user_id: str) -> int:
    row = db.query_one(
        "SELECT COUNT(*) AS total FROM auth_sessions WHERE user_id = ?", (str(user_id),)
    )
    return int((row or {}).get("total") or 0)


def purge_expired_auth_sessions(db: Database, now_iso: str) -> int:
    row = db.query_one(
        "SELECT COUNT(*) AS total FROM auth_sessions WHERE expires_at < ? OR idle_expires_at < ?",
        (now_iso, now_iso),
    ) or {}
    db.execute(
        "DELETE FROM auth_sessions WHERE expires_at < ? OR idle_expires_at < ?",
        (now_iso, now_iso),
    )
    return int(row.get("total") or 0)


# --- Geräte-Anmeldung (RFC 8628) --------------------------------------------
#: Spalten, die ``update_device_authorization`` ändern darf (kein freies SQL).
_DEVICE_AUTH_FIELDS = frozenset(
    {"status", "user_id", "last_poll_at", "interval_seconds"}
)


def create_device_authorization(
    db: Database,
    *,
    device_code_hash: str,
    user_code: str,
    expires_at: str,
    interval_seconds: int,
    client_name: str = "",
) -> None:
    db.execute(
        """
        INSERT INTO device_authorizations
            (device_code_hash, user_code, created_at, expires_at, interval_seconds,
             last_poll_at, status, user_id, client_name)
        VALUES (?, ?, ?, ?, ?, '', 'pending', NULL, ?)
        """,
        (
            device_code_hash,
            user_code,
            utcnow_iso(),
            expires_at,
            int(interval_seconds),
            str(client_name or ""),
        ),
    )


def get_device_authorization(db: Database, device_code_hash: str) -> dict[str, Any] | None:
    return db.query_one(
        "SELECT * FROM device_authorizations WHERE device_code_hash = ?",
        (device_code_hash,),
    )


def get_device_authorization_by_user_code(
    db: Database, user_code: str
) -> dict[str, Any] | None:
    return db.query_one(
        "SELECT * FROM device_authorizations WHERE user_code = ? "
        "ORDER BY created_at DESC LIMIT 1",
        (user_code,),
    )


def update_device_authorization(db: Database, device_code_hash: str, **fields: Any) -> None:
    clean = {key: value for key, value in fields.items() if key in _DEVICE_AUTH_FIELDS}
    if not clean:
        return
    columns = ", ".join(f"{key} = ?" for key in clean)
    params = list(clean.values()) + [device_code_hash]
    db.execute(
        f"UPDATE device_authorizations SET {columns} WHERE device_code_hash = ?",
        params,
    )


def delete_device_authorization(db: Database, device_code_hash: str) -> None:
    db.execute(
        "DELETE FROM device_authorizations WHERE device_code_hash = ?",
        (device_code_hash,),
    )


def purge_expired_device_authorizations(db: Database, now_iso: str) -> int:
    row = db.query_one(
        "SELECT COUNT(*) AS total FROM device_authorizations WHERE expires_at < ?",
        (now_iso,),
    ) or {}
    db.execute("DELETE FROM device_authorizations WHERE expires_at < ?", (now_iso,))
    return int(row.get("total") or 0)


# --- Login-Protokoll --------------------------------------------------------
def add_login_event(
    db: Database,
    *,
    user_id: str | None,
    username: str,
    success: bool,
    method: str,
    reason: str = "",
    ip: str = "",
    scope: str = "",
    client: str = "",
    user_agent: str = "",
    request_id: str = "",
) -> None:
    db.execute(
        "INSERT INTO login_events (at, user_id, username, success, method, reason,"
        " ip, scope, client, user_agent, request_id)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            utcnow_iso(),
            str(user_id) if user_id else None,
            str(username or ""),
            int(bool(success)),
            str(method or ""),
            str(reason or "")[:500],
            str(ip or "")[:64],
            str(scope or "")[:64],
            str(client or "")[:120],
            str(user_agent or "")[:300],
            str(request_id or "")[:32],
        ),
    )


def list_login_events(
    db: Database, *, user_id: str | None = None, limit: int = 50
) -> list[dict[str, Any]]:
    if user_id:
        rows = db.query(
            "SELECT * FROM login_events WHERE user_id = ? ORDER BY id DESC LIMIT ?",
            (str(user_id), max(1, min(int(limit), 500))),
        )
    else:
        rows = db.query(
            "SELECT * FROM login_events ORDER BY id DESC LIMIT ?",
            (max(1, min(int(limit), 500)),),
        )
    return rows


def purge_login_events(db: Database, before_iso: str) -> int:
    row = (
        db.query_one(
            "SELECT COUNT(*) AS total FROM login_events WHERE at < ?", (before_iso,)
        )
        or {}
    )
    db.execute("DELETE FROM login_events WHERE at < ?", (before_iso,))
    return int(row.get("total") or 0)


# --- Resumierbare Uploads (Plan 05) -----------------------------------------
def create_upload(
    db: Database,
    *,
    session_id: str,
    owner_id: str | None,
    extension: str,
    filename: str,
    size_bytes: int,
    title: str,
    language: str,
    speakers: int,
    auto_analyze: bool,
    upload_id: str | None = None,
) -> dict[str, Any]:
    identifier = upload_id or new_id()
    db.execute(
        """
        INSERT INTO uploads (id, owner_id, session_id, extension, filename, size_bytes,
                             received, title, language, speakers, auto_analyze, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, 'open', ?)
        """,
        (
            identifier,
            owner_id,
            session_id,
            extension,
            filename,
            int(size_bytes),
            title,
            language,
            int(speakers),
            int(bool(auto_analyze)),
            utcnow_iso(),
        ),
    )
    return get_upload(db, identifier) or {}


def get_upload(db: Database, upload_id: str) -> dict[str, Any] | None:
    return db.query_one("SELECT * FROM uploads WHERE id = ?", (upload_id,))


def update_upload(db: Database, upload_id: str, **fields: Any) -> None:
    allowed = {"received", "status", "size_bytes"}
    updates = {key: value for key, value in fields.items() if key in allowed}
    if not updates:
        return
    assignments = ", ".join(f"{key} = ?" for key in updates)
    db.execute(
        f"UPDATE uploads SET {assignments} WHERE id = ?", (*updates.values(), upload_id)
    )


def delete_upload(db: Database, upload_id: str) -> None:
    db.execute("DELETE FROM uploads WHERE id = ?", (upload_id,))


# --- Globale Personen (Plan 06) ---------------------------------------------
def create_person(db: Database, *, name: str, notes: str = "", person_id: str | None = None) -> dict[str, Any]:
    identifier = person_id or new_id()
    now = utcnow_iso()
    db.execute(
        "INSERT INTO people (id, name, notes, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
        (
            identifier,
            _seal(db, "people", "name", name),
            _seal(db, "people", "notes", notes),
            now,
            now,
        ),
    )
    return get_person(db, identifier) or {}


def get_person(db: Database, person_id: str) -> dict[str, Any] | None:
    return _open_row(db, "people", db.query_one("SELECT * FROM people WHERE id = ?", (person_id,)))


def list_people(db: Database) -> list[dict[str, Any]]:
    rows = _open_rows(db, "people", db.query("SELECT * FROM people"))
    rows.sort(key=lambda item: str(item.get("name") or "").lower())
    return rows


def update_person(
    db: Database, person_id: str, *, name: str | None = None, notes: str | None = None
) -> None:
    fields: dict[str, Any] = {}
    if name is not None:
        fields["name"] = _seal(db, "people", "name", name)
    if notes is not None:
        fields["notes"] = _seal(db, "people", "notes", notes)
    if not fields:
        return
    fields["updated_at"] = utcnow_iso()
    assignments = ", ".join(f"{key} = ?" for key in fields)
    db.execute(f"UPDATE people SET {assignments} WHERE id = ?", (*fields.values(), person_id))


def delete_person(db: Database, person_id: str) -> None:
    db.execute("UPDATE speaker_clusters SET person_id = NULL WHERE person_id = ?", (person_id,))
    db.execute("DELETE FROM person_aliases WHERE person_id = ?", (person_id,))
    db.execute("DELETE FROM people WHERE id = ?", (person_id,))


def assign_cluster_person(db: Database, cluster_id: str, person_id: str | None) -> dict[str, Any] | None:
    cluster = get_cluster(db, cluster_id)
    if cluster is None:
        return None
    db.execute("UPDATE speaker_clusters SET person_id = ? WHERE id = ?", (person_id, cluster_id))
    return cluster


def merge_people(
    db: Database, *, source_ids: list[str], target_id: str
) -> dict[str, Any] | None:
    """Mehrere Personen zu einer zusammenführen (dieselbe Person).

    Ordnet Cluster der Quellen der Zielperson zu und setzt die Sprecher-Labels
    in den betroffenen Sitzungen auf den Zielnamen (Labels sind versiegelt →
    je Cluster sequenziell).
    """
    target = get_person(db, target_id)
    if target is None:
        return None
    name = str(target.get("name") or "")
    affected: set[str] = set()
    for source in source_ids:
        source_id = str(source)
        if source_id == str(target_id):
            continue
        clusters = db.query("SELECT * FROM speaker_clusters WHERE person_id = ?", (source_id,))
        for cluster in clusters:
            db.execute(
                "UPDATE speaker_clusters SET person_id = ? WHERE id = ?",
                (target_id, cluster["id"]),
            )
            update_cluster(db, cluster["id"], label=name, profile_id=cluster["profile_id"])
            affected.add(str(cluster["session_id"]))
        db.execute(
            "INSERT OR REPLACE INTO person_aliases (alias_id, person_id, created_at) VALUES (?, ?, ?)",
            (source_id, target_id, utcnow_iso()),
        )
        db.execute("DELETE FROM people WHERE id = ?", (source_id,))
    return {"target": target_id, "sessions": sorted(affected)}


def person_stats(db: Database) -> dict[str, dict[str, int]]:
    rows = db.query(
        "SELECT person_id, COUNT(DISTINCT session_id) AS sessions,"
        " COALESCE(SUM(duration_ms), 0) AS duration FROM speaker_clusters"
        " WHERE person_id IS NOT NULL GROUP BY person_id"
    )
    return {
        str(row["person_id"]): {
            "sessions": int(row["sessions"]),
            "duration_ms": int(row["duration"]),
        }
        for row in rows
    }


# --- RAG-Embeddings (Plan 03) -----------------------------------------------
def replace_session_embeddings(
    db: Database, *, session_id: str, model: str, owner_id: str | None,
    vectors: list[tuple[int, str, int]],
) -> None:
    """Vektoren und Bereitschaft gemeinsam veröffentlichen (ein SQLite-Commit)."""
    now = utcnow_iso()
    rows = [
        (new_id(), segment_id, session_id, owner_id or "", model, dim,
         _seal(db, "segment_embeddings", "vector", vector, owner_id=owner_id), now)
        for segment_id, vector, dim in vectors
    ]
    with db.connection() as conn:
        conn.execute(
            "DELETE FROM segment_embeddings WHERE session_id = ? AND model = ?",
            (session_id, model),
        )
        conn.executemany(
            "INSERT INTO segment_embeddings"
            " (id, segment_id, session_id, owner_id, model, dim, vector, created_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows,
        )
        conn.execute(
            "INSERT OR REPLACE INTO rag_index_state"
            " (session_id, model, owner_id, status, updated_at) VALUES (?, ?, ?, 'ready', ?)",
            (session_id, model, owner_id, now),
        )


def list_segment_embeddings(
    db: Database,
    *,
    owner_id: str | None,
    model: str,
    session_ids: list[str] | None = None,
) -> list[dict[str, Any]]:
    owner = str(owner_id or "")
    if session_ids:
        placeholders = ",".join("?" for _ in session_ids)
        rows = db.query(
            "SELECT e.* FROM segment_embeddings e JOIN segments t"
            " ON t.id = e.segment_id AND t.session_id = e.session_id AND t.is_partial = 0"
            " WHERE e.owner_id = ? AND e.model = ?"
            f" AND e.session_id IN ({placeholders})",
            (owner, model, *[str(item) for item in session_ids]),
        )
    else:
        rows = db.query(
            "SELECT * FROM segment_embeddings WHERE owner_id = ? AND model = ?",
            (owner, model),
        )
    return _open_rows(db, "segment_embeddings", rows)


def delete_session_embeddings(db: Database, session_id: str, model: str | None = None) -> None:
    if model:
        db.execute(
            "DELETE FROM segment_embeddings WHERE session_id = ? AND model = ?",
            (session_id, model),
        )
    else:
        db.execute("DELETE FROM segment_embeddings WHERE session_id = ?", (session_id,))


def get_index_state(db: Database, session_id: str, model: str) -> dict[str, Any] | None:
    return db.query_one(
        "SELECT * FROM rag_index_state WHERE session_id = ? AND model = ?",
        (session_id, model),
    )


def indexed_session_ids(db: Database, model: str, session_id: str | None = None) -> set[str]:
    # Auch alte "ready"-Einträge können nach Neuverarbeitung noch auf
    # gelöschte Segment-IDs zeigen oder nur einen Teil der Segmente abdecken.
    scope = " AND r.session_id = ?" if session_id is not None else ""
    rows = db.query(
        """SELECT r.session_id FROM rag_index_state r
           JOIN sessions s ON s.id = r.session_id
           JOIN segments t ON t.session_id = r.session_id AND t.is_partial = 0
           LEFT JOIN segment_embeddings e ON e.segment_id = t.id AND e.model = r.model
               AND e.session_id = r.session_id AND e.owner_id = COALESCE(s.user_id, '')
           WHERE r.model = ? AND r.status = 'ready'
               AND COALESCE(r.owner_id, '') = COALESCE(s.user_id, '')"""
        + scope + " GROUP BY r.session_id HAVING COUNT(*) = COUNT(e.id)",
        (model, session_id) if session_id is not None else (model,),
    )
    return {str(row["session_id"]) for row in rows}
