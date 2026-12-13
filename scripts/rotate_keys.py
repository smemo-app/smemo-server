"""Schlüsselwartung: Master/User-KEK rotieren, DEKs umverpacken, Audit prüfen.

Beispiele::

    python scripts/rotate_keys.py --status
    python scripts/rotate_keys.py --rotate-master
    python scripts/rotate_keys.py --rewrap-objects
    python scripts/rotate_keys.py --rotate-owner <user_id>     # inkl. DEK-Rewrap
    python scripts/rotate_keys.py --upgrade-legacy             # v1 -> v2 (einmalig)
    python scripts/rotate_keys.py --retire-owner <user_id>     # Vorsicht!

Rotation ohne Nutzdaten-Neuverschlüsselung: Beim Master-Wechsel werden nur die
KEK-Verpackungen erneuert; beim User-KEK-Wechsel nur die DEKs (Header/Feld-
Envelope). ``--upgrade-legacy`` verschlüsselt alte v1-Daten einmalig inhaltlich
neu. Der Dienst sollte bei schreibenden Aktionen gestoppt sein.
"""

from __future__ import annotations

import argparse
import json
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Smemo-Schlüssel rotieren/prüfen.")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--json", action="store_true", help="Ergebnis als JSON")
    parser.add_argument("--status", action="store_true", help="Versionen/Owner/Audit anzeigen")
    parser.add_argument("--rotate-master", action="store_true", help="neue Master-Version")
    parser.add_argument(
        "--rotate-admin", action="store_true", help="neue Admin-KEK-Version"
    )
    parser.add_argument(
        "--rotate-owner",
        action="append",
        default=[],
        metavar="OWNER",
        help="neuen User-KEK für Owner anlegen (inkl. DEK-Rewrap)",
    )
    parser.add_argument(
        "--rewrap-objects",
        action="store_true",
        help="DEKs von Feldern/Dateien auf die aktive KEK-Version umverpacken",
    )
    parser.add_argument(
        "--owner", default="", help="optional: Rewrap/Rotation auf diesen Owner begrenzen"
    )
    parser.add_argument(
        "--upgrade-legacy",
        action="store_true",
        help="alte v1-Werte/Dateien einmalig auf Envelope (v2) umstellen",
    )
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument(
        "--retire-owner",
        action="append",
        default=[],
        metavar="OWNER",
        help="alte KEK-Versionen löschen (nur nach vollständigem Rewrap!)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    data_dir = (args.data_dir or default_data_dir()).resolve()
    maintenance = KeyMaintenance.build(data_dir)
    result: dict[str, object] = {}
    try:
        result["start"] = maintenance.status()
        owner = (args.owner or "").strip() or None
        if args.rotate_master:
            result["master_version"] = maintenance.rotate_master()
        if args.rotate_admin:
            result["admin_kek_version"] = maintenance.rotate_admin()
        if args.rewrap_objects or args.upgrade_legacy:
            result["fields"] = maintenance.rewrap_fields(
                owner_id=owner,
                upgrade_legacy=args.upgrade_legacy,
                dry_run=args.dry_run,
            )
            result["files"] = maintenance.rewrap_files(
                owner_id=owner,
                upgrade_legacy=args.upgrade_legacy,
                dry_run=args.dry_run,
            )
        for target in args.rotate_owner:
            result.setdefault("rotated", []).append(
                maintenance.rotate_owner(target, rewrap=not args.dry_run)
            )
        for target in args.retire_owner:
            result.setdefault("retired", []).append(
                {"owner": target, "versions": maintenance.retire_owner(target)}
            )
        result["end"] = maintenance.status()
    finally:
        maintenance.close()
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    end = result.get("end") or {}
    print(
        f"Master: {end.get('master_version')} "
        f"({', '.join(end.get('master_versions') or [])}), "
        f"Admin-KEK: {end.get('admin_version')}, Owner: {end.get('owners')}"
    )
    audit = end.get("audit") or {}
    print(f"Audit: ok={audit.get('ok')} geprüft={audit.get('checked')} {audit.get('error') or ''}")
    for key in ("fields", "files"):
        if key in result:
            print(f"{key}: {result[key]}")
    if "master_version" in result:
        print(f"Neue Master-Version: {result['master_version']}")
    if "admin_kek_version" in result:
        print(f"Neue Admin-KEK-Version: {result['admin_kek_version']}")
    if "rotated" in result:
        for item in result["rotated"]:
            print(f"User-KEK rotiert: {item}")
    if "retired" in result:
        for item in result["retired"]:
            print(f"Alte KEK-Versionen gelöscht: {item}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
