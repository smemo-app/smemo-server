"""Lädt die lokalen Sprecher-Modelle für sherpa-onnx herunter (kein Gated-Repo).

Die Namen der Release-Assets werden über die GitHub-API **aufgelöst** (keine
hartcodierten Dateinamen) – das Skript bleibt stabil, wenn Dateien umbenannt werden.

Ergebnis-Layout (passend zu ``SMEMO_DIARIZATION_MODEL_DIR``)::

    models/sherpa/
        segmentation/model.onnx    # pyannote-Segmentierung
        embedding/model.onnx       # Sprecher-Embedding (3D-Speaker / ERes2Net)

Aufruf:
    python -m app.tools.fetch_models [--dir /models/sherpa] [--force]
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.error
import urllib.request
from pathlib import Path

API = "https://api.github.com/repos/k2-fsa/sherpa-onnx/releases/tags/{tag}"
DIARIZATION_ENV = "SMEMO_DIARIZATION_MODEL_DIR"


def default_dir() -> str:
    """Zielordner aus der Umgebung (Container) oder lokaler Projektpfad."""
    configured = (os.environ.get(DIARIZATION_ENV) or "").strip()
    return configured or "models/sherpa"


def _ensure_directory(path: Path, *, label: str) -> bool:
    """Zielordner anlegen; bei read-only/fehlenden Rechten klare Meldung."""
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        print(
            f"FEHLER: {label} '{path}' ist nicht beschreibbar: {exc}",
            file=sys.stderr,
        )
        print(
            "  Im Container muss das Ziel in einem beschreibbaren Volume liegen, "
            f"z. B. --dir /models/sherpa (Umgebungsvariable {DIARIZATION_ENV}).",
            file=sys.stderr,
        )
        return False
    return True

TARGETS = [
    {
        "tag": "speaker-segmentation-models",
        "pattern": r"pyannote-segmentation-3-0.*\.tar\.bz2$",
        "kind": "archive",
        "subdir": "segmentation",
        "label": "pyannote-Segmentierung",
    },
    {
        "tag": "speaker-recongition-models",
        "pattern": r"(3dspeaker|eres2net).*\.onnx$",
        "kind": "onnx",
        "subdir": "embedding",
        "label": "Sprecher-Embedding",
    },
]


def _api_assets(tag: str) -> list[dict]:
    request = urllib.request.Request(
        API.format(tag=tag),
        headers={"Accept": "application/vnd.github+json", "User-Agent": "smemo-fetch-models"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310 - feste URL
        payload = json.load(response)
    return list(payload.get("assets") or [])


def _pick_asset(assets: list[dict], pattern: str) -> dict | None:
    regex = re.compile(pattern, re.IGNORECASE)
    candidates = [asset for asset in assets if regex.search(str(asset.get("name", "")))]
    if not candidates:
        return None
    return sorted(candidates, key=lambda asset: int(asset.get("size") or 0))[0]


def _download(url: str, destination: Path) -> None:
    request = urllib.request.Request(url, headers={"User-Agent": "smemo-fetch-models"})
    with urllib.request.urlopen(request, timeout=120) as response:  # noqa: S310 - feste URL
        total = int(response.headers.get("Content-Length") or 0)
        downloaded = 0
        with destination.open("wb") as handle:
            while True:
                block = response.read(1 << 20)
                if not block:
                    break
                handle.write(block)
                downloaded += len(block)
                if total:
                    percent = downloaded * 100 // total
                    print(f"\r  {destination.name}: {percent:3d}%", end="", flush=True)
        print()


def _extract_onnx(archive: Path, target_dir: Path) -> Path:
    with tarfile.open(archive, "r:bz2") as tar:
        member = next(
            (item for item in tar.getmembers() if item.name.endswith(".onnx") and item.isfile()),
            None,
        )
        if member is None:
            raise RuntimeError(f"Kein ONNX-Modell in {archive.name} gefunden.")
        target_dir.mkdir(parents=True, exist_ok=True)
        destination = target_dir / "model.onnx"
        source = tar.extractfile(member)
        if source is None:
            raise RuntimeError(f"Eintrag {member.name} konnte nicht gelesen werden.")
        with tempfile.NamedTemporaryFile(delete=False, dir=target_dir) as handle:
            shutil.copyfileobj(source, handle)
            temporary = Path(handle.name)
        temporary.replace(destination)
    return destination


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smemo: Sprecher-Modelle herunterladen")
    parser.add_argument(
        "--dir",
        default=default_dir(),
        help=f"Zielordner (Default: {DIARIZATION_ENV} oder models/sherpa)",
    )
    parser.add_argument("--force", action="store_true", help="Vorhandene Modelle überschreiben")
    args = parser.parse_args(argv)

    base = Path(args.dir)
    if not _ensure_directory(base, label="Zielordner"):
        return 1
    failed = False
    for target in TARGETS:
        subdir = base / str(target["subdir"])
        existing = sorted(subdir.glob("*.onnx")) if subdir.is_dir() else []
        if existing and not args.force:
            print(f"[skip] {target['label']}: {existing[0]} existiert bereits")
            continue
        print(f"[load] {target['label']} ({target['tag']})")
        try:
            assets = _api_assets(str(target["tag"]))
        except urllib.error.URLError as exc:
            print(f"  FEHLER: GitHub-API nicht erreichbar: {exc}", file=sys.stderr)
            failed = True
            continue
        asset = _pick_asset(assets, str(target["pattern"]))
        if asset is None:
            names = ", ".join(str(item.get("name")) for item in assets)
            print(f"  FEHLER: kein Asset passend zu /{target['pattern']}/", file=sys.stderr)
            print(f"  Verfügbar: {names}", file=sys.stderr)
            failed = True
            continue
        url = str(asset.get("browser_download_url"))
        print(f"  {asset.get('name')} ({int(asset.get('size') or 0) // 1024} kB)")
        with tempfile.TemporaryDirectory() as tmp:
            download = Path(tmp) / str(asset.get("name"))
            try:
                _download(url, download)
                subdir.mkdir(parents=True, exist_ok=True)
                if target["kind"] == "archive":
                    destination = _extract_onnx(download, subdir)
                else:
                    destination = subdir / str(asset.get("name"))
                    shutil.copyfile(download, destination)
            except urllib.error.URLError as exc:
                print(f"  FEHLER: Download fehlgeschlagen: {exc}", file=sys.stderr)
                failed = True
                continue
            except (RuntimeError, tarfile.TarError, OSError) as exc:
                print(
                    f"  FEHLER: Schreiben/Entpacken in '{subdir}' fehlgeschlagen: {exc}",
                    file=sys.stderr,
                )
                print(
                    "  Im Container muss das Ziel in einem beschreibbaren Volume "
                    "liegen (z. B. --dir /models/sherpa).",
                    file=sys.stderr,
                )
                failed = True
                continue
        print(f"  -> {destination}")

    if failed:
        print("\nMindestens ein Modell konnte nicht geladen werden.", file=sys.stderr)
        return 1
    print("\nFertig. SMEMO_DIARIZATION_MODEL_DIR zeigt auf:", base.resolve())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
