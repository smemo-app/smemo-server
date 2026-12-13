"""Verschlüsselung: Envelope-Hierarchie, Feld-/Datei-Sealing, Audit.

Aufbau (Envelope-Verschlüsselung pro Objekt):

* **Master-Key** (32 Byte, versioniert) liegt *außerhalb* der Datenbank –
  ``<data>/keys/master.key`` (0600) oder als Docker-Secret
  (``SMEMO_MASTER_KEY_FILE``). Mehrere Versionen (``v1``, ``v2`` …) bleiben
  parallel lesbar.
* **KEK_vN** = HKDF(SHA-256) aus der Master-Version.
* **User-KEK** je Owner (Benutzer/System): zufällig, mit ``KEK`` **und** dem
  separaten **Admin-KEK** verpackt (Recovery/Support).
* **DEK je Objekt** (Datei/Textwert): zufällig, mit dem User-KEK verpackt und
  im Datei-Header bzw. Feld-Envelope gespeichert.

Damit sind Rotationen ohne Neuverschlüsselung der Nutzdaten möglich (nur
Verpackungen der DEKs/KEKs werden getauscht); Admin-Zugriffe werden in
``key_access_log`` (HMAC-Kette) protokolliert.
"""

from .errors import CryptoError
from .files import is_sealed_file, open_bytes, open_file, seal_bytes, seal_file
from .keys import Keyring
from .sealing import is_envelope, open_text, seal_text

__all__ = [
    "CryptoError",
    "Keyring",
    "is_envelope",
    "is_sealed_file",
    "open_bytes",
    "open_file",
    "open_text",
    "seal_bytes",
    "seal_file",
    "seal_text",
]
