"""Setup-Assistent: Voraussetzungen, LAN/TLS und Zertifikate.

Der Assistent bündelt, was für eine lauffähige Installation nötig ist:

1. **Voraussetzungen** prüfen/installieren (Docker, Client-Umgebung, Modelle) –
   dafür ist ``LauncherActions`` zuständig (``requirements``/``install``).
2. **Netzwerk**: nur lokal (Loopback) oder **LAN mit TLS** (Caddy). Im LAN werden
   Hostname, optionale IP-Adressen, TLS-Port und HSTS in die ``.env`` geschrieben.
3. **Zertifikate**: lokale CA + Server-Zertifikat + PFX-Export, inklusive
   Installationsanleitung für Windows, Linux, macOS, Android und iOS
   (``certs/INSTALL.txt``).

Die Zertifikatserzeugung läuft bewusst im **Backend-Environment** (``.venv``),
weil dort ``cryptography`` installiert ist (``python -m app.certificates``).
"""

from __future__ import annotations

import ipaddress
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

from .commands import CommandResult, run_capture
from .config import ensure_env, update_env
from .database import DatabaseSettings, env_values as database_env_values
from .paths import project_root
from .settings import DEFAULTS, load_config, save_config

HOST_RE = re.compile(r"^(?!-)[a-zA-Z0-9.-]{1,253}(?<!-)$")
DEFAULT_LAN_HOST = "smemo.lan"
DEFAULT_TLS_PORT = 8443
DEFAULT_PFX_PASSWORD = "smemo"
# Mindestlänge eines eigenen PFX-Passworts (der Standard gilt nur für Tests)
MIN_PFX_PASSWORD_LENGTH = 8
# Mindestlänge für ein eigenes Admin-Startpasswort (leer = Standard admin/admin)
MIN_ADMIN_PASSWORD_LENGTH = 8
HSTS_ONE_YEAR = 31_536_000


@dataclass(frozen=True, slots=True)
class AccessSettings:
    """Startpasswort des Kontos ``admin``.

    Leere Werte bedeuten „Standard“ (``admin``/``admin``) – der Assistent
    überschreibt damit nichts, was nicht angegeben wurde.
    """

    admin_password: str = ""


@dataclass(frozen=True, slots=True)
class LanSettings:
    """Netzwerk-Auswahl des Assistenten."""

    enabled: bool = False
    hostname: str = DEFAULT_LAN_HOST
    ip_addresses: tuple[str, ...] = ()
    tls_port: int = DEFAULT_TLS_PORT
    pfx_password: str = DEFAULT_PFX_PASSWORD

    @property
    def bind_address(self) -> str:
        return "0.0.0.0" if self.enabled else "127.0.0.1"

    @property
    def public_origin(self) -> str:
        if not self.enabled:
            return ""
        return f"https://{self.hostname}:{self.tls_port}"

    def allowed_hosts(self) -> str:
        hosts = [self.hostname, *[item for item in self.ip_addresses if item]]
        return ",".join(dict.fromkeys(hosts))


@dataclass(slots=True)
class WizardResult:
    env_path: Path
    certificate_error: str = ""
    certificate_command: tuple[str, ...] = ()
    instructions_path: Path | None = None
    messages: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.certificate_error


def normalize_hostname(value: str) -> str:
    """Akzeptiert ``smemo.lan``, ``https://smemo.lan:8443`` oder Leerzeichen."""
    text = (value or "").strip().lower()
    if "://" in text:
        text = text.split("://", 1)[1]
    text = text.split("/", 1)[0]
    text = text.split(":", 1)[0]
    return text.strip(".")


def validate_hostname(value: str) -> str:
    host = normalize_hostname(value)
    if not host:
        raise ValueError("Bitte einen Hostnamen angeben, z. B. smemo.lan")
    if not HOST_RE.match(host):
        raise ValueError("Ungültiger Hostname (nur Buchstaben, Ziffern, '.' und '-').")
    return host


def parse_ip_list(value: str) -> tuple[str, ...]:
    """Kommagetrennte IP-Adressen (leere Einträge werden verworfen)."""
    items = [item.strip() for item in (value or "").replace(";", ",").split(",")]
    return tuple(item for item in items if item)


