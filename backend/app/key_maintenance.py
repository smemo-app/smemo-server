"""Wartungsfunktionen für Schlüsselrotation und Bestandsmigration.

Wird von den Skripten ``rotate_keys.py``, ``seal_db.py`` und
``encrypt_files.py`` genutzt. Alle Operationen sind idempotent und können mit
``dry_run`` vorab geprüft werden.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Iterator

from . import repository as repo
from .config import Settings
from .crypto.audit import AuditLog
from .crypto.keys import Keyring
from .crypto.owners import SYSTEM_OWNER, KeyService
from .db import Database
from .db_crypto import SEALED_COLUMNS, FieldCodec, is_value_envelope
from .vault import FileVault

logger = logging.getLogger(__name__)

PRIMARY_KEYS = {
    "sessions": "id",
    "segments": "id",
    "speaker_clusters": "id",
    "voice_profiles": "id",
    "analyses": "id",
    "events": "id",
    "custom_prompts": "key",
    "chats": "id",
    "chat_messages": "id",
    "chat_attachments": "id",
    "custom_chat_skills": "key",
    "folders": "id",
    "tags": "id",
    "people": "id",
    "segment_embeddings": "id",
    "users": "id",
    "webauthn_credentials": "id",
    "user_activity": "id",
}

OWNER_COLUMNS = {
    "sessions": "user_id",
    "segments": "session_id",
    "speaker_clusters": "session_id",
    "voice_profiles": "user_id",
    "analyses": "session_id",
    "events": "session_id",
    "custom_prompts": "",
    "chats": "user_id",
    "chat_messages": "chat_id",
    "chat_attachments": "chat_id",
    "custom_chat_skills": "",
    "folders": "owner_id",
    "tags": "owner_id",
    "people": "",
    "segment_embeddings": "owner_id",
    "users": "id",
    "webauthn_credentials": "owner_id",
    "user_activity": "user_id",
}

FILE_DIRS = ("raw", "work", "exports", "profiles", "chats")
SEAL_DIRS = ("raw", "work", "profiles", "chats")
SEAL_SUFFIXES = {
    ".wav",
    ".pcm",
    ".mp3",
    ".m4a",
    ".flac",
    ".ogg",
    ".oga",
    ".opus",
    ".webm",
    ".aac",
    ".wma",
    ".mp4",
    ".aiff",
    ".npy",
    # Chat-Anhänge (Bilder/Dokumente)
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".webp",
    ".heic",
    ".bmp",
    ".svg",
    ".pdf",
    ".txt",
    ".md",
    ".csv",
    ".json",
    ".docx",
    ".xlsx",
}
TEMP_SUFFIXES = (".sealing", ".opening", ".rewrap", ".tmp", ".plain")


class KeyMaintenance:
    def __init__(
        self,
        data_dir: Path,
        db: Database,
        keyring: Keyring,
        admin_keyring: Keyring,
        keys: KeyService,
        codec: FieldCodec,
        vault: FileVault,
    ) -> None:
        self.data_dir = Path(data_dir)
        self.db = db
        self.keyring = keyring
        self.admin_keyring = admin_keyring
        self.keys = keys
        self.codec = codec
        self.vault = vault

    # -- Aufbau --------------------------------------------------------------
    @classmethod
    def build(cls, data_dir: Path) -> "KeyMaintenance":
        base = Path(data_dir).resolve()
        db_path = base / "smemo.sqlite3"
        if not db_path.is_file():
            raise SystemExit(f"Datenbank nicht gefunden: {db_path}")
        settings = Settings(data_dir=base, models_dir=base / "models")
        keyring = Keyring(
            settings.keyring_path, create=False
        )
        admin_keyring = Keyring(
            settings.admin_key_path, create=False, info_prefix="smemo/admin-kek"
        )
        db = Database(db_path)
        db.init_schema()
        audit = AuditLog(db, keyring)
        keys = KeyService(db, keyring, admin_keyring, audit)
        codec = FieldCodec(
            keyring.db_key, key_id=keyring.key_id, enabled=True, keys=keys
        )
        vault = FileVault(
            key=keyring.file_key,
            root=base,
            tmp_dir=base / "tmp",
            key_id=keyring.key_id,
            enabled=True,
            keys=keys,
            owner_for=lambda relative: repo.owner_for_path(db, relative),
        )
        return cls(base, db, keyring, admin_keyring, keys, codec, vault)

    def close(self) -> None:
        self.db.close()

    # -- Bestand -------------------------------------------------------------
    def owners(self) -> list[str]:
        rows = self.db.query("SELECT owner_id FROM keyrings ORDER BY owner_id")
        return [str(row["owner_id"]) for row in rows]

    def field_rows(self) -> Iterator[tuple[str, str, object, object, str]]:
        """Alle versiegelten Textwerte: (Tabelle, Spalte, PK, Wert, Owner)."""
        for table, columns in SEALED_COLUMNS.items():
            pk = PRIMARY_KEYS[table]
            owner_column = OWNER_COLUMNS.get(table, "")
            for column in columns:
                if owner_column:
                    sql = (
                        f"SELECT {pk} AS rowid, {column} AS value,"
                        f" {owner_column} AS owner_key FROM {table}"
                    )
                else:
                    sql = f"SELECT {pk} AS rowid, {column} AS value FROM {table}"
                for row in self.db.query(sql):
                    if table == "users":
                        # Bei Benutzern ist der Owner die Zeile selbst (id).
                        owner = str(row["owner_key"] or "") or SYSTEM_OWNER
                        yield table, column, row["rowid"], row["value"], owner
                        continue
                    record = {owner_column: row["owner_key"]} if owner_column else {}
                    owner = (
                        str(repo.owner_for_row(self.db, table, record) or "")
                        or SYSTEM_OWNER
                    )
                    yield table, column, row["rowid"], row["value"], owner

    # -- Rewrap --------------------------------------------------------------
    def rewrap_fields(
        self,
        *,
        owner_id: str | None = None,
        upgrade_legacy: bool = False,
        dry_run: bool = False,
    ) -> dict[str, int]:
        """DEKs der Textwerte auf die aktive User-KEK-Version umverpacken."""
        import json

        rewrapped = upgraded = skipped = 0
        for table, column, rowid, value, owner in self.field_rows():
            if owner_id and owner != owner_id:
                continue
            if not isinstance(value, str) or not value:
                skipped += 1
                continue
            new = value
            if is_value_envelope(value):
                payload = json.loads(value)
                if int(payload.get("v") or 0) >= 2:
                    new = self.codec.rewrap(
                        table, column, value, owner_id=owner
                    )
                elif upgrade_legacy:
                    plain = self.codec.open(table, column, value, owner_id=owner)
                    new = self.codec.seal(table, column, plain, owner_id=owner)
                    upgraded += 1
                else:
                    skipped += 1
                    continue
            elif upgrade_legacy:
                new = self.codec.seal(table, column, value, owner_id=owner)
                upgraded += 1
            else:
                skipped += 1
                continue
            if new == value:
                skipped += 1
                continue
            rewrapped += 1
            if not dry_run:
                self.db.execute(
                    f"UPDATE {table} SET {column} = ? WHERE {PRIMARY_KEYS[table]} = ?",
                    (new, rowid),
                )
        return {"rewrapped": rewrapped, "upgraded": upgraded, "skipped": skipped}

    def rewrap_files(
        self,
        *,
        owner_id: str | None = None,
        upgrade_legacy: bool = False,
        dry_run: bool = False,
    ) -> dict[str, int]:
        """Datei-DEKs im Header umverpacken (Chunks bleiben unverändert)."""
        from .crypto import files as sealed
        from .crypto import envelope

        rewrapped = upgraded = skipped = 0
        for base in FILE_DIRS:
            folder = self.data_dir / base
            if not folder.is_dir():
                continue
            for path in folder.rglob("*"):
                if not path.is_file() or path.name.endswith(TEMP_SUFFIXES):
                    continue
                relative = path.relative_to(self.data_dir).as_posix()
                owner = repo.owner_for_path(self.db, relative) or SYSTEM_OWNER
                if owner_id and owner != owner_id:
                    continue
                if sealed.is_sealed_v2(path):
                    _version, header, _offset = sealed.read_header(path)
                    current = self.keys.current_kek_version(owner)
                    if envelope.key_version(header.get("dek")) == current:
                        skipped += 1
                        continue
                    rewrapped += 1
                    if not dry_run:
                        self.vault.rewrap(path)
                    continue
                if sealed.is_sealed_file(path) and upgrade_legacy:
                    upgraded += 1
                    if not dry_run:
                        self.vault.upgrade(path)
                    continue
                if (
                    base in SEAL_DIRS
                    and path.suffix.lower() in SEAL_SUFFIXES
                    and not self.vault.is_sealed(path)
                ):
                    upgraded += 1
                    if not dry_run:
                        self.vault.seal_in_place(path)
                    continue
                skipped += 1
        return {"rewrapped": rewrapped, "upgraded": upgraded, "skipped": skipped}

    # -- Rotation ------------------------------------------------------------
    def rotate_master(self) -> str:
        return self.keys.rotate_master()

    def rotate_admin(self) -> str:
        """Neue Admin-KEK-Version aktivieren und Admin-Verpackungen erneuern."""
        version = self.admin_keyring.rotate_master()
        changed = self.keys.rewrap_wrappers()
        logger.warning(
            "Admin-KEK rotiert: %s, %d Verpackung(en) erneuert.", version, changed
        )
        return version

    def rotate_owner(self, owner_id: str, *, rewrap: bool = True) -> dict[str, object]:
        version = self.keys.rotate_owner_kek(owner_id)
        result: dict[str, object] = {"owner": owner_id, "kek_version": version}
        if rewrap:
            result["fields"] = self.rewrap_fields(owner_id=owner_id)
            result["files"] = self.rewrap_files(owner_id=owner_id)
        return result

    def retire_owner(self, owner_id: str) -> int:
        return self.keys.retire_versions(owner_id)

    def status(self) -> dict[str, object]:
        return {
            "master_version": self.keyring.active_version,
            "master_versions": list(self.keyring.versions),
            "admin_version": self.admin_keyring.active_version,
            "owners": len(self.owners()),
            "audit": self.keys.audit.verify(),
        }


__all__ = ["KeyMaintenance"]
