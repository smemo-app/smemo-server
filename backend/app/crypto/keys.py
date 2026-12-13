"""Schlüsselverwaltung: Master-Key (versioniert), KEK-Ableitung, Admin-KEK.

Dateiformat ``master.key``:

* **Altbestand:** exakt 32 Byte (wird als Version ``v1`` gelesen).
* **Versioniert:** JSON ``{"v":2,"active":"v2","keys":{"v1":"<b64>","v2":"<b64>"}}``
  (Rechte 0600). Beim Rotieren kommt eine neue Version hinzu, die alte bleibt
  lesbar; erst nach der Migration darf sie entfernt werden.

Ableitung:

* ``KEK_vN = HKDF(master[N], info="smemo/kek/vN")``
* ``Admin-KEK_vN = HKDF(admin_key[N], info="smemo/admin-kek/vN")``
* ``Audit-Key_vN = HKDF(master[N], info="smemo/audit/v1")``
* ``file_key``/``db_key`` (Altbestand) bleiben aus der **ersten** Version
  abgeleitet, damit vorhandene Dateien/Felder lesbar bleiben.
"""

from __future__ import annotations

import base64
import json
import logging
import secrets
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from .envelope import fingerprint, open_key, parse, seal_key
from .errors import CryptoError

logger = logging.getLogger(__name__)

MASTER_KEY_BYTES = 32
DEK_BYTES = 32
DEFAULT_VERSION = "v1"
STATE_FORMAT = 2
KEK_INFO = "smemo/kek"
ADMIN_KEK_INFO = "smemo/admin-kek"
AUDIT_INFO = "smemo/audit/v1"
LEGACY_FILE_KEY_INFO = "smemo/files/v1"
LEGACY_DB_KEY_INFO = "smemo/db/v1"


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(str(text) + "=" * (-len(str(text)) % 4))
    except (ValueError, TypeError) as exc:
        raise CryptoError("Ungültiger Base64-Inhalt im Schlüssel-Envelope.") from exc


def _derive(master: bytes, info: str) -> bytes:
    return HKDF(
        algorithm=hashes.SHA256(),
        length=32,
        salt=None,
        info=info.encode("utf-8"),
    ).derive(master)


