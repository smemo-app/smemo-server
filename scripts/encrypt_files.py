"""Bestehende Audio-/Embedding-Dateien versiegeln bzw. auf Envelope (v2) umstellen.

Idempotent; der Dienst sollte dabei **gestoppt** sein::

    docker compose stop api
    python scripts/encrypt_files.py                 # Klartext -> v2
    python scripts/encrypt_files.py --upgrade-legacy # zusätzlich v1 -> v2
    docker compose start api

``--upgrade-legacy`` entschlüsselt alte Dateien (globaler Schlüssel, v1)
einmalig und schreibt sie mit einem objekteigenen DEK neu; die Chunks selbst
bleiben bei späteren Rotationen unangetastet.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
if str(BACKEND) not in sys.path:
    sys.path.insert(0, str(BACKEND))

from app.key_maintenance import KeyMaintenance  # noqa: E402


def default_data_dir() -> Path:
    env = (os.environ.get("SMEMO_DATA_DIR") or "").strip()
    return Path(env).expanduser() if env else ROOT / "data"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smemo-Dateien versiegeln (Envelope v2).")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true", help="nur anzeigen")
    parser.add_argument(
        "--upgrade-legacy",
        action="store_true",
        help="bestehende v1-Dateien einmalig auf Envelope (v2) umstellen",
    )
    args = parser.parse_args(argv)

    data_dir = (args.data_dir or default_data_dir()).resolve()
    if not data_dir.is_dir():
        raise SystemExit(f"Datenordner nicht gefunden: {data_dir}")
    maintenance = KeyMaintenance.build(data_dir)
    try:
        print(
            f"Master {maintenance.keyring.active_version} "
            f"({', '.join(maintenance.keyring.versions)}), "
            f"Admin-KEK {maintenance.admin_keyring.active_version}"
        )
        result = maintenance.rewrap_files(
            upgrade_legacy=args.upgrade_legacy, dry_run=args.dry_run
        )
    finally:
        maintenance.close()
    prefix = "[dry-run] " if args.dry_run else ""
    print(
        f"{prefix}{result['rewrapped']} Datei(en) umverpackt, "
        f"{result['upgraded']} neu versiegelt/umgestellt, "
        f"{result['skipped']} unverändert."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
