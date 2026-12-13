"""Schlüssel prüfen und fehlende KEKs nachziehen.

Neue Struktur: Jeder Owner (Benutzer, Session-/Profil-Besitzer, ``system``) hat
einen zufälligen **User-KEK**, der mit dem Master-Key **und** dem separaten
Admin-KEK verpackt in ``keyring_versions`` liegt. Geht der Master-Key verloren,
sind die damit verpackten KEKs nicht mehr lesbar – die betroffenen Daten sind
dann verloren (bewusste Grenze der Envelope-Verschlüsselung).

    docker compose stop api
    python scripts/repair_keys.py                 # prüfen, fehlende KEKs anlegen
    python scripts/repair_keys.py --force-renew-keks
    docker compose start api

``--force-renew-keks`` stellt für kaputte Owner einen **neuen** User-KEK aus.
Achtung: Alte, mit dem verlorenen KEK verschlüsselte Daten bleiben dann
unlesbar – nur für Neuaufbau/Testdaten sinnvoll.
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
    parser = argparse.ArgumentParser(description="Smemo-Schlüssel prüfen/reparieren.")
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument(
        "--force-renew-keks",
        action="store_true",
        help="für kaputte Owner einen neuen User-KEK ausstellen (Datenverlust!)",
    )
    args = parser.parse_args(argv)

    data_dir = (args.data_dir or default_data_dir()).resolve()
    maintenance = KeyMaintenance.build(data_dir)
    try:
        created = maintenance.keys.ensure_all()
        print(
            f"Master {maintenance.keyring.active_version} "
            f"({', '.join(maintenance.keyring.versions)}), "
            f"Admin-KEK {maintenance.admin_keyring.active_version}"
        )
        print(f"Fehlende KEKs angelegt: {created}")
        broken_owners = 0
        for owner in maintenance.owners():
            report = maintenance.keys.verify_owner(owner)
            if report["broken"] or report["readable"] != report["versions"]:
                broken_owners += 1
                print(
                    f"[!!] {owner}: {len(report['broken'])} kaputte KEK-Version(en) "
                    f"{report['broken']}, Admin-Verpackung lesbar: "
                    f"{report['admin_readable']}/{report['versions']}"
                )
                if args.force_renew_keks:
                    version = maintenance.keys.rotate_owner_kek(owner)
                    print(f"     neuer User-KEK {version} ausgestellt (alte Daten unlesbar).")
        if not broken_owners:
            print("Alle User-KEKs lesbar (Master- und Admin-Verpackung).")
        audit = maintenance.status()["audit"]
        print(
            f"Audit: ok={audit['ok']} geprüft={audit['checked']} "
            f"{audit['error'] or ''}"
        )
    finally:
        maintenance.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
