"""Datei-Verschlüsselung (Stufe 2): Audio, Embeddings und andere Dateien.

Format einer versiegelten Datei::

    b"SMEMOENC1" | Header-JSON + b"\\n" | Chunk 0 | Chunk 1 | ...

* Header: ``{"v":1,"kind":"file","kid":"<key-id>","chunk":1048576}``
* Chunk:  Nonce (12 Byte) | AES-256-GCM-Ciphertext (Klartext + 16 Byte Tag)
* AAD je Chunk: ``b"<aad>#<index>"`` – verhindert Umsortieren/Austauschen von
  Chunks und bindet die Datei an ihren Pfad.

Ver- und Entschlüsselung laufen **chunkweise** (Standard 1 MiB), damit auch
stundenlange Aufnahmen ohne großen Speicherbedarf verarbeitet werden.
Klartext-Dateien (Altbestand) werden beim Lesen unverändert durchgereicht.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .errors import CryptoError

MAGIC = b"SMEMOENC1"
FILE_VERSION = 1
DEFAULT_CHUNK = 1024 * 1024
NONCE_BYTES = 12
TAG_BYTES = 16
HEADER_LIMIT = 4096


def is_sealed_bytes(data: bytes) -> bool:
    """True, wenn ``data`` mit dem Smemo-Datei-Header beginnt."""
    return bytes(data[: len(MAGIC)]) == MAGIC


def is_sealed_file(path: Path | str) -> bool:
    """Prüft (nur 9 Byte lesend), ob eine Datei versiegelt ist."""
    try:
        with open(path, "rb") as stream:
            return stream.read(len(MAGIC)) == MAGIC
    except OSError:
        return False


def _chunk_aad(aad: str, index: int) -> bytes:
    return f"{aad}#{index}".encode("utf-8")


def _header(kid: str, chunk_size: int) -> bytes:
    payload: dict[str, object] = {"v": FILE_VERSION, "kind": "file", "chunk": int(chunk_size)}
    if kid:
        payload["kid"] = kid
    return json.dumps(payload, separators=(",", ":")).encode("utf-8")


def _parse_header(blob: bytes) -> tuple[dict[str, object], int]:
    """Header am Anfang eines Puffers lesen (für kleine In-Memory-Dateien)."""
    if not is_sealed_bytes(blob):
        raise CryptoError("Datei ist nicht verschlüsselt.")
    end = blob.find(b"\n", len(MAGIC))
    if end == -1:
        raise CryptoError("Verschlüsselte Datei hat keinen gültigen Header.")
    try:
        payload = json.loads(blob[len(MAGIC) : end].decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise CryptoError("Header der verschlüsselten Datei ist beschädigt.") from exc
    if not isinstance(payload, dict) or payload.get("kind") != "file":
        raise CryptoError("Unbekanntes Dateiformat (Header passt nicht).")
    return payload, end + 1


def seal_bytes(
    key: bytes,
    data: bytes,
    *,
    aad: str,
    key_id: str = "",
    chunk_size: int = DEFAULT_CHUNK,
) -> bytes:
    """Verschlüsselt ``data`` vollständig im Speicher (für kleine Dateien wie .npy)."""
    size = max(1, int(chunk_size))
    aes = AESGCM(key)
    out = bytearray(MAGIC + _header(key_id, size) + b"\n")
    for index, start in enumerate(range(0, len(data), size)):
        block = data[start : start + size]
        nonce = secrets.token_bytes(NONCE_BYTES)
        out += nonce + aes.encrypt(nonce, block, _chunk_aad(aad, index))
    return bytes(out)


def seal_file(
    key: bytes,
    source: Path | str,
    target: Path | str,
    *,
    aad: str,
    key_id: str = "",
    chunk_size: int = DEFAULT_CHUNK,
) -> Path:
    """Versiegelt ``source`` chunkweise nach ``target`` (atomar via ``os.replace``)."""
    source_path = Path(source)
    target_path = Path(target)
    size = max(1, int(chunk_size))
    aes = AESGCM(key)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = target_path.with_name(target_path.name + ".sealing")
    try:
        with source_path.open("rb") as src, tmp.open("wb") as dst:
            dst.write(MAGIC + _header(key_id, size) + b"\n")
            index = 0
            while True:
                block = src.read(size)
                if not block:
                    break
                nonce = secrets.token_bytes(NONCE_BYTES)
                dst.write(nonce + aes.encrypt(nonce, block, _chunk_aad(aad, index)))
                index += 1
        os.replace(tmp, target_path)
    finally:
        tmp.unlink(missing_ok=True)
    return target_path


def _read_header_stream(stream) -> dict[str, object]:
    """Liest den JSON-Header zeilenweise aus einem offenen Bytestrom."""
    line = bytearray()
    while True:
        byte = stream.read(1)
        if not byte:
            raise CryptoError("Header der verschlüsselten Datei fehlt.")
        if byte == b"\n":
            break
        line += byte
        if len(line) > HEADER_LIMIT:
            raise CryptoError("Header der verschlüsselten Datei ist zu lang.")
    try:
        payload = json.loads(bytes(line).decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise CryptoError("Header der verschlüsselten Datei ist beschädigt.") from exc
    if not isinstance(payload, dict) or payload.get("kind") != "file":
        raise CryptoError("Unbekanntes Dateiformat (Header passt nicht).")
    return payload


def open_file(key: bytes, source: Path | str, target: Path | str, *, aad: str) -> Path:
    """Entschlüsselt ``source`` chunkweise nach ``target``; Klartext wird kopiert."""
    source_path = Path(source)
    target_path = Path(target)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = target_path.with_name(target_path.name + ".opening")
    try:
        with source_path.open("rb") as src, tmp.open("wb") as dst:
            magic = src.read(len(MAGIC))
            if magic != MAGIC:  # Altbestand: unverschlüsselt weiterreichen
                dst.write(magic)
                shutil.copyfileobj(src, dst, DEFAULT_CHUNK)
            else:
                header = _read_header_stream(src)
                size = int(header.get("chunk") or DEFAULT_CHUNK)
                aes = AESGCM(key)
                index = 0
                while True:
                    nonce = src.read(NONCE_BYTES)
                    if not nonce:
                        break
                    if len(nonce) < NONCE_BYTES:
                        raise CryptoError("Verschlüsselte Datei ist abgeschnitten.")
                    sealed = src.read(size + TAG_BYTES)
                    if len(sealed) < TAG_BYTES:
                        raise CryptoError("Verschlüsselte Datei ist abgeschnitten.")
                    try:
                        dst.write(aes.decrypt(nonce, sealed, _chunk_aad(aad, index)))
                    except Exception as exc:  # noqa: BLE001
                        raise CryptoError(
                            "Datei konnte nicht entschlüsselt werden "
                            "(falscher Schlüssel oder manipuliert)."
                        ) from exc
                    index += 1
        os.replace(tmp, target_path)
    finally:
        tmp.unlink(missing_ok=True)
    return target_path


def open_bytes(key: bytes, blob: bytes, *, aad: str) -> bytes:
    """Entschlüsselt ``blob``; nicht versiegelte Daten kommen unverändert zurück."""
    if not is_sealed_bytes(blob):
        return blob
    header, offset = _parse_header(blob)
    size = int(header.get("chunk") or DEFAULT_CHUNK)
    aes = AESGCM(key)
    out = bytearray()
    index = 0
    while offset < len(blob):
        nonce = blob[offset : offset + NONCE_BYTES]
        offset += NONCE_BYTES
        end = offset + size + TAG_BYTES
        sealed = blob[offset:end]
        offset = end
        try:
            out += aes.decrypt(nonce, sealed, _chunk_aad(aad, index))
        except Exception as exc:  # noqa: BLE001 - GCM-Fehler = falscher Schlüssel/Manipulation
            raise CryptoError(
                "Datei konnte nicht entschlüsselt werden (falscher Schlüssel oder manipuliert)."
            ) from exc
        index += 1
    return bytes(out)


MAGIC_V2 = b"SMEMOENC2"


def read_header(path: Path | str) -> tuple[int, dict[str, object], int]:
    """Format und Header einer Datei lesen.

    Rückgabe: ``(version, header, offset)`` – ``version`` 0 = unverschlüsselt,
    1 = Altbestand (globaler Schlüssel), 2 = Envelope (DEK im Header).
    """
    target = Path(path)
    with target.open("rb") as stream:
        magic = stream.read(len(MAGIC_V2))
        if magic[: len(MAGIC)] == MAGIC:
            version = 1
        elif magic == MAGIC_V2:
            version = 2
        else:
            return 0, {}, 0
        end = _read_header_end(stream, magic)
        stream.seek(len(magic))
        payload = stream.read(end - len(magic))
    try:
        header = json.loads(payload.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise CryptoError("Header der verschlüsselten Datei ist beschädigt.") from exc
    if not isinstance(header, dict) or header.get("kind") != "file":
        raise CryptoError("Unbekanntes Dateiformat (Header passt nicht).")
    return version, header, end


def _read_header_end(stream, magic: bytes) -> int:
    """Offset direkt hinter dem Header (zeilenbasiert, begrenzt)."""
    stream.seek(len(magic))
    length = 0
    while True:
        byte = stream.read(1)
        if not byte:
            raise CryptoError("Header der verschlüsselten Datei fehlt.")
        length += 1
        if byte == b"\n":
            if length <= 1:
                raise CryptoError("Header der verschlüsselten Datei ist leer.")
            return len(magic) + length
        if length > HEADER_LIMIT:
            raise CryptoError("Header der verschlüsselten Datei ist zu lang.")


def header_v2(dek_envelope: str, chunk_size: int) -> bytes:
    payload = {
        "v": 2,
        "kind": "file",
        "chunk": int(chunk_size),
        "dek": dek_envelope,
    }
    return (
        MAGIC_V2
        + json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
        + b"\n"
    )


def seal_stream(
    dek: bytes,
    dek_envelope: str,
    source: Path | str,
    target: Path | str,
    *,
    aad: str,
    chunk_size: int = DEFAULT_CHUNK,
) -> Path:
    """Datei mit objekteigenem DEK verschlüsseln (Header enthält den DEK)."""
    source_path = Path(source)
    target_path = Path(target)
    size = max(1, int(chunk_size))
    aes = AESGCM(dek)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = target_path.with_name(target_path.name + ".sealing")
    try:
        with source_path.open("rb") as src, tmp.open("wb") as dst:
            dst.write(header_v2(dek_envelope, size))
            index = 0
            while True:
                block = src.read(size)
                if not block:
                    break
                nonce = secrets.token_bytes(NONCE_BYTES)
                dst.write(nonce + aes.encrypt(nonce, block, _chunk_aad(aad, index)))
                index += 1
        os.replace(tmp, target_path)
    finally:
        tmp.unlink(missing_ok=True)
    return target_path


def open_stream(
    dek: bytes, source: Path | str, target: Path | str, *, aad: str
) -> Path:
    """v2-Datei mit ``dek`` entschlüsseln (v1/Plaintext macht der Aufrufer)."""
    source_path = Path(source)
    target_path = Path(target)
    target_path.parent.mkdir(parents=True, exist_ok=True)
    tmp = target_path.with_name(target_path.name + ".opening")
    try:
        with source_path.open("rb") as src, tmp.open("wb") as dst:
            if src.read(len(MAGIC_V2)) != MAGIC_V2:
                raise CryptoError("Datei ist nicht im Envelope-Format (v2).")
            header = _read_header_stream(src)
            size = int(header.get("chunk") or DEFAULT_CHUNK)
            aes = AESGCM(dek)
            index = 0
            while True:
                nonce = src.read(NONCE_BYTES)
                if not nonce:
                    break
                if len(nonce) < NONCE_BYTES:
                    raise CryptoError("Verschlüsselte Datei ist abgeschnitten.")
                sealed = src.read(size + TAG_BYTES)
                if len(sealed) < TAG_BYTES:
                    raise CryptoError("Verschlüsselte Datei ist abgeschnitten.")
                try:
                    dst.write(aes.decrypt(nonce, sealed, _chunk_aad(aad, index)))
                except Exception as exc:  # noqa: BLE001
                    raise CryptoError(
                        "Datei konnte nicht entschlüsselt werden "
                        "(falscher Schlüssel oder manipuliert)."
                    ) from exc
                index += 1
        os.replace(tmp, target_path)
    finally:
        tmp.unlink(missing_ok=True)
    return target_path
def copy_with_header(source: Path | str, target: Path | str, header: bytes) -> Path:
    """Chunks unverändert übernehmen und nur den Header ersetzen (Rewrap)."""
    source_path = Path(source)
    target_path = Path(target)
    tmp = target_path.with_name(target_path.name + ".rewrap")
    try:
        with source_path.open("rb") as src, tmp.open("wb") as dst:
            magic = src.read(len(MAGIC_V2))
            offset = _read_header_end(src, magic)
            dst.write(header)
            src.seek(offset)
            shutil.copyfileobj(src, dst, DEFAULT_CHUNK)
        os.replace(tmp, target_path)
    finally:
        tmp.unlink(missing_ok=True)
    return target_path


def seal_bytes_v2(
    dek: bytes,
    dek_envelope: str,
    data: bytes,
    *,
    aad: str,
    chunk_size: int = DEFAULT_CHUNK,
) -> bytes:
    """Kleine Dateien (z. B. ``.npy``) im Envelope-Format verschlüsseln."""
    size = max(1, int(chunk_size))
    aes = AESGCM(dek)
    out = bytearray(header_v2(dek_envelope, size))
    for index, start in enumerate(range(0, len(data), size)):
        block = data[start : start + size]
        nonce = secrets.token_bytes(NONCE_BYTES)
        out += nonce + aes.encrypt(nonce, block, _chunk_aad(aad, index))
    return bytes(out)


def open_bytes_v2(dek: bytes, blob: bytes, *, aad: str) -> bytes:
    """Kleine Envelope-Dateien entschlüsseln."""
    if not is_sealed_v2_bytes(blob):
        raise CryptoError("Daten sind nicht im Envelope-Format (v2).")
    end = blob.find(b"\n", len(MAGIC_V2))
    if end == -1:
        raise CryptoError("Verschlüsselte Datei hat keinen gültigen Header.")
    try:
        header = json.loads(blob[len(MAGIC_V2) : end].decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise CryptoError("Header der verschlüsselten Datei ist beschädigt.") from exc
    if not isinstance(header, dict) or header.get("kind") != "file":
        raise CryptoError("Unbekanntes Dateiformat (Header passt nicht).")
    size = int(header.get("chunk") or DEFAULT_CHUNK)
    aes = AESGCM(dek)
    out = bytearray()
    offset = end + 1
    index = 0
    while offset < len(blob):
        nonce = blob[offset : offset + NONCE_BYTES]
        offset += NONCE_BYTES
        chunk_end = offset + size + TAG_BYTES
        sealed = blob[offset:chunk_end]
        offset = chunk_end
        try:
            out += aes.decrypt(nonce, sealed, _chunk_aad(aad, index))
        except Exception as exc:  # noqa: BLE001
            raise CryptoError(
                "Datei konnte nicht entschlüsselt werden (falscher Schlüssel "
                "oder manipuliert)."
            ) from exc
        index += 1
    return bytes(out)


def is_sealed_v2_bytes(data: bytes) -> bool:
    return bytes(data[: len(MAGIC_V2)]) == MAGIC_V2


def is_sealed_v2(path: Path | str) -> bool:
    try:
        with open(path, "rb") as stream:
            return stream.read(len(MAGIC_V2)) == MAGIC_V2
    except OSError:
        return False


__all__ = [
    "DEFAULT_CHUNK",
    "MAGIC",
    "MAGIC_V2",
    "copy_with_header",
    "header_v2",
    "is_sealed_bytes",
    "is_sealed_file",
    "is_sealed_v2",
    "is_sealed_v2_bytes",
    "open_bytes",
    "open_bytes_v2",
    "open_file",
    "open_stream",
    "read_header",
    "seal_bytes",
    "seal_bytes_v2",
    "seal_file",
    "seal_stream",
]

