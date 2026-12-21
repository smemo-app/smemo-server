"""SQLite-Persistenz (eine Datei, WAL, thread-lokale Verbindungen).

Bewusst ohne ORM: das Schema ist klein, die Zugriffe sind einfache Queries und
SQLite ist als „Local-First“-Store genau richtig für eine Einzelplatz-App.
"""

from __future__ import annotations

import asyncio
import sqlite3
import threading
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path
from typing import Any, TypeVar

from .db_crypto import FieldCodec

T = TypeVar("T")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
    id               TEXT PRIMARY KEY,
    title            TEXT NOT NULL,
    status           TEXT NOT NULL,
    stage_message    TEXT NOT NULL DEFAULT '',
    progress         INTEGER NOT NULL DEFAULT 0,
    error            TEXT NOT NULL DEFAULT '',
    language         TEXT NOT NULL DEFAULT '',
    detected_language TEXT NOT NULL DEFAULT '',
    language_report  TEXT NOT NULL DEFAULT '{}',
    recording_pauses TEXT NOT NULL DEFAULT '',
    source           TEXT NOT NULL DEFAULT 'upload',
    capture_source   TEXT NOT NULL DEFAULT '',
    live             INTEGER NOT NULL DEFAULT 0,
    duration_ms      INTEGER NOT NULL DEFAULT 0,
    original_filename TEXT NOT NULL DEFAULT '',
    diarization_used INTEGER NOT NULL DEFAULT 0,
    speaker_count    INTEGER NOT NULL DEFAULT 0,
    speaker_mode     TEXT NOT NULL DEFAULT '',
    active_variant   TEXT NOT NULL DEFAULT 'fast',
    processed_language TEXT NOT NULL DEFAULT '',
    processed_speaker_count INTEGER NOT NULL DEFAULT 0,
    language_mode    TEXT NOT NULL DEFAULT 'single',
    processed_language_mode TEXT NOT NULL DEFAULT '',
    -- STT-Vorgabe dieser Aufnahme (JSON) + zuletzt genutzte Konfiguration.
    stt_options      TEXT NOT NULL DEFAULT '',
    processed_stt_options TEXT NOT NULL DEFAULT '',
    -- Titelvorschlag (KI) bis zur Übernahme/Ablehnung durch den Nutzer.
    suggested_title  TEXT NOT NULL DEFAULT '',
    -- Auswertungs-Vorlage dieser Aufnahme (leer = keine automatische Auswertung).
    analyze_template TEXT NOT NULL DEFAULT '',
    favorite         INTEGER NOT NULL DEFAULT 0,
    notes            TEXT NOT NULL DEFAULT '',
    user_id          TEXT,
    folder_id        TEXT,
    -- Warteschlangen-Priorität (1 hoch … 3 niedrig, Standard 2).
    priority         INTEGER NOT NULL DEFAULT 2,
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    started_at       TEXT,
    completed_at     TEXT
);

