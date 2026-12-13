"""Transparente Datei-Verschlüsselung im Storage (Envelope, pro Datei).

Der ``FileVault`` verschlüsselt jede Datei mit einem **eigenen DEK**. Der DEK
wird mit dem User-KEK des Besitzers verpackt und im Datei-Header
(``SMEMOENC2``) abgelegt. Der Besitzer wird aus dem relativen Pfad abgeleitet
(Session → ``user_id``, Profil → ``user_id``, sonst ``system``).

Altbestand (``SMEMOENC1``, globaler Dateischlüssel) wird weiterhin gelesen.
``rewrap`` tauscht nur den DEK im Header – die Chunks bleiben byte-identisch.
"""

from __future__ import annotations

import hashlib
import io
import shutil
from pathlib import Path
from typing import Any, Callable

import numpy as np

from .crypto import CryptoError
from .crypto import files as sealed_files
from .crypto.owners import SYSTEM_OWNER, KeyService


class FileVault:
    def __init__(
        self,
        *,
        key: bytes | None = None,
        root: Path | str,
        tmp_dir: Path | str,
        key_id: str = "",
        enabled: bool = True,
        keys: KeyService | None = None,
        owner_for: Callable[[str], str | None] | None = None,
    ) -> None:
        self.key = key
        self.root = Path(root)
        self.tmp_dir = Path(tmp_dir)
        self.key_id = key_id
        self.enabled = bool(enabled)
        self.keys = keys
        self.owner_for = owner_for

    # -- Owner / AAD ---------------------------------------------------------
    def relative(self, path: Path | str) -> str:
        candidate = Path(path)
        try:
            return candidate.resolve().relative_to(self.root.resolve()).as_posix()
        except (ValueError, OSError):
            return candidate.name

    def owner_id(self, path: Path | str) -> str:
        relative = self.relative(path)
        owner = self.owner_for(relative) if self.owner_for else None
        return str(owner or SYSTEM_OWNER)

    def aad_for(self, path: Path | str) -> str:
        """Bindet den Ciphertext an den relativen Pfad (stabil, auch nach Neustart)."""
        return f"file:{self.relative(path)}"

    def _scope(self, path: Path | str) -> str:
        return f"file:{self.relative(path)}"

    # -- DEK-Registry (DB) ---------------------------------------------------
    def _db(self) -> Any:
        return getattr(self.keys, "db", None)

    def _store_dek(self, path: Path | str, owner_id: str, wrapped: str) -> None:
        """Verpackten Datei-DEK zusätzlich in ``file_keys`` ablegen."""
        db = self._db()
        if db is None:
            return
        from .utils import utcnow_iso

        db.execute(
            "INSERT INTO file_keys (object_path, owner_id, dek_wrapped, created_at)"
            " VALUES (?, ?, ?, ?) ON CONFLICT(object_path) DO UPDATE SET"
            " owner_id = excluded.owner_id, dek_wrapped = excluded.dek_wrapped",
            (self.relative(path), owner_id, wrapped, utcnow_iso()),
        )

    def _load_dek(self, path: Path | str) -> str | None:
        db = self._db()
        if db is None:
            return None
        row = db.query_one(
            "SELECT dek_wrapped FROM file_keys WHERE object_path = ?",
            (self.relative(path),),
        )
        return str((row or {}).get("dek_wrapped") or "") or None

    def forget(self, prefix: str) -> int:
        """Verpackte DEKs löschen, wenn Dateien/Ordner entfernt werden."""
        db = self._db()
        if db is None:
            return 0
        rows = db.query(
            "SELECT object_path FROM file_keys WHERE object_path LIKE ?",
            (f"{prefix}%",),
        )
        db.execute("DELETE FROM file_keys WHERE object_path LIKE ?", (f"{prefix}%",))
        return len(rows)

    # -- Prüfen / Versiegeln -------------------------------------------------
    def is_sealed(self, path: Path | str) -> bool:
        return sealed_files.is_sealed_file(path) or sealed_files.is_sealed_v2(path)

    def seal_in_place(self, path: Path | str) -> bool:
        """Klartextdatei an Ort und Stelle versiegeln (mehrfach aufrufbar)."""
        target = Path(path)
        if not self.enabled or not target.is_file() or self.is_sealed(target):
            return False
        if self.keys is None:  # Altbestand/Test: globaler Dateischlüssel (v1)
            sealed_files.seal_file(
                self.key or b"", target, target, aad=self.aad_for(target), key_id=self.key_id
            )
            return True
        return self._seal_envelope(target, target)

    def seal_from(self, source: Path | str, target: Path | str) -> Path:
        """Versiegelt ``source`` nach ``target`` (Quelle bleibt unverändert)."""
        target_path = Path(target)
        target_path.parent.mkdir(parents=True, exist_ok=True)
        if not self.enabled:
            shutil.copyfile(Path(source), target_path)
            return target_path
        if self.keys is None:
            return sealed_files.seal_file(
                self.key or b"",
                source,
                target_path,
                aad=self.aad_for(target_path),
                key_id=self.key_id,
            )
        self._seal_envelope(source, target_path)
        return target_path

    def _seal_envelope(self, source: Path, target: Path) -> bool:
        owner = self.owner_id(target)
        dek = self.keys.new_dek()
        envelope = self.keys.wrap_dek(owner, dek, scope=self._scope(target))
        sealed_files.seal_stream(
            dek, envelope, source, target, aad=self.aad_for(target)
        )
        self._store_dek(target, owner, envelope)
        return True

    # -- Lesen / Schreiben ---------------------------------------------------
    def read_bytes(self, path: Path | str) -> bytes:
        target = Path(path)
        raw = target.read_bytes()
        if not self.enabled:
            return raw
        if sealed_files.is_sealed_v2_bytes(raw):
            return self._read_envelope_bytes(target, raw)
        if not sealed_files.is_sealed_bytes(raw):
            return raw
        return sealed_files.open_bytes(self.key or b"", raw, aad=self.aad_for(target))

    def _read_envelope_bytes(self, path: Path, raw: bytes) -> bytes:
        if self.keys is None:
            raise CryptoError(
                "Datei ist im Envelope-Format, aber kein Key-Service konfiguriert."
            )
        _version, header, _offset = sealed_files.read_header(path)
        owner = self.owner_id(path)
        dek = self.keys.unwrap_dek(
            header.get("dek"),
            owner,
            scope=self._scope(path),
            target_kind="file",
            target_id=self.relative(path),
        )
        return sealed_files.open_bytes_v2(dek, raw, aad=self.aad_for(path))

    def write_bytes(self, path: Path | str, data: bytes) -> None:
        target = Path(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        if not self.enabled:
            target.write_bytes(data)
            return
        if self.keys is None:
            target.write_bytes(
                sealed_files.seal_bytes(
                    self.key or b"", data, aad=self.aad_for(target), key_id=self.key_id
                )
            )
            return
        owner = self.owner_id(target)
        dek = self.keys.new_dek()
        envelope = self.keys.wrap_dek(owner, dek, scope=self._scope(target))
        target.write_bytes(
            sealed_files.seal_bytes_v2(
                dek, envelope, data, aad=self.aad_for(target)
            )
        )
        self._store_dek(target, owner, envelope)

    # -- Wiedergabe / Verarbeitung ------------------------------------------
    def _unwrap_file_dek(self, path: Path, header: dict[str, Any]) -> bytes:
        if self.keys is None:
            raise CryptoError(
                "Datei ist im Envelope-Format, aber kein Key-Service konfiguriert."
            )
        # Maßgeblich ist der DB-Eintrag; der Header dient als Fallback/Backfill.
        wrapped = self._load_dek(path) or header.get("dek")
        if not wrapped:
            raise CryptoError("Verpackter Datei-DEK fehlt (Header und Datenbank).")
        owner = self.owner_id(path)
        dek = self.keys.unwrap_dek(
            wrapped,
            owner,
            scope=self._scope(path),
            target_kind="file",
            target_id=self.relative(path),
        )
        if not self._load_dek(path):
            self._store_dek(path, owner, str(wrapped))
        return dek

    def plain_path(self, path: Path | str) -> Path:
        """Lesbare Klartextdatei (versiegelte Dateien werden temporär entschlüsselt)."""
        source = Path(path)
        if not self.enabled or not self.is_sealed(source):
            return source
        stat = source.stat()
        seed = f"{self.aad_for(source)}|{stat.st_mtime_ns}|{stat.st_size}".encode()
        digest = hashlib.sha256(seed).hexdigest()[:16]
        cached = self.tmp_dir / f"plain-{digest}{source.suffix or '.bin'}"
        if cached.is_file():
            return cached
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        if sealed_files.is_sealed_v2(source):
            _version, header, _offset = sealed_files.read_header(source)
            return sealed_files.open_stream(
                self._unwrap_file_dek(source, header),
                source,
                cached,
                aad=self.aad_for(source),
            )
        return sealed_files.open_file(
            self.key or b"", source, cached, aad=self.aad_for(source)
        )

    # -- Rotation / Migration ------------------------------------------------
    def rewrap(self, path: Path | str) -> bool:
        """DEK im Header auf den aktuellen User-KEK umverpacken (Chunks bleiben)."""
        source = Path(path)
        if self.keys is None or not sealed_files.is_sealed_v2(source):
            return False
        _version, header, _offset = sealed_files.read_header(source)
        old = self._load_dek(source) or header.get("dek")
        if not old:
            return False
        owner = self.owner_id(source)
        new = self.keys.rewrap_dek(old, owner, scope=self._scope(source))
        if not new or new == old:
            return False
        chunk = int(header.get("chunk") or sealed_files.DEFAULT_CHUNK)
        sealed_files.copy_with_header(
            source, source, sealed_files.header_v2(new, chunk)
        )
        self._store_dek(source, owner, new)
        return True

    def upgrade(self, path: Path | str) -> bool:
        """Altbestand (v1, globaler Schlüssel) auf Envelope (v2) umstellen."""
        source = Path(path)
        if (
            self.keys is None
            or not sealed_files.is_sealed_file(source)
            or sealed_files.is_sealed_v2(source)
        ):
            return False
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        temp = self.tmp_dir / f"upgrade-{source.name}"
        try:
            sealed_files.open_file(
                self.key or b"", source, temp, aad=self.aad_for(source)
            )
            self._seal_envelope(temp, source)
        finally:
            temp.unlink(missing_ok=True)
        return True

    # -- NumPy (Sprecher-Embeddings) ------------------------------------------
    def save_npy(self, path: Path | str, array: Any) -> None:
        buffer = io.BytesIO()
        np.save(buffer, np.asarray(array, dtype=np.float32))
        self.write_bytes(path, buffer.getvalue())

    def load_npy(self, path: Path | str) -> np.ndarray | None:
        target = Path(path)
        if not target.is_file():
            return None
        return np.load(io.BytesIO(self.read_bytes(target)))


__all__ = ["FileVault"]
