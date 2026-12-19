"""Gemeinsames Schema der Setup-Wege (GUI-Assistent, CLI, Headless)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher.config import read_env  # noqa: E402
from launcher.database import (  # noqa: E402
    DatabaseSettings,
    env_values as database_env_values,
)
from launcher.env_schema import (  # noqa: E402
    ENV_KEYS,
    keys_by_group,
    missing_in_example,
    secret_keys,
    unknown_keys,
)
from launcher.wizard import (  # noqa: E402
    AccessSettings,
    LanSettings,
    apply_access_settings,
    build_env_values,
)


def test_schema_has_unique_keys_and_expected_groups() -> None:
    names = [key.name for key in ENV_KEYS]
    assert len(names) == len(set(names))
    assert set(keys_by_group()) == {
        "Betrieb",
        "Container",
        "Datenbank",
        "Modelle",
        "Netzwerk",
        "Sicherheit",
        "Sprecher",
        "Zugang",
    }


def test_network_keys_are_known() -> None:
    lan = LanSettings(enabled=True, hostname="smemo.lan", ip_addresses=("10.0.0.5",))
    assert unknown_keys(build_env_values(lan)) == []
    assert unknown_keys(build_env_values(LanSettings(enabled=False))) == []


def test_database_keys_are_known() -> None:
    values = database_env_values(
        DatabaseSettings(
            engine="mariadb",
            host="db",
            port=3307,
            name="smemo",
            user="smemo",
            password="geheim",
        )
    )
    assert unknown_keys(values) == []
    assert "SMEMO_DB_PASSWORD" in secret_keys()


def test_access_keys_are_known(tmp_path: Path) -> None:
    apply_access_settings(
        AccessSettings(admin_password="geheim123"), root=tmp_path
    )
    values = read_env(tmp_path / ".env")
    assert unknown_keys(values) == []
    assert "SMEMO_ADMIN_INITIAL_PASSWORD" in secret_keys()


def test_env_example_documents_every_key() -> None:
    assert missing_in_example(ROOT) == []


def test_setup_py_uses_shared_wizard_logic() -> None:
    script = (ROOT / "setup.py").read_text(encoding="utf-8")
    assert "from launcher.wizard import" in script
    assert "build_env_values(" in script