class Keyring:
    """Hält eine oder mehrere Master-Key-Versionen und leitet KEKs daraus ab."""

    def __init__(
        self,
        path: Path | str,
        *,
        create: bool = True,
        info_prefix: str = KEK_INFO,
    ) -> None:
        self.path = Path(path)
        self.create = bool(create)
        self.info_prefix = info_prefix
        self._keys: dict[str, bytes] = {}
        self._active: str = DEFAULT_VERSION
        self._loaded = False
        self._created = False

    # -- Datei ---------------------------------------------------------------
    def _ensure_state(self) -> None:
        if self._loaded:
            return
        if not self.path.is_file():
            if not self.create:
                raise CryptoError(
                    f"Master-Key fehlt ({self.path}). Datei anlegen oder "
                    "SMEMO_MASTER_KEY_FILE setzen."
                )
            self._keys = {DEFAULT_VERSION: secrets.token_bytes(MASTER_KEY_BYTES)}
            self._active = DEFAULT_VERSION
            self._created = True
            self._write_state()
            logger.warning(
                "Neuer %s erzeugt: %s – bitte getrennt von data/ sichern. "
                "Ohne diese Datei sind verschlüsselte Daten nicht lesbar.",
                "Admin-KEK" if self.info_prefix != KEK_INFO else "Master-Key",
                self.path,
            )
        else:
            raw = self.path.read_bytes()
            if len(raw) == MASTER_KEY_BYTES:
                self._keys = {DEFAULT_VERSION: raw}
                self._active = DEFAULT_VERSION
            else:
                try:
                    payload = json.loads(raw.decode("utf-8"))
                    stored = {
                        str(version): _b64decode(value)
                        for version, value in dict(payload["keys"]).items()
                    }
                    active = str(payload.get("active") or DEFAULT_VERSION)
                except (UnicodeDecodeError, ValueError, KeyError, TypeError) as exc:
                    raise CryptoError(
                        f"Master-Key-Datei ist beschädigt: {self.path}"
                    ) from exc
                if not stored or active not in stored:
                    raise CryptoError(f"Master-Key-Datei ist unvollständig: {self.path}")
                for version, key in stored.items():
                    if len(key) != MASTER_KEY_BYTES:
                        raise CryptoError(
                            f"Master-Key {version} hat {len(key)} statt "
                            f"{MASTER_KEY_BYTES} Byte: {self.path}"
                        )
                self._keys = stored
                self._active = active
        self._loaded = True

    def _write_state(self) -> None:
        """Zustand atomar schreiben (Altbestand als 32-Byte-Rohdatei)."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if set(self._keys) == {DEFAULT_VERSION} and self._active == DEFAULT_VERSION:
            payload = self._keys[DEFAULT_VERSION]
        else:
            payload = json.dumps(
                {
                    "v": STATE_FORMAT,
                    "active": self._active,
                    "keys": {
                        version: _b64encode(key) for version, key in self._keys.items()
                    },
                },
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        tmp = self.path.with_name(self.path.name + ".tmp")
        tmp.write_bytes(payload)
        try:
            tmp.chmod(0o600)
        except OSError:  # pragma: no cover - Windows/Container
            pass
        tmp.replace(self.path)

    # -- Versionen -----------------------------------------------------------
    @property
    def created(self) -> bool:
        self._ensure_state()
        return self._created

    @property
    def active_version(self) -> str:
        self._ensure_state()
        return self._active

    @property
    def versions(self) -> tuple[str, ...]:
        self._ensure_state()
        return tuple(sorted(self._keys))

    def master_for(self, version: str | None = None) -> bytes:
        self._ensure_state()
        name = str(version or self._active)
        key = self._keys.get(name)
        if key is None:
            raise CryptoError(f"Unbekannte Key-Version: {name} ({self.path})")
        return key

    @property
    def master(self) -> bytes:
        return self.master_for(self._active)

    def key_id_for(self, version: str | None = None) -> str:
        return fingerprint(self.master_for(version))

    @property
    def key_id(self) -> str:
        return self.key_id_for(self._active)

    # -- KEK -----------------------------------------------------------------
    def kek_for(self, version: str | None = None) -> bytes:
        name = str(version or self._active)
        return _derive(self.master_for(name), f"{self.info_prefix}/{name}")

    @property
    def kek(self) -> bytes:
        return self.kek_for(self._active)

    def audit_key_for(self, version: str | None = None) -> bytes:
        return _derive(self.master_for(version), AUDIT_INFO)

    @property
    def audit_key(self) -> bytes:
        return self.audit_key_for(self._active)

    # -- Altbestand (Stufe 2/3, globale Schlüssel) ---------------------------
    @property
    def legacy_version(self) -> str:
        self._ensure_state()
        return DEFAULT_VERSION if DEFAULT_VERSION in self._keys else self._active

    @property
    def file_key(self) -> bytes:
        return _derive(self.master_for(self.legacy_version), LEGACY_FILE_KEY_INFO)

    @property
    def db_key(self) -> bytes:
        return _derive(self.master_for(self.legacy_version), LEGACY_DB_KEY_INFO)

    # -- DEK-Helfer (Altbestand) --------------------------------------------
    def new_dek(self) -> bytes:
        return secrets.token_bytes(DEK_BYTES)

    def wrap_dek(self, dek: bytes, *, aad: str) -> str:
        """DEK mit dem aktiven KEK verpacken (Version steht im Envelope)."""
        return seal_key(self.kek, dek, aad=aad, version=self._active, kid=self.key_id)

    def unwrap_dek(self, envelope: str, *, aad: str) -> bytes:
        payload = parse(envelope)
        version = str((payload or {}).get("ver") or self._active)
        return open_key(self.kek_for(version), envelope, aad=aad)

    # -- Rotation ------------------------------------------------------------
    def rotate_master(self) -> str:
        """Neue Master-Key-Version anlegen und aktivieren (alte bleibt lesbar)."""
        self._ensure_state()
        numbers = [
            int(version[1:])
            for version in self._keys
            if version.startswith("v") and version[1:].isdigit()
        ]
        new_version = f"v{max(numbers, default=1) + 1}"
        self._keys[new_version] = secrets.token_bytes(MASTER_KEY_BYTES)
        self._active = new_version
        self._write_state()
        logger.warning(
            "Master-Key rotiert: neue Version %s (Key-ID %s). Alte Versionen "
            "bleiben lesbar – erst nach der Migration/Datenaktualisierung entfernen.",
            new_version,
            self.key_id_for(new_version),
        )
        return new_version

    def remove_version(self, version: str) -> None:
        """Version entfernen – **nur** wenn keine Daten mehr darauf verweisen."""
        self._ensure_state()
        if version == self._active:
            raise CryptoError("Die aktive Version kann nicht entfernt werden.")
        if version not in self._keys:
            return
        self._keys.pop(version)
        self._write_state()


__all__ = [
    "ADMIN_KEK_INFO",
    "CryptoError",
    "DEK_BYTES",
    "Keyring",
    "MASTER_KEY_BYTES",
]
