#!/usr/bin/env python3
"""Smemo Setup-Assistent (CLI). Aufruf:  python setup.py

Fuehrt durch die wichtigsten Einstellungen (Admin-Passwort, Betriebsart,
TLS/HTTP, Zertifikat) und schreibt die ``.env``. Zertifikate werden - wenn
moeglich - ueber ``python -m app.certificates`` (backend/.venv) erzeugt; die
Installationshinweise je Betriebssystem werden am Ende ausgegeben.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

from launcher.config import update_env
from launcher.wizard import (
    DEFAULT_LAN_HOST,
    DEFAULT_TLS_PORT,
    LanSettings,
    build_env_values,
    validate_admin_password,
    validate_hostname,
    validate_ip_list,
    validate_port,
)

ROOT = Path(__file__).resolve().parent
CERTS = ROOT / "certs"


def ask(label: str, default: str = "") -> str:
    suffix = f" [{default}]" if default else ""
    raw = input(f"{label}{suffix}: ").strip()
    return raw or default


def ask_yes(label: str, default: bool = True) -> bool:
    raw = input(f"{label} (j/n) [{'j' if default else 'n'}]: ").strip().lower()
    if not raw:
        return default
    return raw.startswith("j") or raw.startswith("y")


def ask_choice(label: str, options: list[str], default: str) -> str:
    print(label)
    for index, option in enumerate(options, 1):
        mark = " (Standard)" if option == default else ""
        print(f"  {index}) {option}{mark}")
    while True:
        raw = ask("Auswahl", str(options.index(default) + 1))
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1]
        print("  Bitte eine Zahl aus der Liste eingeben.")


def read_env(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if path.is_file():
        for line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, value = stripped.split("=", 1)
            values[key.strip()] = value.strip()
    return values


def backend_python() -> Path | None:
    """Python des Backend-Environments (dort ist ``cryptography`` installiert)."""
    for candidate in (
        ROOT / ".venv" / "Scripts" / "python.exe",
        ROOT / ".venv" / "bin" / "python",
    ):
        if candidate.is_file():
            return candidate
    return None


def gen_certificate(host: str, ips: list[str]) -> None:
    """Lokale CA + Server-Zertifikat erzeugen (ueber app.certificates) + Anleitung ausgeben."""
    python = backend_python()
    if python is None:
        print("\n[!] Kein backend/.venv gefunden - Zertifikat bitte so erzeugen:")
        extra = "".join(f" --ip {ip}" for ip in ips)
        print(f"    python -m app.certificates --host {host}{extra} --out certs --print-install-help")
        print("    (Backend-Env anlegen: python -m venv .venv && .venv-Installation, siehe README)")
        return
    args = [str(python), "-m", "app.certificates", "--host", host, "--out", str(CERTS), "--print-install-help"]
    for ip in ips:
        args += ["--ip", ip]
    print("\n[i] Erzeuge Zertifikat ...")
    code = subprocess.call(args, cwd=str(ROOT / "backend"))
    if code != 0:
        print("[!] Zertifikatserzeugung fehlgeschlagen (Ausgabe oben; cryptography im .venv vorhanden?).")


def write_acme_caddyfile(email: str, host: str) -> None:
    """Caddyfile fuer Let's-Encrypt (ACME) schreiben (Caddy holt das Zert selbst)."""
    content = (
        "{\n"
        f"\temail {email}\n"
        "\tadmin off\n"
        "}\n\n"
        f"https://{host} {{\n"
        "\tencode zstd gzip\n"
        "\treverse_proxy api:8080 {\n"
        "\t\theader_up X-Forwarded-Proto https\n"
        "\t\theader_up X-Forwarded-Host {host}\n"
        "\t}\n"
        "\theader {\n\t\t-Server\n\t}\n"
        "}\n"
    )
    path = ROOT / "Caddyfile.letsencrypt"
    path.write_text(content, encoding="utf-8")
    print(f"\n[i] Let's-Encrypt-Caddyfile geschrieben: {path}")
    print("    Als ./Caddyfile verwenden; Caddy holt das Zert automatisch.")
    print("    Voraussetzung: oeffentliche Domain + Ports 80 und 443 erreichbar.")


def per_os_help() -> None:
    print("\n=== CA auf den Geraeten installieren (nur bei lokaler CA noetig) ===")
    print("Windows: certs\\smemo-ca.crt doppelklicken -> Vertrauenswuerdige Stammzertifizierungsstellen")
    print("         oder: certutil -addstore -f Root certs\\smemo-ca.crt")
    print("Linux:   sudo cp certs/smemo-ca.crt /usr/local/share/ca-certificates/ && sudo update-ca-certificates")
    print("macOS:   Schluesselbund -> Immer vertrauen (alternative: security add-trusted-cert ...)")
    print("Android: certs/smemo-ca.cer als 'CA-Zertifikat' installieren")
    print("iOS:     certs/smemo-ca.cer als Profil -> Einstellungen -> Zertifikatsvertrauen aktivieren")


