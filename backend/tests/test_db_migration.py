"""Schema-Migration: bestehende Datenbanken müssen ohne Datenverlust starten."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from app.db import Database

# Datenbank-Stand vor der Benutzerverwaltung: keine ``user_id``-Spalten.
OLD_SCHEMA = """
CREATE TABLE sessions (
    id               TEXT PRIMARY KEY,
    title            TEXT NOT NULL,
    status           TEXT NOT NULL,
    stage_message    TEXT NOT NULL DEFAULT '',
    error            TEXT NOT NULL DEFAULT '',
    language         TEXT NOT NULL DEFAULT '',
    source           TEXT NOT NULL DEFAULT 'upload',
    capture_source   TEXT NOT NULL DEFAULT '',
    live             INTEGER NOT NULL DEFAULT 0,
    duration_ms      INTEGER NOT NULL DEFAULT 0,
    original_filename TEXT NOT NULL DEFAULT '',
    diarization_used INTEGER NOT NULL DEFAULT 0,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    completed_at     TEXT
);
CREATE TABLE voice_profiles (
    id             TEXT PRIMARY KEY,
    name           TEXT NOT NULL,
    embedding_path TEXT NOT NULL,
    sample_seconds REAL NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL
);
INSERT INTO sessions (id, title, status, created_at, updated_at)
VALUES ('a', 'Alt-Aufnahme', 'completed', '2025-01-01T10:00:00', '2025-01-01T10:00:00');
"""


def _old_database(path: Path) -> None:
    conn = sqlite3.connect(path)
    conn.executescript(OLD_SCHEMA)
    conn.commit()
    conn.close()


def _index_names(db: Database, table: str) -> set[str]:
    return {row["name"] for row in db.query(f"PRAGMA index_list({table})")}


def test_init_schema_migrates_old_database_without_user_id(tmp_path: Path) -> None:
    path = tmp_path / "smemo.db"
    _old_database(path)

    db = Database(path)
    db.init_schema()

    session_columns = {row["name"] for row in db.query("PRAGMA table_info(sessions)")}
    assert "user_id" in session_columns
    assert db.query_one("SELECT recording_pauses FROM sessions WHERE id = 'a'")["recording_pauses"] == ""
    profile_columns = {row["name"] for row in db.query("PRAGMA table_info(voice_profiles)")}
    assert "user_id" in profile_columns
    assert "idx_sessions_user" in _index_names(db, "sessions")
    assert "idx_profiles_user" in _index_names(db, "voice_profiles")
    # Bestandsdaten bleiben erhalten.
    assert db.query_one("SELECT title FROM sessions WHERE id = 'a'")["title"] == "Alt-Aufnahme"


def test_init_schema_is_idempotent(tmp_path: Path) -> None:
    path = tmp_path / "smemo.db"
    _old_database(path)

    Database(path).init_schema()
    db = Database(path)
    db.init_schema()
    assert db.query_one("SELECT COUNT(*) AS n FROM sessions")["n"] == 1


def test_existing_chat_messages_get_empty_sources(tmp_path: Path) -> None:
    db = Database(tmp_path / "smemo.db")
    db.execute(
        "CREATE TABLE chat_messages (id TEXT PRIMARY KEY, chat_id TEXT, "
        "content TEXT, created_at TEXT)"
    )
    db.execute("INSERT INTO chat_messages VALUES ('m', 'c', 'Alt', '2025-01-01')")
    db.init_schema()
    db.init_schema()
    assert db.query_one("SELECT content, sources FROM chat_messages") == {
        "content": "Alt", "sources": "[]",
    }


def test_existing_clusters_default_to_no_role(tmp_path):
    db = Database(tmp_path / "smemo.db")
    db.execute("CREATE TABLE speaker_clusters (id TEXT PRIMARY KEY, label TEXT)")
    db.execute("INSERT INTO speaker_clusters VALUES ('1', 'Alt')")
    db.init_schema()
    db.init_schema()
    assert db.query_one("SELECT label, role FROM speaker_clusters") == {"label": "Alt", "role": ""}
