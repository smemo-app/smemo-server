"""Download Whisper once; the installed backend uses it without network access."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import urllib.request
from pathlib import Path

REPOSITORY = "Systran/faster-whisper-small"
REVISION = "536b0662742c02347bc0e980a01041f333bce120"
FILES = ("config.json", "tokenizer.json", "vocabulary.txt", "model.bin")
WHISPER_ENV = "SMEMO_WHISPER_MODEL"


def default_dir() -> str:
    """Zielordner aus der Umgebung (Container) oder lokaler Projektpfad."""
    configured = (os.environ.get(WHISPER_ENV) or "").strip()
    if configured:
        return configured
    root = (os.environ.get("SMEMO_WHISPER_DOWNLOAD_ROOT") or "").strip()
    if root:
        return str(Path(root) / "small")
    return "models/whisper/small"


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Smemo: verifiziertes Whisper-small-Modell laden")
    parser.add_argument(
        "--dir",
        default=default_dir(),
        help=f"Zielordner (Default: {WHISPER_ENV} oder models/whisper/small)",
    )
    args = parser.parse_args(argv)
    destination = Path(args.dir)
    try:
        destination.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(
            f"FEHLER: Zielordner '{destination}' ist nicht beschreibbar: {exc}",
            file=sys.stderr,
        )
        print(
            "  Im Container muss das Ziel in einem beschreibbaren Volume liegen, "
            "z. B. --dir /models/whisper/small.",
            file=sys.stderr,
        )
        raise SystemExit(1) from exc
    metadata_url = f"https://huggingface.co/api/models/{REPOSITORY}/revision/{REVISION}?blobs=true"
    with urllib.request.urlopen(metadata_url, timeout=30) as response:
        metadata = json.load(response)
    expected = {item["rfilename"]: item for item in metadata["siblings"]}
    for name in FILES:
        target = destination / name
        info = expected[name]
        digest = info.get("lfs", {}).get("sha256")
        size = info.get("size")

        def valid(path: Path) -> bool:
            if not path.is_file() or (size and path.stat().st_size != size):
                return False
            if digest:
                with path.open("rb") as handle:
                    return hashlib.file_digest(handle, "sha256").hexdigest() == digest
            return path.stat().st_size > 0

        if valid(target):
            print(f"[skip] {name}: vorhanden und geprüft")
            continue
        url = f"https://huggingface.co/{REPOSITORY}/resolve/{REVISION}/{name}?download=true"
        partial = target.with_suffix(target.suffix + ".part")
        print(f"[load] {name}", flush=True)
        with urllib.request.urlopen(url, timeout=180) as response, partial.open("wb") as handle:
            while chunk := response.read(1 << 20):
                handle.write(chunk)
        if not valid(partial):
            partial.unlink(missing_ok=True)
            raise RuntimeError(f"Integritätsprüfung fehlgeschlagen: {name}")
        partial.replace(target)
    print(f"Whisper small bereit: {destination}")


if __name__ == "__main__":
    main()