def main() -> int:
    print("== Smemo Setup-Assistent (CLI) ==")
    env_path = ROOT / ".env"
    env = read_env(env_path)

    while True:
        raw_password = ask(
            "Admin-Startpasswort (leer = Standard admin/admin)",
            env.get("SMEMO_ADMIN_INITIAL_PASSWORD", ""),
        )
        try:
            env["SMEMO_ADMIN_INITIAL_PASSWORD"] = validate_admin_password(raw_password)
            break
        except ValueError as exc:
            print(f"  [!] {exc}")
    while True:
        raw_port = ask("Port der Oberflaeche", env.get("SMEMO_PORT", "8080"))
        try:
            port = validate_port(raw_port, default=8080, label="Der Port der Oberflaeche")
            break
        except ValueError as exc:
            print(f"  [!] {exc}")
    env["SMEMO_PORT"] = str(port)

    mode = ask_choice(
        "Betriebsart", ["nur lokal (Loopback)", "LAN/Netz mit TLS"], "LAN/Netz mit TLS"
    )
    lan = mode.startswith("LAN")
    http_extra = ask_yes("Zusaetzlich unverschluesseltes HTTP erlauben (nur Debug)?", False)

    host = env.get("SMEMO_PUBLIC_HOST") or DEFAULT_LAN_HOST
    ips: tuple[str, ...] = ()
    tls_port = DEFAULT_TLS_PORT
    cert_mode = "lokal"
    if lan:
        while True:
            try:
                host = validate_hostname(ask("Hostname (z. B. smemo.lan)", host))
                break
            except ValueError as exc:
                print(f"  [!] {exc}")
        while True:
            raw_ips = ask("Weitere IP-Adressen (kommagetrennt, leer = keine)", "")
            try:
                ips = validate_ip_list(raw_ips)
                break
            except ValueError as exc:
                print(f"  [!] {exc}")
        while True:
            try:
                tls_port = validate_port(
                    ask("TLS-Port", env.get("SMEMO_TLS_PORT", str(DEFAULT_TLS_PORT)))
                )
                break
            except ValueError as exc:
                print(f"  [!] {exc}")
        cert_mode = ask_choice(
            "Zertifikat",
            ["lokale CA (klassisch)", "Let's Encrypt (ACME)", "eigenes Zertifikat"],
            "lokale CA (klassisch)",
        )
    # Netzwerk-/TLS-Werte aus derselben Quelle wie der GUI-Assistent
    # (launcher/wizard.py) – so schreiben beide Wege identische Schluessel.
    env.update(
        build_env_values(
            LanSettings(
                enabled=lan,
                hostname=host,
                ip_addresses=ips if lan else (),
                tls_port=tls_port,
            )
        )
    )

    if http_extra:
        env["SMEMO_BIND_ADDRESS"] = "0.0.0.0"
        if not lan:
            env["SMEMO_COOKIE_SECURE"] = "auto"
        current_hosts = [h for h in env.get("SMEMO_ALLOWED_HOSTS", "").split(",") if h]
        for extra_host in ["127.0.0.1", *ips]:
            if extra_host:
                current_hosts.append(extra_host)
        env["SMEMO_ALLOWED_HOSTS"] = ",".join(dict.fromkeys(current_hosts))

    env_path.parent.mkdir(parents=True, exist_ok=True)
    if not env_path.is_file():
        example = ROOT / ".env.example"
        if example.is_file():
            env_path.write_text(
                example.read_text(encoding="utf-8"), encoding="utf-8"
            )
        else:
            env_path.write_text("", encoding="utf-8")
    # Nur die gesetzten Werte ersetzen – Kommentare in der .env bleiben erhalten.
    update_env(env, env_path)
    print(f"\n[ok] .env geschrieben: {env_path}")

    if lan:
        CERTS.mkdir(parents=True, exist_ok=True)
        if cert_mode.startswith("lokale"):
            gen_certificate(host, ips)
            per_os_help()
        elif cert_mode.startswith("Let"):
            write_acme_caddyfile(ask("E-Mail fuer Let's Encrypt", ""), host)
        else:
            print("\n[i] Eigenes Zertifikat: lege certs/server.crt und certs/server.key ab (PEM inkl. Kette).")
            print("    Der Name muss zu SMEMO_PUBLIC_HOST passen.")

    addr = f"https://{host}:{env.get('SMEMO_TLS_PORT', '8443')}" if lan else f"http://127.0.0.1:{port}"
    print("\n== Fertig ==")
    print(f"  Adresse: {addr}")
    print("  Start:   docker compose up -d --build   (bzw. ./smemo.sh)")
    if http_extra:
        print(f"  HTTP (Debug): http://<ip>:{port}  -> Host in SMEMO_ALLOWED_HOSTS, SMEMO_COOKIE_SECURE=auto")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print("\nAbgebrochen.")
        raise SystemExit(1)