CREATE TABLE IF NOT EXISTS tracks (
    id          TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    role        TEXT NOT NULL,
    position    INTEGER NOT NULL DEFAULT 0,
    pcm_path    TEXT,
    wav_path    TEXT,
    source_path TEXT,
    sample_rate INTEGER NOT NULL DEFAULT 16000,
    channels    INTEGER NOT NULL DEFAULT 1,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    chunk_seq   INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_tracks_session ON tracks(session_id);

CREATE TABLE IF NOT EXISTS segments (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id    TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    track_id      TEXT NOT NULL,
    start_ms      INTEGER NOT NULL,
    end_ms        INTEGER NOT NULL,
    text          TEXT NOT NULL,
    speaker_key   TEXT NOT NULL DEFAULT '',
    speaker_label TEXT NOT NULL DEFAULT '',
    is_partial    INTEGER NOT NULL DEFAULT 0,
    variant       TEXT NOT NULL DEFAULT 'fast',
    language      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_segments_session ON segments(session_id, start_ms);

CREATE TABLE IF NOT EXISTS speaker_clusters (
    id              TEXT PRIMARY KEY,
    session_id      TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    track_id        TEXT NOT NULL,
    cluster_key     TEXT NOT NULL,
    label           TEXT NOT NULL,
    role            TEXT NOT NULL DEFAULT '',
    profile_id      TEXT,
    suggested_profile_id TEXT,
    -- KI-Nachbearbeitung: Vorschlag für Name/Rolle, wenn nicht sicher genug.
    suggested_label TEXT,
    suggested_role  TEXT,
    suggestion_confidence INTEGER,
    voice_sample_ms INTEGER,
    person_id       TEXT,
    embedding_path  TEXT,
    segment_count   INTEGER NOT NULL DEFAULT 0,
    duration_ms     INTEGER NOT NULL DEFAULT 0,
    UNIQUE(session_id, track_id, cluster_key)
);

-- KI-Vorschläge zum Zusammenführen zweier Stimmen (unterhalb der Schwelle).
CREATE TABLE IF NOT EXISTS speaker_merge_suggestions (
    id          TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    source_key  TEXT NOT NULL,
    target_key  TEXT NOT NULL,
    confidence  INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    UNIQUE(session_id, source_key, target_key)
);
CREATE INDEX IF NOT EXISTS idx_merge_suggestions_session
    ON speaker_merge_suggestions(session_id);

-- KI-Vorschläge zur Umzuordnung einzelner Abschnitte ("wer sagt das?").
CREATE TABLE IF NOT EXISTS segment_speaker_suggestions (
    id          TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    segment_id  INTEGER NOT NULL,
    target_key  TEXT NOT NULL,
    confidence  INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    UNIQUE(session_id, segment_id)
);
CREATE INDEX IF NOT EXISTS idx_segment_suggestions_session
    ON segment_speaker_suggestions(session_id);

CREATE TABLE IF NOT EXISTS voice_profiles (
    id             TEXT PRIMARY KEY,
    user_id        TEXT,
    name           TEXT NOT NULL,
    embedding_path TEXT NOT NULL,
    sample_seconds REAL NOT NULL DEFAULT 0,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    id             TEXT PRIMARY KEY,
    username       TEXT NOT NULL UNIQUE,
    password_hash  TEXT NOT NULL,
    role           TEXT NOT NULL DEFAULT 'user',
    dek_wrapped    TEXT NOT NULL,
    is_active      INTEGER NOT NULL DEFAULT 1,
    must_change_password INTEGER NOT NULL DEFAULT 0,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until   TEXT,
    totp_secret    TEXT NOT NULL DEFAULT '',
    totp_enabled   INTEGER NOT NULL DEFAULT 0,
    totp_confirmed_at TEXT NOT NULL DEFAULT '',
    context_latest_limit INTEGER NOT NULL DEFAULT 5,
    -- Anmeldemodus: 'password' (Passwort, optional 2FA) oder 'passwordless'
    -- (nur Passkey; das Passwort ist dabei entwertet).
    auth_mode      TEXT NOT NULL DEFAULT 'password',
    created_at     TEXT NOT NULL,
    last_login     TEXT
);

CREATE TABLE IF NOT EXISTS auth_sessions (
    token_hash     TEXT PRIMARY KEY,
    user_id        TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    csrf_token     TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    expires_at     TEXT NOT NULL,
    idle_expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_auth_sessions_user ON auth_sessions(user_id);

-- Login-Protokoll (eigenes Konto): Zeit, Ergebnis, Client, IP, Netz, Methode
CREATE TABLE IF NOT EXISTS login_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    at          TEXT NOT NULL,
    user_id     TEXT,
    username    TEXT NOT NULL DEFAULT '',
    success     INTEGER NOT NULL DEFAULT 0,
    method      TEXT NOT NULL DEFAULT '',
    reason      TEXT NOT NULL DEFAULT '',
    ip          TEXT NOT NULL DEFAULT '',
    scope       TEXT NOT NULL DEFAULT '',
    client      TEXT NOT NULL DEFAULT '',
    user_agent  TEXT NOT NULL DEFAULT '',
    request_id  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_login_events_user ON login_events(user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_login_events_at ON login_events(at);

-- Hardware-Schlüssel (FIDO2/WebAuthn) je Benutzer. Der Public Key ist kein
-- Geheimnis; die Beschriftung wird pro Owner versiegelt.
CREATE TABLE IF NOT EXISTS webauthn_credentials (
    id            TEXT PRIMARY KEY,
    user_id       TEXT NOT NULL,
    owner_id      TEXT NOT NULL DEFAULT '',
    credential_id TEXT NOT NULL UNIQUE,
    public_key    TEXT NOT NULL,
    aaguid        TEXT NOT NULL DEFAULT '',
    sign_count    INTEGER NOT NULL DEFAULT 0,
    transports    TEXT NOT NULL DEFAULT '',
    label         TEXT NOT NULL DEFAULT '',
    -- Verwendungszweck: 'second_factor' (nach dem Passwort) oder
    -- 'passwordless' (Passkey für die passwortlose Anmeldung).
    usage         TEXT NOT NULL DEFAULT 'second_factor',
    created_at    TEXT NOT NULL,
    last_used_at  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_webauthn_credentials_user ON webauthn_credentials(user_id);

-- Kurzlebige WebAuthn-Challenges (Registration/Login), JSON-encoded state.
CREATE TABLE IF NOT EXISTS webauthn_challenges (
    id         TEXT PRIMARY KEY,
    user_id    TEXT NOT NULL DEFAULT '',
    purpose    TEXT NOT NULL DEFAULT '',
    state      TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_webauthn_challenges_expires ON webauthn_challenges(expires_at);

-- Geräte-Anmeldung (RFC 8628): Der Browser bestätigt einen kurzen Code, die
-- native App erhält danach die Sitzung. Der ``device_code`` liegt nur als Hash
-- vor; ``user_code`` ist der kurze, eintippbare Code für die Web-Seite.
CREATE TABLE IF NOT EXISTS device_authorizations (
    device_code_hash TEXT PRIMARY KEY,
    user_code        TEXT NOT NULL,
    created_at       TEXT NOT NULL,
    expires_at       TEXT NOT NULL,
    interval_seconds INTEGER NOT NULL DEFAULT 5,
    last_poll_at     TEXT NOT NULL DEFAULT '',
    status           TEXT NOT NULL DEFAULT 'pending',
    user_id          TEXT,
    client_name      TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_device_auth_user_code ON device_authorizations(user_code);
CREATE INDEX IF NOT EXISTS idx_device_auth_expires ON device_authorizations(expires_at);

-- Aktivitätsprotokoll (eigenes Konto): nachvollziehbarer Verlauf von
-- Änderungen/Aktionen. ``details`` enthält ein versiegeltes JSON.
CREATE TABLE IF NOT EXISTS user_activity (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     TEXT NOT NULL,
    kind        TEXT NOT NULL,
    entity_kind TEXT NOT NULL DEFAULT '',
    entity_id   TEXT NOT NULL DEFAULT '',
    client      TEXT NOT NULL DEFAULT '',
    ip          TEXT NOT NULL DEFAULT '',
    details     TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_user_activity_user ON user_activity(user_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_user_activity_at ON user_activity(created_at);

-- Schlüssel-Hierarchie (Envelope-Verschlüsselung pro Owner/Objekt)
CREATE TABLE IF NOT EXISTS keyrings (
    owner_id     TEXT PRIMARY KEY,
    kek_version  TEXT NOT NULL DEFAULT 'u1',
    created_at   TEXT NOT NULL,
    rotated_at   TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS keyring_versions (
    owner_id           TEXT NOT NULL,
    kek_version        TEXT NOT NULL,
    kek_wrapped        TEXT NOT NULL,
    kek_admin_wrapped  TEXT NOT NULL DEFAULT '',
    created_at         TEXT NOT NULL,
    PRIMARY KEY (owner_id, kek_version)
);
CREATE INDEX IF NOT EXISTS idx_keyring_versions_owner ON keyring_versions(owner_id);

-- Verpackte DEKs je Datei (envelope encryption; Header enthält denselben DEK)
CREATE TABLE IF NOT EXISTS file_keys (
    object_path  TEXT PRIMARY KEY,
    owner_id     TEXT NOT NULL,
    dek_wrapped  TEXT NOT NULL,
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_file_keys_owner ON file_keys(owner_id);

-- Manipulationssicheres Audit-Log für Admin-Zugriffe (Hash-Kette + HMAC)
CREATE TABLE IF NOT EXISTS key_access_log (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    at            TEXT NOT NULL,
    actor_id      TEXT NOT NULL,
    actor_name    TEXT NOT NULL DEFAULT '',
    action        TEXT NOT NULL,
    target_owner  TEXT NOT NULL,
    target_kind   TEXT NOT NULL,
    target_id     TEXT NOT NULL DEFAULT '',
    reason        TEXT NOT NULL DEFAULT '',
    request_id    TEXT NOT NULL DEFAULT '',
    details       TEXT NOT NULL DEFAULT '',
    prev_hash     TEXT NOT NULL DEFAULT '',
    entry_hash    TEXT NOT NULL,
    key_version   TEXT NOT NULL DEFAULT '',
    kid           TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_key_access_target ON key_access_log(target_owner, id);

CREATE TABLE IF NOT EXISTS analyses (
    id            TEXT PRIMARY KEY,
    session_id    TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    template_key  TEXT NOT NULL,
    title         TEXT NOT NULL DEFAULT '',
    model         TEXT NOT NULL DEFAULT '',
    provider      TEXT NOT NULL DEFAULT '',
    language      TEXT NOT NULL DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'running',
    content       TEXT NOT NULL DEFAULT '',
    error         TEXT NOT NULL DEFAULT '',
    duration_ms   INTEGER NOT NULL DEFAULT 0,
    -- Warteschlangen-Priorität (1 hoch … 3 niedrig, Standard 2).
    priority      INTEGER NOT NULL DEFAULT 2,
    created_at    TEXT NOT NULL,
    started_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_analyses_session ON analyses(session_id, created_at);

CREATE TABLE IF NOT EXISTS custom_prompts (
    key         TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    body        TEXT NOT NULL,
    provider    TEXT NOT NULL DEFAULT '',
    model       TEXT NOT NULL DEFAULT '',
    categories  TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL
);

-- Chats: freie Unterhaltungen mit dem Modell (getrennt von Auswertungen).
CREATE TABLE IF NOT EXISTS chats (
    id         TEXT PRIMARY KEY,
    user_id    TEXT,
    title      TEXT NOT NULL DEFAULT '',
    provider   TEXT NOT NULL DEFAULT '',
    model      TEXT NOT NULL DEFAULT '',
    skills     TEXT NOT NULL DEFAULT '',
    context_session_ids TEXT NOT NULL DEFAULT '',
    favorite   INTEGER NOT NULL DEFAULT 0,
    notes      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chats_user ON chats(user_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS chat_messages (
    id          TEXT PRIMARY KEY,
    chat_id     TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    role        TEXT NOT NULL,
    content     TEXT NOT NULL DEFAULT '',
    reasoning   TEXT NOT NULL DEFAULT '',
    provider    TEXT NOT NULL DEFAULT '',
    model       TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'complete',
    error       TEXT NOT NULL DEFAULT '',
    attachments TEXT NOT NULL DEFAULT '[]',
    sources     TEXT NOT NULL DEFAULT '[]',
    created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_messages_chat ON chat_messages(chat_id, created_at);

-- Anhänge (Bilder/Dateien) zu Chat-Nachrichten; Datei selbst liegt im Storage.
CREATE TABLE IF NOT EXISTS chat_attachments (
    id         TEXT PRIMARY KEY,
    chat_id    TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    message_id TEXT,
    kind       TEXT NOT NULL DEFAULT 'file',
    mime_type  TEXT NOT NULL DEFAULT '',
    filename   TEXT NOT NULL DEFAULT '',
    path       TEXT NOT NULL DEFAULT '',
    size_bytes INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_attachments_chat ON chat_attachments(chat_id, created_at);

-- Benutzerdefinierte Chat-Skills (parallel zu custom_prompts, aber separat).
CREATE TABLE IF NOT EXISTS custom_chat_skills (
    key         TEXT PRIMARY KEY,
    owner_id    TEXT,
    is_global   INTEGER NOT NULL DEFAULT 0,
    title       TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    instruction TEXT NOT NULL,
    created_at  TEXT NOT NULL
);



-- Ordner (Plan: Dateiverwaltung): nur Metadaten; Dateien bleiben im Storage.
-- ``parent_id`` erlaubt verschachtelte Ordner (Baum je Besitzer).
CREATE TABLE IF NOT EXISTS folders (
    id         TEXT PRIMARY KEY,
    owner_id   TEXT,
    name       TEXT NOT NULL DEFAULT '',
    parent_id  TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_folders_owner ON folders(owner_id, parent_id);

-- Tags (Plan 02): Master je Konto + Zuordnung zu Sessions/Chats
CREATE TABLE IF NOT EXISTS tags (
    id         TEXT PRIMARY KEY,
    owner_id   TEXT,
    tag_key    TEXT NOT NULL,
    label      TEXT NOT NULL DEFAULT '',
    color      TEXT NOT NULL DEFAULT '#5b9dff',
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_tags_owner_key ON tags(owner_id, tag_key);

CREATE TABLE IF NOT EXISTS entity_tags (
    id          TEXT PRIMARY KEY,
    owner_id    TEXT,
    entity_kind TEXT NOT NULL,
    entity_id   TEXT NOT NULL,
    tag_id      TEXT NOT NULL,
    created_at  TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_entity_tags_unique
    ON entity_tags(owner_id, entity_kind, entity_id, tag_id);
CREATE INDEX IF NOT EXISTS idx_entity_tags_lookup
    ON entity_tags(owner_id, entity_kind, tag_id);

-- Laufzeit-Einstellungen (Plan 10): u. a. rotierter Share-Token (nur Digest)
CREATE TABLE IF NOT EXISTS system_settings (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

-- RAG (Plan 03): Embeddings je Transkript-Segment + Index-Status.
CREATE TABLE IF NOT EXISTS segment_embeddings (
    id         TEXT PRIMARY KEY,
    segment_id INTEGER NOT NULL,
    session_id TEXT NOT NULL,
    owner_id   TEXT,
    model      TEXT NOT NULL,
    dim        INTEGER NOT NULL DEFAULT 0,
    vector     TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_seg_emb_unique
    ON segment_embeddings(segment_id, model);
CREATE INDEX IF NOT EXISTS idx_seg_emb_lookup
    ON segment_embeddings(owner_id, session_id, model);

CREATE TABLE IF NOT EXISTS rag_index_state (
    session_id TEXT NOT NULL,
    model      TEXT NOT NULL,
    owner_id   TEXT,
    status     TEXT NOT NULL DEFAULT 'ready',
    updated_at TEXT NOT NULL,
    PRIMARY KEY (session_id, model)
);

-- Segment-IDs ändern bei Neuverarbeitung; auch Umbenennungen ändern den
-- eingebetteten Text. Keine Invalidierung durch temporäre Live-Segmente.
CREATE TRIGGER IF NOT EXISTS rag_segment_changed
AFTER UPDATE OF text, speaker_label, is_partial ON segments
WHEN OLD.is_partial = 0 OR NEW.is_partial = 0
BEGIN
    DELETE FROM rag_index_state WHERE session_id = OLD.session_id;
END;
CREATE TRIGGER IF NOT EXISTS rag_segment_inserted
AFTER INSERT ON segments WHEN NEW.is_partial = 0
BEGIN
    DELETE FROM rag_index_state WHERE session_id = NEW.session_id;
END;
CREATE TRIGGER IF NOT EXISTS rag_segment_removed
AFTER DELETE ON segments WHEN OLD.is_partial = 0
BEGIN
    DELETE FROM rag_index_state WHERE session_id = OLD.session_id;
    DELETE FROM segment_embeddings WHERE segment_id = OLD.id;
END;

-- Globale Personen (Plan 06): admin-verwaltet, für Nutzer nicht einsehbar.
CREATE TABLE IF NOT EXISTS people (
    id         TEXT PRIMARY KEY,
    name       TEXT NOT NULL DEFAULT '',
    notes      TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS person_aliases (
    alias_id   TEXT PRIMARY KEY,
    person_id  TEXT NOT NULL,
    created_at TEXT NOT NULL
);

-- Resumierbare Uploads (Plan 05): Chunks werden serverseitig zusammengesetzt.
CREATE TABLE IF NOT EXISTS uploads (
    id           TEXT PRIMARY KEY,
    owner_id     TEXT,
    session_id   TEXT NOT NULL,
    extension    TEXT NOT NULL DEFAULT '',
    filename     TEXT NOT NULL DEFAULT '',
    size_bytes   INTEGER NOT NULL DEFAULT 0,
    received     INTEGER NOT NULL DEFAULT 0,
    title        TEXT NOT NULL DEFAULT '',
    language     TEXT NOT NULL DEFAULT '',
    speakers     INTEGER NOT NULL DEFAULT 0,
    auto_analyze INTEGER NOT NULL DEFAULT 0,
    status       TEXT NOT NULL DEFAULT 'open',
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    session_id TEXT NOT NULL REFERENCES sessions(id) ON DELETE CASCADE,
    level      TEXT NOT NULL DEFAULT 'info',
    message    TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_session ON events(session_id, id);
"""


class Database:
    """Dünner Wrapper um sqlite3 mit pro Thread eigener Verbindung."""

    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        self._local = threading.local()
        # Wird beim Start gesetzt (main.create_app) – Standard: keine Verschlüsselung.
        self.codec = FieldCodec.disabled()

    # -- Verbindung ----------------------------------------------------------
    def connection(self) -> sqlite3.Connection:
        conn: sqlite3.Connection | None = getattr(self._local, "connection", None)
        if conn is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(str(self.path), timeout=30.0)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=30000")
            self._local.connection = conn
        return conn

    def close(self) -> None:
        conn: sqlite3.Connection | None = getattr(self._local, "connection", None)
        if conn is not None:
            conn.close()
            self._local.connection = None

    # -- Queries -------------------------------------------------------------
    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        conn = self.connection()
        with conn:
            cursor = conn.execute(sql, params)
            return int(cursor.lastrowid or 0)

    def execute_many(self, sql: str, rows: Iterable[Sequence[Any]]) -> None:
        conn = self.connection()
        with conn:
            conn.executemany(sql, list(rows))

    def query(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        cursor = self.connection().execute(sql, params)
        return [dict(row) for row in cursor.fetchall()]

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        row = self.connection().execute(sql, params).fetchone()
        return dict(row) if row is not None else None

    def init_schema(self) -> None:
        conn = self.connection()
        with conn:
            conn.executescript(SCHEMA)
        self._migrate()

    def _migrate(self) -> None:
        """Ergänzt Spalten, die in älteren Datenbanken noch fehlen."""
        session_columns = {row["name"] for row in self.query("PRAGMA table_info(sessions)")}
        if "progress" not in session_columns:
            self.execute("ALTER TABLE sessions ADD COLUMN progress INTEGER NOT NULL DEFAULT 0")
        # Vorgabe für die Sprecherzahl (0 = automatisch erkennen).
        if "speaker_count" not in session_columns:
            self.execute(
                "ALTER TABLE sessions ADD COLUMN speaker_count INTEGER NOT NULL DEFAULT 0"
            )
        # Sprecher-Varianten (schnell vs. wort-genau) + zuletzt verarbeitete
        # Einstellungen (für die Knopf-Logik „Neu verarbeiten“).
        for column, ddl in (
            ("speaker_mode", "TEXT NOT NULL DEFAULT ''"),
            ("active_variant", "TEXT NOT NULL DEFAULT 'fast'"),
            ("processed_language", "TEXT NOT NULL DEFAULT ''"),
            ("processed_speaker_count", "INTEGER NOT NULL DEFAULT 0"),
            ("language_mode", "TEXT NOT NULL DEFAULT 'single'"),
            ("processed_language_mode", "TEXT NOT NULL DEFAULT ''"),
            ("stt_options", "TEXT NOT NULL DEFAULT ''"),
            ("processed_stt_options", "TEXT NOT NULL DEFAULT ''"),
            # KI-Titelvorschlag + gewählte Auswertungs-Vorlage je Aufnahme.
            ("suggested_title", "TEXT NOT NULL DEFAULT ''"),
            ("analyze_template", "TEXT NOT NULL DEFAULT ''"),
        ):
            if column not in session_columns:
                self.execute(f"ALTER TABLE sessions ADD COLUMN {column} {ddl}")

        # Segmente: Variante (fast | word), damit beide Ergebnisse umschaltbar bleiben.
        segment_columns = {row["name"] for row in self.query("PRAGMA table_info(segments)")}
        if segment_columns and "variant" not in segment_columns:
            self.execute("ALTER TABLE segments ADD COLUMN variant TEXT NOT NULL DEFAULT 'fast'")
        # Erkannte Sprache je Abschnitt (mehrsprachiger Modus).
        if segment_columns and "language" not in segment_columns:
            self.execute("ALTER TABLE segments ADD COLUMN language TEXT NOT NULL DEFAULT ''")
        # Erkannte Sprache + Sprachbericht (Sprachen/Dialekt je Aufnahme).
        if "detected_language" not in session_columns:
            self.execute(
                "ALTER TABLE sessions ADD COLUMN detected_language TEXT NOT NULL DEFAULT ''"
            )
        if "language_report" not in session_columns:
            self.execute(
                "ALTER TABLE sessions ADD COLUMN language_report TEXT NOT NULL DEFAULT '{}'"
            )
        # Benutzer-Zuordnung (Mehrbenutzer-Betrieb); Bestand wird beim
        # Admin-Bootstrap übernommen.
        if "user_id" not in session_columns:
            self.execute("ALTER TABLE sessions ADD COLUMN user_id TEXT")
        # Ordner-Zuordnung (Dateiverwaltung) für bestehende Datenbanken.
        if "folder_id" not in session_columns:
            self.execute("ALTER TABLE sessions ADD COLUMN folder_id TEXT")
        # Beginn der eigentlichen Verarbeitung (für die Admin-Warteschlange).
        if "started_at" not in session_columns:
            self.execute("ALTER TABLE sessions ADD COLUMN started_at TEXT")
        # Bestehende, abgeschlossene Sessions gelten als vollständig.
        self.execute("UPDATE sessions SET progress = 100 WHERE status = 'completed' AND progress = 0")

        # TOTP (2FA) für bestehende Datenbanken nachrüsten.
        user_columns = {row["name"] for row in self.query("PRAGMA table_info(users)")}
        for column, ddl in (
            ("totp_secret", "TEXT NOT NULL DEFAULT ''"),
            ("totp_enabled", "INTEGER NOT NULL DEFAULT 0"),
            ("totp_confirmed_at", "TEXT NOT NULL DEFAULT ''"),
            ("context_latest_limit", "INTEGER NOT NULL DEFAULT 5"),
            ("auth_mode", "TEXT NOT NULL DEFAULT 'password'"),
        ):
            if column not in user_columns:
                self.execute(f"ALTER TABLE users ADD COLUMN {column} {ddl}")

        # Hardware-Schlüssel: Verwendungszweck (2FA vs. passwortlos) nachrüsten.
        # Bestands-Schlüssel gelten als 2FA; die passwortlose Anmeldung muss
        # bewusst neu aktiviert werden (Kontomodus bleibt 'password').
        webauthn_columns = {
            row["name"] for row in self.query("PRAGMA table_info(webauthn_credentials)")
        }
        if webauthn_columns and "usage" not in webauthn_columns:
            self.execute(
                "ALTER TABLE webauthn_credentials ADD COLUMN usage TEXT NOT NULL DEFAULT 'second_factor'"
            )

        # Wiederherstellungscodes wurden entfernt; Altbestand aufräumen.
        self.execute("DROP TABLE IF EXISTS recovery_codes")

        analysis_columns = {row["name"] for row in self.query("PRAGMA table_info(analyses)")}
        if "provider" not in analysis_columns:
            self.execute("ALTER TABLE analyses ADD COLUMN provider TEXT NOT NULL DEFAULT ''")
        if "language" not in analysis_columns:
            self.execute("ALTER TABLE analyses ADD COLUMN language TEXT NOT NULL DEFAULT ''")
        # Warteschlange: Priorität + Beginn der Ausführung (für den Scheduler).
        if "priority" not in analysis_columns:
            self.execute("ALTER TABLE analyses ADD COLUMN priority INTEGER NOT NULL DEFAULT 2")
        if "started_at" not in analysis_columns:
            self.execute("ALTER TABLE analyses ADD COLUMN started_at TEXT")

        # Warteschlange: Priorität je Aufnahme nachrüsten.
        if "priority" not in session_columns:
            self.execute("ALTER TABLE sessions ADD COLUMN priority INTEGER NOT NULL DEFAULT 2")

        prompt_columns = {row["name"] for row in self.query("PRAGMA table_info(custom_prompts)")}
        for column in ("provider", "model", "categories"):
            if column not in prompt_columns:
                self.execute(
                    f"ALTER TABLE custom_prompts ADD COLUMN {column} TEXT NOT NULL DEFAULT ''"
                )

        profile_columns = {row["name"] for row in self.query("PRAGMA table_info(voice_profiles)")}
        if "user_id" not in profile_columns:
            self.execute("ALTER TABLE voice_profiles ADD COLUMN user_id TEXT")

        # Chat-Nachrichten: Reasoning-Text („Denken“) nachrüsten.
        message_columns = {row["name"] for row in self.query("PRAGMA table_info(chat_messages)")}
        if message_columns and "reasoning" not in message_columns:
            self.execute(
                "ALTER TABLE chat_messages ADD COLUMN reasoning TEXT NOT NULL DEFAULT ''"
            )

        if message_columns and "sources" not in message_columns:
            self.execute(
                "ALTER TABLE chat_messages ADD COLUMN sources TEXT NOT NULL DEFAULT '[]'"
            )

        # Globale Personenzuordnung (Plan 06) an Sprecher-Clustern nachrüsten.
        cluster_columns = {row["name"] for row in self.query("PRAGMA table_info(speaker_clusters)")}
        if cluster_columns and "role" not in cluster_columns:
            self.execute("ALTER TABLE speaker_clusters ADD COLUMN role TEXT NOT NULL DEFAULT ''")
        if cluster_columns and "person_id" not in cluster_columns:
            self.execute("ALTER TABLE speaker_clusters ADD COLUMN person_id TEXT")
        if cluster_columns and "suggested_profile_id" not in cluster_columns:
            self.execute("ALTER TABLE speaker_clusters ADD COLUMN suggested_profile_id TEXT")
        if cluster_columns and "voice_sample_ms" not in cluster_columns:
            self.execute("ALTER TABLE speaker_clusters ADD COLUMN voice_sample_ms INTEGER")
        # KI-Nachbearbeitung: Vorschläge für Name/Rolle an Clustern nachrüsten.
        for column, ddl in (
            ("suggested_label", "TEXT"),
            ("suggested_role", "TEXT"),
            ("suggestion_confidence", "INTEGER"),
        ):
            if cluster_columns and column not in cluster_columns:
                self.execute(f"ALTER TABLE speaker_clusters ADD COLUMN {column} {ddl}")

        # Roh-Upload-Pfad je Track (Plan 20: Dekodierung im Hintergrund) nachrüsten.
        track_columns = {row["name"] for row in self.query("PRAGMA table_info(tracks)")}
        if track_columns and "source_path" not in track_columns:
            self.execute("ALTER TABLE tracks ADD COLUMN source_path TEXT")

        # Chat-Skills: Benutzer-Owner + global-Flag nachrüsten.
        skill_columns = {row["name"] for row in self.query("PRAGMA table_info(custom_chat_skills)")}
        if skill_columns and "owner_id" not in skill_columns:
            self.execute("ALTER TABLE custom_chat_skills ADD COLUMN owner_id TEXT")
        if skill_columns and "is_global" not in skill_columns:
            self.execute(
                "ALTER TABLE custom_chat_skills ADD COLUMN is_global INTEGER NOT NULL DEFAULT 0"
            )

        # Favoriten/Notizen (Plan 02) + Chat-Kontext (Plan 03) nachrüsten.
        for column, ddl in (
            ("favorite", "INTEGER NOT NULL DEFAULT 0"),
            ("notes", "TEXT NOT NULL DEFAULT ''"),
            ("recording_pauses", "TEXT NOT NULL DEFAULT ''"),
        ):
            if column not in session_columns:
                self.execute(f"ALTER TABLE sessions ADD COLUMN {column} {ddl}")

        chat_columns = {row["name"] for row in self.query("PRAGMA table_info(chats)")}
        for column, ddl in (
            ("context_session_ids", "TEXT NOT NULL DEFAULT ''"),
            ("favorite", "INTEGER NOT NULL DEFAULT 0"),
            ("notes", "TEXT NOT NULL DEFAULT ''"),
        ):
            if chat_columns and column not in chat_columns:
                self.execute(f"ALTER TABLE chats ADD COLUMN {column} {ddl}")

        # Indizes auf Migrations-Spalten erst hier anlegen: ältere Datenbanken
        # kennen ``user_id`` noch nicht, ``CREATE INDEX`` würde sonst mit
        # "no such column: user_id" abbrechen (Serverstart fehlgeschlagen).
        self.execute("CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id)")
        self.execute("CREATE INDEX IF NOT EXISTS idx_profiles_user ON voice_profiles(user_id)")

    # -- Async-Brücke --------------------------------------------------------
    async def run(self, func: Callable[..., T], *args: Any, **kwargs: Any) -> T:
        """Führt eine synchrone DB-Funktion im Threadpool aus (Event-Loop bleibt frei)."""
        return await asyncio.to_thread(func, *args, **kwargs)

