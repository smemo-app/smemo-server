"""Setup-Assistent: Einstellungen, Hostnamen und Zertifikats-Kommando."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from launcher.config import read_env
from launcher.database import DatabaseSettings
from launcher.wizard import (
    DEFAULT_PFX_PASSWORD,
    DEFAULT_TLS_PORT,
    AccessSettings,
    LanSettings,
    apply_access_settings,
    apply_database_settings,
    apply_lan_settings,
    apply_model_values,
    build_env_values,
    certificate_arguments,
    normalize_hostname,
    parse_ip_list,
    validate_admin_password,
    validate_hostname,
    validate_ip_list,
    validate_pfx_password,
    validate_port,
)


def test_normalize_and_validate_hostname() -> None:
    assert normalize_hostname("https://Smemo.LAN:8443/") == "smemo.lan"
    assert normalize_hostname("  smemo.lan.  ") == "smemo.lan"
    assert validate_hostname("smemo.lan") == "smemo.lan"
    with pytest.raises(ValueError):
        validate_hostname("")
    with pytest.raises(ValueError):
        validate_hostname("smemo lan")


def test_parse_ip_list() -> None:
    assert parse_ip_list("192.168.1.20, 10.0.0.5;") == ("192.168.1.20", "10.0.0.5")
    assert parse_ip_list("") == ()


def test_validate_port_accepts_default_and_rejects_invalid() -> None:
    assert validate_port("") == DEFAULT_TLS_PORT
    assert validate_port("  8444 ") == 8444
    assert validate_port(9443) == 9443
    for value in ("abc", "0", "65536", "-1", "8 43"):
        with pytest.raises(ValueError):
            validate_port(value)


def test_validate_ip_list_normalizes_and_rejects_invalid() -> None:
    assert validate_ip_list("192.168.1.20, 192.168.1.20; 10.0.0.5") == (
        "192.168.1.20",
        "10.0.0.5",
    )
    assert validate_ip_list("") == ()
    assert validate_ip_list("2001:db8::1") == ("2001:db8::1",)
    for value in ("999.1.1.1", "smemo.lan", "192.168.1", "1.2.3.4/24"):
        with pytest.raises(ValueError):
            validate_ip_list(value)


def test_validate_pfx_password_requires_minimum_length() -> None:
    assert validate_pfx_password("") == DEFAULT_PFX_PASSWORD
    assert validate_pfx_password("  ") == DEFAULT_PFX_PASSWORD
    assert validate_pfx_password("geheim123") == "geheim123"
    for value in ("kurz", "smemo", "ge heim123", 'ge"heim123', "ge'heim123"):
        with pytest.raises(ValueError):
            validate_pfx_password(value)


def test_validate_admin_password_rules() -> None:
    assert validate_admin_password("") == ""
    assert validate_admin_password("  ") == ""
    assert validate_admin_password("geheim123") == "geheim123"
    for value in ("kurz", "admin", "ADMIN", "ge heim1", 'ge"heim1'):
        with pytest.raises(ValueError):
            validate_admin_password(value)


def test_apply_access_settings_writes_env_and_keeps_comments(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    env_path = root / ".env"
    env_path.write_text(
        "# Kopf\nSMEMO_ADMIN_INITIAL_PASSWORD=alt\nSMEMO_PORT=8080\n", encoding="utf-8"
    )
    apply_access_settings(AccessSettings(admin_password="geheim123"), root=root)
    text = env_path.read_text(encoding="utf-8")
    values = read_env(env_path)
    assert "# Kopf" in text
    assert values["SMEMO_ADMIN_INITIAL_PASSWORD"] == "geheim123"
    assert values["SMEMO_PORT"] == "8080"
    assert (root / ".env.bak").is_file()


def test_apply_access_settings_keeps_env_when_empty(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / ".env").write_text("SMEMO_PORT=8080\n", encoding="utf-8")
    apply_access_settings(AccessSettings(), root=root)
    values = read_env(root / ".env")
    assert values["SMEMO_PORT"] == "8080"
    assert "SMEMO_ADMIN_INITIAL_PASSWORD" not in values


def test_apply_lan_settings_keeps_comments_and_writes_backup(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    env_path = root / ".env"
    env_path.write_text(
        "# Kopfkommentar\nSMEMO_LOG_LEVEL=INFO\n\n# Port der Oberfläche\nSMEMO_PORT=8080\n",
        encoding="utf-8",
    )
    apply_lan_settings(LanSettings(enabled=False), root=root, create_certs=False)
    text = env_path.read_text(encoding="utf-8")
    assert "# Kopfkommentar" in text
    assert "# Port der Oberfläche" in text
    assert "SMEMO_LOG_LEVEL=INFO" in text
    assert "SMEMO_PUBLIC_HOST=\n" in text
    assert (root / ".env.bak").is_file()


def test_env_values_local_mode() -> None:
    values = build_env_values(LanSettings(enabled=False))
    assert values["SMEMO_LAN_BIND"] == "127.0.0.1"
    assert values["SMEMO_PUBLIC_HOST"] == ""
    assert values["SMEMO_PUBLIC_ORIGIN"] == ""
    assert values["SMEMO_COOKIE_SECURE"] == "auto"
    assert values["SMEMO_HSTS_SECONDS"] == "0"


def test_env_values_lan_mode_enforces_tls() -> None:
    lan = LanSettings(
        enabled=True,
        hostname="smemo.lan",
        ip_addresses=("192.168.1.20",),
        tls_port=8443,
    )
    values = build_env_values(lan)
    assert values["SMEMO_LAN_BIND"] == "0.0.0.0"
    assert values["SMEMO_PUBLIC_ORIGIN"] == "https://smemo.lan:8443"
    assert values["SMEMO_ALLOWED_HOSTS"] == "smemo.lan,192.168.1.20"
    assert values["SMEMO_COOKIE_SECURE"] == "always"
    assert values["SMEMO_HSTS_SECONDS"] == "31536000"


def test_certificate_arguments_include_host_and_ips(tmp_path: Path) -> None:
    lan = LanSettings(enabled=True, hostname="smemo.lan", ip_addresses=("192.168.1.20",))
    args = certificate_arguments(lan, tmp_path / "certs")
    assert args[:3] == ["-m", "app.certificates", "--host"]
    assert "smemo.lan" in args
    assert "--ip" in args and "192.168.1.20" in args
    assert "--print-install-help" in args


def test_apply_lan_settings_writes_env(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / ".env").write_text(
        "SMEMO_LOG_LEVEL=INFO\nSMEMO_PORT=8080\n", encoding="utf-8"
    )
    result = apply_lan_settings(
        LanSettings(enabled=True, hostname="smemo.lan", ip_addresses=("192.168.1.20",)),
        root=root,
        create_certs=False,
    )
    assert result.ok
    values = read_env(root / ".env")
    assert values["SMEMO_LOG_LEVEL"] == "INFO"
    assert values["SMEMO_PUBLIC_ORIGIN"] == "https://smemo.lan:8443"
    assert values["SMEMO_LAN_BIND"] == "0.0.0.0"
    assert values["SMEMO_PORT"] == "8080"


def test_apply_model_values_writes_config_json(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    path = apply_model_values(
        {
            "whisper_model": "small",
            "ollama_model": "llama3.2:3b",
            "unbekannt": "ignoriert",
        },
        root=root,
    )
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["whisper_model"] == "small"
    assert data["ollama_model"] == "llama3.2:3b"
    # Unbekannte Schlüssel werden nicht übernommen …
    assert "unbekannt" not in data
    # … bekannte Felder (Defaults) bleiben vollständig vorhanden.
    assert "speaker_match_threshold" in data
    assert "whisper_device" in data


def test_apply_database_settings_writes_env(tmp_path: Path) -> None:
    root = tmp_path / "project"
    root.mkdir()
    (root / ".env").write_text("SMEMO_LOG_LEVEL=INFO\n", encoding="utf-8")
    path = apply_database_settings(
        DatabaseSettings(
            engine="mariadb",
            host="db.local",
            port=3307,
            name="smemo",
            user="smemo",
            password="geheim",
        ),
        root=root,
    )
    values = read_env(path)
    assert values["SMEMO_DB_ENGINE"] == "mariadb"
    assert values["SMEMO_DB_HOST"] == "db.local"
    assert values["SMEMO_DB_PORT"] == "3307"
    assert values["SMEMO_DB_PASSWORD"] == "geheim"
    # Bestehende Werte bleiben erhalten.
    assert values["SMEMO_LOG_LEVEL"] == "INFO"