def validate_port(
    value: str | int, *, default: int = DEFAULT_TLS_PORT, label: str = "Der TLS-Port"
) -> int:
    """Port prüfen: leer = Standard, sonst eine Zahl von 1 bis 65535."""
    text = str(value if value is not None else "").strip()
    if not text:
        return default
    try:
        port = int(text)
    except ValueError:
        raise ValueError(
            f"{label} muss eine Zahl zwischen 1 und 65535 sein."
        ) from None
    if not 1 <= port <= 65535:
        raise ValueError(f"{label} muss zwischen 1 und 65535 liegen.")
    return port


def validate_ip_list(value: str) -> tuple[str, ...]:
    """IP-Adressen prüfen (IPv4/IPv6), normalisieren und Duplikate entfernen."""
    addresses: list[str] = []
    for item in parse_ip_list(value):
        try:
            address = ipaddress.ip_address(item)
        except ValueError:
            raise ValueError(
                f"„{item}“ ist keine gültige IP-Adresse (z. B. 192.168.1.20)."
            ) from None
        text = str(address)
        if text not in addresses:
            addresses.append(text)
    return tuple(addresses)


def validate_pfx_password(value: str) -> str:
    """Passwort für den PFX-Export prüfen (leer = Standard, sonst ≥ 8 Zeichen)."""
    text = (value or "").strip()
    if not text:
        return DEFAULT_PFX_PASSWORD
    if len(text) < MIN_PFX_PASSWORD_LENGTH:
        raise ValueError(
            "Das Passwort für den PFX-Export braucht mindestens "
            f"{MIN_PFX_PASSWORD_LENGTH} Zeichen."
        )
    if re.search(r"[\s\"']", text):
        raise ValueError(
            "Das PFX-Passwort darf keine Leerzeichen oder Anführungszeichen enthalten."
        )
    return text


def validate_admin_password(value: str) -> str:
    """Startpasswort des Admin-Kontos prüfen (leer = Standard, sonst ≥ 8 Zeichen)."""
    text = (value or "").strip()
    if not text:
        return ""
    if len(text) < MIN_ADMIN_PASSWORD_LENGTH:
        raise ValueError(
            "Das Admin-Passwort braucht mindestens "
            f"{MIN_ADMIN_PASSWORD_LENGTH} Zeichen."
        )
    if text.lower() == "admin":
        raise ValueError("„admin“ ist der Standard – bitte ein anderes Passwort wählen.")
    if re.search(r"[\s\"']", text):
        raise ValueError(
            "Das Admin-Passwort darf keine Leerzeichen oder Anführungszeichen enthalten."
        )
    return text


def apply_access_settings(
    access: AccessSettings, *, root: Path | None = None
) -> Path:
    """Zugangs-Werte in die ``.env`` schreiben (nur gesetzte Werte, Backup an)."""
    base = Path(root) if root is not None else project_root()
    env_path = base / ".env"
    ensure_env(env_path)
    values: dict[str, str] = {}
    password = (access.admin_password or "").strip()
    if password:
        values["SMEMO_ADMIN_INITIAL_PASSWORD"] = password
    if values:
        # Nur diese Schlüssel ersetzen – Kommentare in der .env bleiben erhalten.
        update_env(values, env_path)
    return env_path


def build_env_values(lan: LanSettings) -> dict[str, str]:
    """Die ``.env``-Werte, die der Assistent setzt (keine Geheimnisse)."""
    return {
        "SMEMO_LAN_BIND": lan.bind_address,
        "SMEMO_TLS_PORT": str(lan.tls_port),
        "SMEMO_PUBLIC_HOST": lan.hostname if lan.enabled else "",
        "SMEMO_PUBLIC_ORIGIN": lan.public_origin,
        "SMEMO_ALLOWED_HOSTS": lan.allowed_hosts() if lan.enabled else "",
        "SMEMO_COOKIE_SECURE": "always" if lan.enabled else "auto",
        "SMEMO_HSTS_SECONDS": str(HSTS_ONE_YEAR if lan.enabled else 0),
    }


def backend_python(root: Path | None = None) -> Path:
    """Python des Backend-Environments (dort ist ``cryptography`` installiert)."""
    base = Path(root) if root is not None else project_root()
    candidates = (
        base / ".venv" / "Scripts" / "python.exe",
        base / ".venv" / "bin" / "python",
    )
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return Path(sys.executable)


def certificate_arguments(lan: LanSettings, out_dir: Path) -> list[str]:
    """Argumente für ``python -m app.certificates`` (ohne Programmnamen)."""
    args = [
        "-m",
        "app.certificates",
        "--host",
        lan.hostname,
        "--out",
        str(out_dir),
        "--pfx-password",
        lan.pfx_password or DEFAULT_PFX_PASSWORD,
        "--print-install-help",
    ]
    for address in lan.ip_addresses:
        args.extend(["--ip", address])
    return args


def create_certificates(
    lan: LanSettings,
    *,
    root: Path | None = None,
    python: Path | None = None,
    force: bool = False,
) -> tuple[CommandResult, Path]:
    """Erzeugt CA + Server-Zertifikat im Backend-Environment und schreibt die Anleitung."""
    base = Path(root) if root is not None else project_root()
    cert_dir = base / "certs"
    cert_dir.mkdir(parents=True, exist_ok=True)
    args = certificate_arguments(lan, cert_dir)
    if force:
        args.append("--force")
    command = [str(python or backend_python(base)), *args]
    env = {**os.environ, "PYTHONPATH": str(base / "backend"), "PYTHONIOENCODING": "utf-8"}
    result = run_capture(command, cwd=base, env=env, timeout=120)

    instructions = cert_dir / "INSTALL.txt"
    lines = [
        "Smemo – Vertrauen der lokalen CA herstellen",
        f"Host: https://{lan.hostname}:{lan.tls_port}",
        "",
        result.text,
    ]
    try:
        instructions.write_text("\n".join(lines) + "\n", encoding="utf-8")
    except OSError:  # pragma: no cover - Dateisystem voll/gesperrt
        instructions = cert_dir
    return result, instructions


def apply_lan_settings(
    lan: LanSettings,
    *,
    root: Path | None = None,
    python: Path | None = None,
    create_certs: bool = True,
    force_certs: bool = False,
) -> WizardResult:
    """Schreibt die ``.env``-Werte und (im LAN-Modus) die Zertifikate."""
    base = Path(root) if root is not None else project_root()
    env_path = base / ".env"
    _, messages = ensure_env(env_path)
    # Nur die Netzwerk-Werte ersetzen – Kommentare in der .env bleiben erhalten.
    update_env(build_env_values(lan), env_path)

    result = WizardResult(env_path=env_path, messages=list(messages))
    if lan.enabled and create_certs:
        command_result, instructions = create_certificates(
            lan, root=base, python=python, force=force_certs
        )
        result.certificate_command = command_result.command
        result.instructions_path = instructions
        if not command_result.ok:
            result.certificate_error = (
                command_result.text.strip()
                or "Zertifikate konnten nicht erzeugt werden."
            )
        else:
            result.messages.append(f"Zertifikate erzeugt: {base / 'certs'}")
    return result


def apply_model_values(
    values: dict[str, object], *, root: Path | None = None
) -> Path:
    """Modell-Empfehlung (Hardware) in ``config.json`` schreiben.

    Nur bekannte Einstellungen werden übernommen – so kann die Empfehlung nichts
    kaputt machen, was der Launcher nicht kennt.
    """
    base = Path(root) if root is not None else project_root()
    current = load_config(base)
    for key, value in values.items():
        if key in DEFAULTS:
            current[key] = value
    return save_config(current, base)


def apply_database_settings(
    settings: DatabaseSettings, *, root: Path | None = None
) -> Path:
    """Datenbank-Auswahl in die ``.env`` schreiben (Passwort nur dort)."""
    base = Path(root) if root is not None else project_root()
    env_path = base / ".env"
    ensure_env(env_path)
    # Nur die Datenbank-Werte ersetzen – Kommentare in der .env bleiben erhalten.
    update_env(database_env_values(settings), env_path)
    return env_path


__all__ = [
    "DEFAULT_LAN_HOST",
    "DEFAULT_PFX_PASSWORD",
    "DEFAULT_TLS_PORT",
    "MIN_ADMIN_PASSWORD_LENGTH",
    "MIN_PFX_PASSWORD_LENGTH",
    "AccessSettings",
    "LanSettings",
    "WizardResult",
    "apply_access_settings",
    "apply_database_settings",
    "apply_lan_settings",
    "apply_model_values",
    "backend_python",
    "build_env_values",
    "certificate_arguments",
    "create_certificates",
    "normalize_hostname",
    "parse_ip_list",
    "validate_admin_password",
    "validate_hostname",
    "validate_ip_list",
    "validate_pfx_password",
    "validate_port",
]
