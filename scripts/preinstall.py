"""Vorbereitung des Projektordners – Teil der Vorinstallation.

Die **Systempakete** (Docker/Podman, Tkinter, ffmpeg) installiert die Hülle:

    Linux/macOS   ./scripts/pre-install.sh
    Windows       powershell -ExecutionPolicy Bypass -File scripts\\pre-install.ps1

Dieses Skript erledigt danach alles Projektlokale und lässt sich auch einzeln
aufrufen (überall, wo Python 3.10+ läuft):

    python3 scripts/preinstall.py              # .env, Ordner, Client-Umgebung, Modelle
    python3 scripts/preinstall.py --check      # nur prüfen, nichts ändern
    python3 scripts/preinstall.py --dry-run    # zeigen, was passieren würde
    python3 scripts/preinstall.py --skip models,whisper
    python3 scripts/preinstall.py --with-backend --with-docker --with-llm

Schritte (Reihenfolge, jeder einzeln überspringbar):

    env      .env aus .env.example anlegen, Rechte 0600
    dirs     data/ und models/… anlegen
    client   .venv-client anlegen und Aufnahme-Client installieren
    models   Sprecher-Modelle laden (scripts/fetch_models.py, ~35 MB)
    whisper  Whisper-Modell laden (scripts/fetch_whisper.py, ~500 MB)
    backend  .venv mit backend/requirements.txt (nur für lokale Entwicklung)
    docker   Container-Image bauen (docker/podman)
    llm      llama3.1:8b in Ollama ziehen (mehrere GB)
    start    Backend starten (docker compose up -d) und Erreichbarkeit prüfen

Rückgabecode 0 = alles erledigt, 1 = mindestens ein Schritt fehlgeschlagen.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Sequence
from pathlib import Path

MIN_PYTHON = (3, 10)
# Für neuere Versionen fehlen oft Wheels (numpy & Co.) – nur als Notlösung nutzen.
MAX_PYTHON = (3, 13)
PREINSTALL_VERSION = "1.9"
CLIENT_VENV = ".venv-client"
BACKEND_VENV = ".venv"
DIRECTORIES = ("data", "models", "models/sherpa", "models/whisper", "models/hf")
CLIENT_EXTRAS = "mic,apps"
LLM_MODEL = "llama3.1:8b"
API_IMAGE = "localhost/smemo-api:local"
STEPS = ("env", "dirs", "client", "models", "whisper", "backend", "docker", "llm", "start")

PROBE = """
import sys
print('version', '%d.%d' % sys.version_info[:2])
import venv  # noqa: F401
print('venv', 'ok')
try:
    import ensurepip  # noqa: F401
except Exception as exc:
    print('ensurepip', 'fehlt (%s)' % exc.__class__.__name__)
else:
    print('ensurepip', 'ok')
try:
    import tkinter  # noqa: F401
except Exception as exc:
    print('tkinter', 'fehlt (%s)' % exc.__class__.__name__)
else:
    print('tkinter', 'ok')
"""


def venv_package() -> str:
    """Name des Distro-Pakets für ``venv``/``ensurepip`` (z. B. ``python3.12-venv``)."""
    minor = sys.version_info.minor
    if sys.version_info.major == 3:
        return f"python3.{minor}-venv"
    return f"python{sys.version_info.major}.{minor}-venv"


def venv_hint() -> str:
    """Konkreter Installationsbefehl für das ``venv``-Modul (je nach System)."""
    package = venv_package()
    if os.name == "nt":
        return (
            "Python reparieren/neu installieren (Modul 'venv' muss vorhanden sein): "
            "py -3 -m ensurepip --upgrade"
        )
    if shutil.which("apt-get"):
        return f"sudo apt install python3-venv {package} python3-tk"
    if shutil.which("dnf") or shutil.which("yum"):
        return "sudo dnf install python3 python3-pip python3-tkinter"
    if shutil.which("pacman"):
        return "sudo pacman -S python tk"
    if shutil.which("zypper"):
        return "sudo zypper install python3 python3-tk"
    if sys.platform == "darwin":
        return "brew install python"
    return f"Paket mit dem venv-Modul installieren (Debian/Ubuntu: {package})"


# Reihenfolge zählt: erster Treffer gewinnt.
PIP_HINTS: tuple[tuple[str, str], ...] = (
    (
        "no module named pip",
        "In der Umgebung fehlt pip – Debian/Ubuntu: sudo apt install python3-venv "
        "python3.<version>-venv, danach 'rm -rf .venv-client' und erneut starten",
    ),
    (
        "no module named ensurepip",
        "ensurepip fehlt (Paket python3-venv) – venv kann kein pip anlegen",
    ),
    (
        "no matching distribution",
        "Kein passendes Paket für dieses Python/System – hilft oft: Python 3.12 nutzen "
        "oder --only-binary :all: prüfen",
    ),
    (
        "failed building wheel",
        "Compiler/Header fehlen: sudo apt install build-essential python3-dev "
        "(Fedora: gcc python3-devel)",
    ),
    ("error: command 'gcc'", "Compiler fehlt: sudo apt install build-essential python3-dev"),
    (
        "externally-managed-environment",
        "System-Python ist geschützt – die Installation muss in .venv-client erfolgen "
        "(genau das macht dieses Skript)",
    ),
    (
        "temporary failure in name resolution",
        "Kein DNS/Internet – Netzwerk oder Proxy prüfen (HTTPS_PROXY/NO_PROXY)",
    ),
    ("connection", "PyPI nicht erreichbar – Internet/Proxy prüfen (HTTPS_PROXY)"),
    ("read timed out", "Zeitüberschreitung bei PyPI – erneut ausführen"),
    ("certificate", "TLS-Problem (Proxy-Zertifikat) – PIP_CERT/REQUESTS_CA_BUNDLE setzen"),
    ("permission denied", "Schreibrechte im Projektordner prüfen (kein sudo für venv nutzen)"),
    ("no space left", "Kein Speicherplatz mehr auf dem Datenträger"),
)


def pip_hint(output: str) -> str:
    """Passenden Hinweis zu einer pip-Fehlerausgabe wählen."""
    lowered = (output or "").lower()
    for needle, hint in PIP_HINTS:
        if needle in lowered:
            return hint
    return "pip-Ausgabe oben prüfen; vollständiges Protokoll steht im Projektordner"


# Zeilen, die pip selbst als Hinweis anhängt – nicht als Ursache taugen.
_PIP_NOISE = ("hint:", "note:", "see ", "you may need", "to fix this")
_NETWORK_MARKERS = (
    "connection",
    "timed out",
    "timeout",
    "temporary failure",
    "ssl",
    "proxy",
    "network",
    "remote server",
    "readtimeouterror",
    "newconnectionerror",
    "connectionerror",
)


def pip_cause(output: str) -> str:
    """Aussagekräftigste Fehlerzeile aus einer pip-Ausgabe (ohne ``hint:``)."""
    lines = [line.strip() for line in (output or "").splitlines() if line.strip()]
    noisy = tuple(_PIP_NOISE)
    # 1) echte Fehlerzeilen bevorzugen
    for line in reversed(lines):
        low = line.lower()
        if low.startswith(noisy):
            continue
        if (
            low.startswith("error")
            or "no matching distribution" in low
            or "failed building" in low
            or "could not build" in low
            or "could not find a version" in low
        ):
            return line
    # 2) Netzwerkfehler
    for line in reversed(lines):
        low = line.lower()
        if any(marker in low for marker in _NETWORK_MARKERS):
            return line
    # 3) letzte sinnvolle Zeile
    for line in reversed(lines):
        if not line.lower().startswith(noisy):
            return line
    return ""


def is_network_error(output: str) -> bool:
    """Lohnt ein neuer Versuch (Netzwerk/Proxy/Timeout)?"""
    lowered = (output or "").lower()
    return any(marker in lowered for marker in _NETWORK_MARKERS)


def run_pip(
    command: list[str],
    reporter: Reporter,
    *,
    root: Path,
    log_name: str,
) -> tuple[int, str]:
    """pip ausführen und die Ausgabe **live** durchreichen (und mitschreiben).

    Vorher wurde die Ausgabe komplett abgefangen – bei großen Downloads sah das
    wie ein Hänger aus. Fortschrittsbalken (pip schreibt sie mit ``\\r``) werden
    übersprungen, damit die Konsole lesbar bleibt; alles landet im Protokoll.
    """
    shown = " ".join(str(part) for part in command)
    reporter.info(f"$ {shown}")
    if reporter.dry_run:
        return 0, ""
    try:
        process = subprocess.Popen(  # noqa: S603 - feste Argumentliste
            [str(part) for part in command],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            encoding="utf-8",
            errors="replace",
        )
    except OSError as exc:
        reporter.warn(f"Befehl nicht ausführbar: {shown} ({exc})")
        return 127, ""

    collected: list[str] = []
    stream = process.stdout
    try:
        if stream is not None:
            for raw in stream:
                line = raw.rstrip("\n")
                if not line.strip():
                    continue
                collected.append(line)
                if "\r" in line:
                    continue  # Fortschrittsbalken – nur ins Protokoll
                reporter.info(line)
    except KeyboardInterrupt:
        process.terminate()
        raise
    finally:
        if stream is not None:
            stream.close()

    code = process.wait()
    output = "\n".join(collected)
    if code != 0:
        try:
            (root / log_name).write_text(output, encoding="utf-8")
            reporter.info(f"vollständiges Protokoll: {root / log_name}")
        except OSError:
            pass
    return code, output


def pip_index_args(index_url: str) -> list[str]:
    """Eigener Paketindex (Firmennetz/Proxy) für pip."""
    url = (index_url or "").strip()
    return ["--index-url", url] if url else []


# Netzwerk-Toleranz für pip: langsamere Verbindungen brechen sonst bei 15 s ab.
PIP_NETWORK_ARGS = ("--timeout", "30", "--retries", "5")
# Eigene Wiederholungen bei Netzwerkfehlern (pip-Cache hilft beim zweiten Lauf).
PIP_ATTEMPTS = 3
PIP_RETRY_DELAY = 5


def pip_available(python: Path) -> bool:
    """Hat die Umgebung ein funktionierendes pip?"""
    result = subprocess.run(
        [str(python), "-m", "pip", "--version"],
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode == 0


def install_package(
    python: Path,
    target: str,
    reporter: Reporter,
    *,
    root: Path,
    log_name: str,
    index_url: str = "",
) -> tuple[bool, str]:
    """Paket installieren – erst editierbar, sonst normal (mit klarer Ursache)."""
    index = pip_index_args(index_url)
    attempts = (("editierbar", ["-e", target]), ("normal", [target]))
    output = ""
    for label, extra in attempts:
        for attempt in range(1, PIP_ATTEMPTS + 1):
            if attempt > 1:
                reporter.info(
                    f"Netzwerkfehler – neuer Versuch {attempt}/{PIP_ATTEMPTS} "
                    f"in {PIP_RETRY_DELAY} s (pip-Cache wird genutzt) …"
                )
                time.sleep(PIP_RETRY_DELAY)
            code, output = run_pip(
                [
                    str(python),
                    "-m",
                    "pip",
                    "install",
                    "--upgrade",
                    "--disable-pip-version-check",
                    *PIP_NETWORK_ARGS,
                    *index,
                    *extra,
                ],
                reporter,
                root=root,
                log_name=log_name,
            )
            if code == 0:
                reporter.info(f"Installationsart: {label}")
                return True, output
            if not is_network_error(output):
                reporter.warn(f"Installation ({label}) fehlgeschlagen – nächster Versuch")
                break  # dauerhafter Fehler (z. B. kein Wheel) → andere Art probieren
            if attempt == PIP_ATTEMPTS:
                reporter.warn(
                    f"Installation ({label}): Netzwerk nach {PIP_ATTEMPTS} Versuchen "
                    "weiterhin gestört"
                )
    return False, output


class Reporter:
    """Ausgabe mit Präfixen; sammelt Fehler für den Rückgabecode."""

    def __init__(self, *, dry_run: bool = False) -> None:
        self.dry_run = dry_run
        self.failures: list[str] = []

    def head(self, text: str) -> None:
        print(f"\n== {text} ==")

    def ok(self, text: str) -> None:
        print(f"[ok]   {text}")

    def skip(self, text: str) -> None:
        print(f"[--]   {text}")

    def warn(self, text: str) -> None:
        print(f"[!!]   {text}")

    def fail(self, text: str) -> None:
        print(f"[xx]   {text}")
        self.failures.append(text)

    def info(self, text: str) -> None:
        print(f"       {text}")


def repo_root() -> Path:
    """Projektordner (Elternverzeichnis von ``scripts/``)."""
    return Path(__file__).resolve().parents[1]


def venv_python(root: Path, name: str) -> Path:
    """Interpreter in einer virtuellen Umgebung (Windows: Scripts, sonst bin)."""
    if os.name == "nt":
        return root / name / "Scripts" / "python.exe"
    return root / name / "bin" / "python"


def run(
    command: list[str],
    reporter: Reporter,
    *,
    cwd: Path | None = None,
) -> int:
    """Befehl ausführen (Ausgabe direkt durchreichen)."""
    shown = " ".join(str(part) for part in command)
    reporter.info(f"$ {shown}")
    if reporter.dry_run:
        return 0
    try:
        return subprocess.run(
            [str(part) for part in command], cwd=str(cwd) if cwd else None, check=False
        ).returncode
    except OSError as exc:
        reporter.fail(f"Befehl nicht ausführbar: {shown} ({exc})")
        return 127


def probe_python(executable: str) -> dict[str, str]:
    """Version, ``venv``-Modul und Tkinter eines Interpreters prüfen."""
    result = subprocess.run(
        [executable, "-c", PROBE], capture_output=True, text=True, check=False
    )
    values: dict[str, str] = {}
    for line in (result.stdout or "").splitlines():
        key, _, value = line.partition(" ")
        if key and value:
            values[key] = value.strip()
    return values


def detect_runtime() -> tuple[str, str]:
    """Container-Laufzeit ermitteln: ``("docker"|"podman"|"", Compose-Status)``."""
    docker = shutil.which("docker")
    if docker:
        compose = subprocess.run(
            [docker, "compose", "version"], capture_output=True, text=True, check=False
        )
        if compose.returncode == 0:
            first = (compose.stdout or "").strip().splitlines()
            return "docker", first[0] if first else "docker compose"
        return "docker", "docker compose fehlt"
    podman = shutil.which("podman")
    if podman:
        version = subprocess.run(
            [podman, "--version"], capture_output=True, text=True, check=False
        )
        return "podman", (version.stdout or "").strip()
    return "", ""


# -- Docker-Zugriff (gemeinsam mit dem Launcher) ------------------------------
# Die Entscheidung trifft ``scripts/docker-access.sh`` – dasselbe Skript nutzt
# der Launcher und alle Shell-Wrapper. Hier wird nur dessen Ergebnis übernommen,
# damit Vorinstallation und Launcher nie auseinanderlaufen.
_ACCESS: object | None = None


def _quiet(
    command: Sequence[str], *, cwd: Path | None = None
) -> tuple[int, str]:
    """Kurzen Befehl ohne Ausgabe ausführen: ``(Rückgabecode, Ausgabe)``."""
    try:
        result = subprocess.run(
            [str(part) for part in command],
            cwd=str(cwd) if cwd is not None else None,
            capture_output=True,
            text=True,
            check=False,
            stdin=subprocess.DEVNULL,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return 127, ""
    return result.returncode, (result.stdout or "") + (result.stderr or "")


def docker_access_module():
    """Gemeinsame Zugriffslogik (``launcher/docker_access.py``)."""
    root = repo_root()
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    try:
        from launcher import docker_access as module
    except Exception:  # noqa: BLE001 - Skript einzeln kopiert
        return None
    return module


def reset_docker_access() -> None:
    """Zugriff neu bestimmen (z. B. nachdem Docker installiert wurde)."""
    global _ACCESS
    _ACCESS = None


def docker_access():
    """Aufgelöster Zugriff (``Access``) oder ``None`` ohne Launcher-Modul."""
    global _ACCESS
    if _ACCESS is None:
        module = docker_access_module()
        if module is None:
            return None
        root = repo_root()
        _ACCESS = module.resolve(
            lambda command: _quiet(command, cwd=root),
            script=module.script_path(root),
            root=root,
        )
    return _ACCESS


def docker_doctor() -> str:
    """Diagnose-Ausgabe von ``docker-access.sh check`` (leer, wenn möglich)."""
    module = docker_access_module()
    if module is None:
        return ""
    root = repo_root()
    if not module.script_path(root).is_file() or not shutil.which("bash"):
        return ""
    # Relativer Aufruf: POSIX-Shells (Git Bash/WSL) verstehen "C:\\…" nicht.
    code, text = _quiet(["bash", "scripts/docker-access.sh", "check"], cwd=root)
    return "" if code == 0 else (text or "").strip()


def docker_command(args: Sequence[str]) -> list[str]:
    """``docker …`` mit dem Zugriff, der auf diesem Rechner funktioniert."""
    module = docker_access_module()
    access = docker_access()
    if module is None or access is None:
        return [str(part) for part in args]
    return module.command([str(part) for part in args], access)


def docker_daemon_state() -> tuple[bool, str]:
    """Läuft der Docker-Daemon? (leerer Text = alles in Ordnung).

    Wichtig für Linux: ``docker info`` scheitert mit „permission denied", wenn der
    Benutzer nicht in der Gruppe ``docker`` ist – der Daemon läuft trotzdem.
    """
    module = docker_access_module()
    access = docker_access()
    if module is not None and access is not None:
        if access.usable:
            return True, ""
        if access.kind in (module.STOPPED, module.MISSING):
            return False, ""
        hint = (
            "Docker-Daemon läuft, aber ohne Zugriff: ./scripts/docker-access.sh fix "
            "(oder sudo usermod -aG docker $USER) – ohne neue Anmeldung"
        )
        return False, hint
    try:
        result = subprocess.run(
            docker_command(["docker", "info"]),
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return False, ""
    if result.returncode == 0:
        return True, ""
    text = ((result.stdout or "") + (result.stderr or "")).lower()
    if "permission denied" in text or "zugriff verweigert" in text:
        return False, (
            "Docker-Daemon läuft, aber ohne Zugriff: sudo usermod -aG docker $USER, "
            "danach ab- und wieder anmelden – oder ./scripts/docker-access.sh fix"
        )
    return False, ""


# -- Schritte ---------------------------------------------------------------
def runtime_ids() -> tuple[str, str]:
    """UID/GID des aufrufenden Benutzers (unter Windows leer)."""
    getuid = getattr(os, "getuid", None)
    getgid = getattr(os, "getgid", None)
    if not callable(getuid) or not callable(getgid):
        return "", ""
    return str(getuid()), str(getgid())


def ensure_env(root: Path, reporter: Reporter) -> None:
    """``.env`` anlegen bzw. fehlende Pflichtwerte ergänzen.

    Ergänzt werden – unter Linux/macOS – ``SMEMO_RUN_UID``/``SMEMO_RUN_GID``.
    Letztere sorgen dafür, dass der Container als derselbe Benutzer läuft wie der
    Host und die Bind-Mounts ``./data``/``./models`` beschreiben darf.
    """
    example = root / ".env.example"
    target = root / ".env"
    if not example.is_file():
        reporter.fail(f".env.example fehlt in {root}")
        return
    uid, gid = runtime_ids()

    def wanted() -> dict[str, str]:
        values: dict[str, str] = {}
        if uid:
            values["SMEMO_RUN_UID"] = uid
            values["SMEMO_RUN_GID"] = gid
        return values

    def fill(text: str) -> tuple[str, list[str]]:
        lines = text.splitlines()
        changed: list[str] = []
        values = wanted()
        present = {line.split("=", 1)[0].strip() for line in lines if "=" in line}
        for index, line in enumerate(lines):
            if "=" not in line:
                continue
            key = line.split("=", 1)[0].strip()
            if key in values and not line.split("=", 1)[1].strip():
                lines[index] = f"{key}={values[key]}"
                changed.append(key)
        for key, value in values.items():
            if key not in present:
                lines.append(f"{key}={value}")
                changed.append(key)
        return "\n".join(lines) + "\n", changed

    if target.is_file():
        text, changed = fill(target.read_text(encoding="utf-8-sig"))
        if not changed:
            reporter.skip(".env ist vorhanden (Container-Benutzer gesetzt)")
            return
        if reporter.dry_run:
            reporter.info("würde in .env ergänzen: " + ", ".join(changed))
            return
        target.write_text(text, encoding="utf-8")
        reporter.ok(".env ergänzt: " + ", ".join(changed))
        return

    text, _ = fill(example.read_text(encoding="utf-8-sig"))
    if reporter.dry_run:
        reporter.info(f"würde {target} anlegen")
        return
    target.write_text(text, encoding="utf-8")
    if os.name != "nt":
        try:
            target.chmod(0o600)
        except OSError:
            pass
    reporter.ok(f".env angelegt (Rechte 0600): {target}")


def ensure_dirs(root: Path, reporter: Reporter) -> None:
    """Daten- und Modellordner anlegen."""
    created: list[str] = []
    for name in DIRECTORIES:
        path = root / name
        if path.is_dir():
            continue
        if not reporter.dry_run:
            path.mkdir(parents=True, exist_ok=True)
        created.append(name)
    if not created:
        reporter.skip("Ordner sind vorhanden (" + ", ".join(DIRECTORIES) + ")")
    elif reporter.dry_run:
        reporter.info("würde anlegen: " + ", ".join(created))
    else:
        reporter.ok("Ordner angelegt: " + ", ".join(created))


def _last_line(text: str) -> str:
    """Letzte aussagekräftige Zeile einer Fehlerausgabe."""
    lines = [line.strip() for line in (text or "").strip().splitlines() if line.strip()]
    return lines[-1] if lines else ""


def _venv_cause(output: str) -> str:
    """Aus der venv-Ausgabe die **Ursache** benennen (nicht die letzte Zeile).

    Debian/Ubuntu endet mit ``Failing command: …/bin/python3`` – die eigentliche
    Ursache (``ensurepip is not available``) steht darüber.
    """
    text = output or ""
    lowered = text.lower()
    if "ensurepip" in lowered:
        package = venv_package()
        return (
            f"ensurepip fehlt – Paket {package} installieren "
            f"(Debian/Ubuntu: sudo apt install {package} python3-venv)"
        )
    if "no space left" in lowered:
        return "kein Speicherplatz mehr auf dem Datenträger"
    if "permission denied" in lowered:
        return "keine Schreibrechte im Projektordner (venv nicht mit sudo anlegen)"
    lines = [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.strip().lower().startswith("failing command")
    ]
    return lines[-1] if lines else "unbekannter Fehler"


def _output_lines(text: str, limit: int = 8) -> list[str]:
    """Aussagekräftige Zeilen einer Ausgabe (ohne ``Failing command``)."""
    lines = [
        line.rstrip()
        for line in (text or "").strip().splitlines()
        if line.strip() and not line.strip().lower().startswith("failing command")
    ]
    return lines[:limit]


GET_PIP_URL = "https://bootstrap.pypa.io/get-pip.py"
# Sicherheitsgrenzen für den Bootstrap (offizielles PyPA-Skript, nur HTTPS):
MAX_GET_PIP_BYTES = 8 * 1024 * 1024
GET_PIP_MARKER = b"get-pip"
# Von der Kommandozeile gesetzt: --no-get-pip schaltet den Download ab.
ALLOW_GET_PIP = True


def retire_directory(path: Path, reporter: Reporter) -> Path | None:
    """Kaputte Umgebung **umbenennen** statt löschen (nachvollziehbar, umkehrbar)."""
    if not path.exists():
        return None
    stamp = time.strftime("%Y%m%d-%H%M%S")
    target = path.with_name(f"{path.name}.broken-{stamp}")
    try:
        path.rename(target)
    except OSError as exc:
        reporter.warn(f"{path} ließ sich nicht umbenennen ({exc}) – bleibt liegen")
        return None
    reporter.info(f"alte Umgebung gesichert: {target} (kann gelöscht werden)")
    return target


def install_pip_without_ensurepip(
    python: Path,
    reporter: Reporter,
    *,
    root: Path,
    log_name: str,
) -> bool:
    """``pip`` über ``get-pip.py`` nachziehen – funktioniert **ohne** ensurepip.

    Nötig auf Debian/Ubuntu, wenn z. B. für Python 3.14 kein ``python3.14-venv``
    angeboten wird: ``python -m venv --without-pip`` anlegen, dann pip mit dem
    offiziellen Bootstrap-Skript installieren.

    Sicherheitsgrenzen: ausschließlich HTTPS (auch nach Weiterleitungen),
    Zeitlimit, Größenlimit, Plausibilitätsprüfung des Inhalts und Installation
    **nur** mit dem Python der Zielumgebung. Mit ``--no-get-pip`` abschaltbar.
    """
    import tempfile
    import urllib.request

    if not ALLOW_GET_PIP:
        reporter.warn("get-pip.py ist abgeschaltet (--no-get-pip)")
        return False
    if not GET_PIP_URL.startswith("https://"):
        reporter.warn(f"unsichere Quelle abgelehnt: {GET_PIP_URL}")
        return False
    reporter.warn("ensurepip fehlt – hole pip über get-pip.py nach (einmalig)")
    reporter.info("lade get-pip.py (~2,4 MB) …")
    temp = Path(tempfile.mkdtemp(prefix="smemo-getpip-"))
    script = temp / "get-pip.py"
    try:
        with urllib.request.urlopen(GET_PIP_URL, timeout=60) as response:  # noqa: S310
            final_url = str(response.geturl())
            if not final_url.startswith("https://"):
                reporter.warn(f"Weiterleitung auf unverschlüsselte URL: {final_url}")
                return False
            data = response.read(MAX_GET_PIP_BYTES + 1)
        if len(data) > MAX_GET_PIP_BYTES:
            reporter.warn(
                f"get-pip.py ist unerwartet groß (>{MAX_GET_PIP_BYTES} Bytes) – abgebrochen"
            )
            return False
        if GET_PIP_MARKER not in data.lower():
            reporter.warn("get-pip.py hat unerwarteten Inhalt – abgebrochen")
            return False
        script.write_bytes(data)
    except Exception as exc:  # noqa: BLE001 - Netz/TLS/Proxy
        reporter.warn(f"get-pip.py nicht ladbar: {exc}")
        reporter.info("Ohne Internet: sudo apt install python3.X-venv  (oder uv nutzen)")
        return False
    reporter.info("installiere pip in die Umgebung (kann 30 s dauern) …")
    try:
        code, output = run_pip(
            [str(python), str(script), "--no-warn-script-location"],
            reporter,
            root=root,
            log_name=log_name,
        )
        if code != 0 or not pip_available(python):
            reporter.warn("get-pip.py ist fehlgeschlagen")
            if output:
                for line in _output_lines(output, limit=5):
                    reporter.info(line)
            return False
        reporter.ok("pip über get-pip.py installiert")
        return True
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def _repair_pip(
    python: Path,
    reporter: Reporter,
    *,
    root: Path,
    log_name: str,
) -> bool:
    """``pip`` in eine vorhandene Umgebung nachziehen (ensurepip, sonst get-pip)."""
    code, _ = run_pip(
        [str(python), "-m", "ensurepip", "--upgrade"],
        reporter,
        root=root,
        log_name=log_name,
    )
    if code == 0 and pip_available(python):
        return True
    return install_pip_without_ensurepip(python, reporter, root=root, log_name=log_name)


def create_venv(
    root: Path,
    name: str,
    reporter: Reporter,
    *,
    log_name: str = "pip-client.log",
    python_exe: str | Path | None = None,
) -> Path | None:
    """Virtuelle Umgebung mit **funktionierendem pip** bereitstellen.

    Zwei typische Fälle auf Debian/Ubuntu:

    * ``venv`` ist importierbar, aber ``ensurepip`` fehlt (Paket ``python3-venv``)
      → die Erzeugung bricht ab (Originalmeldung + Paketbefehl werden gezeigt).
    * Eine frühere Umgebung liegt ohne ``pip`` herum (``bin/python`` existiert) →
      ``pip`` wird per ``ensurepip`` nachgezogen, sonst die Umgebung neu gebaut.
    """
    target = root / name
    python = venv_python(root, name)
    if python.is_file():
        if reporter.dry_run or pip_available(python):
            reporter.skip(f"{name} ist vorhanden (mit pip)")
            return python
        reporter.warn(f"{name} hat kein pip – wird nachgezogen")
        if _repair_pip(python, reporter, root=root, log_name=log_name):
            reporter.ok(f"{name}: pip nachgezogen")
            return python
        reporter.warn(f"{name} ohne pip bleibt unbrauchbar – wird neu angelegt")
        retire_directory(target, reporter)
    elif target.exists():
        # Abgebrochene Umgebung ohne Interpreter: neu aufbauen.
        reporter.warn(f"{name} existiert ohne Interpreter – wird neu angelegt")
        if not reporter.dry_run:
            retire_directory(target, reporter)
    reporter.info(f"lege {name} an (einmalig) …")
    if reporter.dry_run:
        reporter.info(f"würde {name} anlegen")
        return python
    executable = str(python_exe or sys.executable)
    result = subprocess.run(
        [executable, "-m", "venv", str(target)],
        capture_output=True,
        text=True,
        check=False,
    )
    raw = (result.stderr or "") + (result.stdout or "")
    if result.returncode != 0 or not python.is_file():
        # Zweiter Versuch ohne pip: klappt auch ohne ensurepip (Debian/3.14).
        reporter.warn("Anlegen mit pip fehlgeschlagen – versuche es ohne pip")
        retire_directory(target, reporter)
        second = subprocess.run(
            [executable, "-m", "venv", "--without-pip", str(target)],
            capture_output=True,
            text=True,
            check=False,
        )
        raw += (second.stderr or "") + (second.stdout or "")
        if second.returncode != 0 or not python.is_file():
            reporter.fail(f"{name} konnte nicht angelegt werden – {_venv_cause(raw)}")
            for line in _output_lines(raw):
                reporter.info(line)
            reporter.info(f"Hilfe: {venv_hint()}")
            return None
    if not pip_available(python):
        if not install_pip_without_ensurepip(
            python, reporter, root=root, log_name=log_name
        ):
            reporter.fail(f"{name} wurde ohne pip angelegt – {_venv_cause(raw)}")
            reporter.info(f"Hilfe: {venv_hint()}")
            reporter.info(f"Danach: rm -rf {target} und erneut ausführen")
            return None
    reporter.ok(f"{name} angelegt (mit pip)")
    return python


def venv_creation_works() -> tuple[bool, str]:
    """Testet die venv-Erzeugung wirklich (nicht nur den Import des Moduls)."""
    return venv_works(sys.executable)


def venv_works(executable: str) -> tuple[bool, str]:
    """Kann dieser Interpreter eine Umgebung **mit pip** anlegen?"""
    import tempfile

    temp = Path(tempfile.mkdtemp(prefix="smemo-venv-check-"))
    try:
        probe = venv_python(temp, "probe")
        result = subprocess.run(
            [executable, "-m", "venv", str(temp / "probe")],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0 or not probe.is_file():
            return False, _venv_cause((result.stderr or "") + (result.stdout or ""))
        return True, ""
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def can_create_venv(executable: str) -> tuple[bool, str]:
    """Kann dieser Interpreter eine Umgebung anlegen? (pip darf später kommen.)

    ``--without-pip`` fragt ``ensurepip`` gar nicht ab – das klappt auch auf
    Debian/Ubuntu ohne ``python3.X-venv``. pip wird danach per ``ensurepip``
    oder ``get-pip.py`` nachgezogen.
    """
    import tempfile

    temp = Path(tempfile.mkdtemp(prefix="smemo-venv-check-"))
    try:
        probe = venv_python(temp, "probe")
        result = subprocess.run(
            [executable, "-m", "venv", "--without-pip", str(temp / "probe")],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0 or not probe.is_file():
            raw = (result.stderr or "") + (result.stdout or "")
            return False, _venv_cause(raw) or "venv lässt sich nicht anlegen"
        return True, ""
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def has_ensurepip(executable: str) -> bool:
    """Ist ``ensurepip`` nutzbar (Debian braucht dafür ``python3.X-venv``)?"""
    try:
        result = subprocess.run(
            [executable, "-m", "ensurepip", "--version"],
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def python_version(executable: str) -> tuple[int, int] | None:
    """Version eines Interpreters als ``(major, minor)``."""
    try:
        result = subprocess.run(
            [executable, "-c", "import sys; print('%d %d' % sys.version_info[:2])"],
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if result.returncode != 0:
        return None
    parts = (result.stdout or "").strip().split()
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        return None
    return int(parts[0]), int(parts[1])


def candidate_pythons() -> list[str]:
    """Interpreter, die für die Umgebung in Frage kommen (bester zuerst)."""
    candidates: list[str] = []
    seen: set[str] = set()

    def add(path: str | Path | None) -> None:
        if not path:
            return
        text = str(path)
        try:
            resolved = str(Path(text).resolve())
        except OSError:
            resolved = text
        if resolved in seen:
            return
        seen.add(resolved)
        candidates.append(text)

    add(sys.executable)
    for name in (
        "python3.13",
        "python3.12",
        "python3.11",
        "python3.10",
        "python3",
        "python",
    ):
        add(shutil.which(name))
    # Auch Interpreter finden, die nicht im PATH liegen (z. B. /usr/bin/python3.12).
    for folder in ("/usr/bin", "/usr/local/bin", "/opt/homebrew/bin"):
        try:
            entries = sorted(Path(folder).glob("python3*"), reverse=True)
        except OSError:
            continue
        for path in entries:
            name = path.name
            numbered = name.startswith("python3.") and name[8:].isdigit()
            if name != "python3" and not numbered:
                continue
            if path.is_file() and os.access(path, os.X_OK):
                add(path)
    return candidates


_VENV_PYTHON: dict[str, Path | None] = {}


def venv_python_for(reporter: Reporter, *, override: str = "") -> Path | None:
    """Interpreter für virtuelle Umgebungen wählen (mit ``venv`` **und** pip)."""
    key = override or "auto"
    if key in _VENV_PYTHON:
        return _VENV_PYTHON[key]
    chosen = find_venv_python(reporter, override=override)
    _VENV_PYTHON[key] = chosen
    return chosen


def find_venv_python(reporter: Reporter, *, override: str = "") -> Path | None:
    """Ersten Interpreter nehmen, der eine Umgebung anlegen kann.

    Entscheidend ist **nur**, ob ``venv --without-pip`` funktioniert; ob pip
    vorhanden ist, regelt ``create_venv`` (ensurepip bzw. get-pip.py). Genau daran
    scheiterte es vorher: der Filter verlangte „venv mit pip" und blockierte
    damit den eigenen Fallback.
    """
    if override:
        ok, detail = can_create_venv(override)
        if ok:
            reporter.ok(f"Python für die Umgebung: {override}")
            if not has_ensurepip(override):
                reporter.warn("ensurepip fehlt – pip wird über get-pip.py nachgezogen")
            return Path(override)
        reporter.fail(f"Python {override} kann keine Umgebung anlegen – {detail}")
        reporter.info(f"Hilfe: {venv_hint()}")
        return None

    skipped: list[str] = []
    fallback: list[str] = []
    for executable in candidate_pythons():
        version = python_version(executable)
        if version is None:
            continue
        label = f"{executable} (Python {version[0]}.{version[1]})"
        if version < MIN_PYTHON:
            skipped.append(f"{label}: zu alt (min. {MIN_PYTHON[0]}.{MIN_PYTHON[1]})")
            continue
        if version > MAX_PYTHON:
            fallback.append(executable)
            skipped.append(
                f"{label}: neuer als {MAX_PYTHON[0]}.{MAX_PYTHON[1]} "
                "(Wheels fehlen oft)"
            )
            continue
        ok, detail = can_create_venv(executable)
        if ok:
            reporter.ok(f"Python für die Umgebung: {label}")
            if not has_ensurepip(executable):
                reporter.warn("ensurepip fehlt – pip wird über get-pip.py nachgezogen")
            return Path(executable)
        skipped.append(f"{label}: {detail}")
    # Notlösung: neuere Version, die aber grundsätzlich funktioniert.
    for executable in fallback:
        ok, detail = can_create_venv(executable)
        if ok:
            version = python_version(executable) or (0, 0)
            reporter.warn(
                f"Python {version[0]}.{version[1]} ist neuer als "
                f"{MAX_PYTHON[0]}.{MAX_PYTHON[1]} – Wheels können fehlen. "
                f"Besser: python3.{MAX_PYTHON[1]} installieren."
            )
            if not has_ensurepip(executable):
                reporter.warn("ensurepip fehlt – pip wird über get-pip.py nachgezogen")
            return Path(executable)
        skipped.append(f"{executable}: {detail}")
    reporter.fail("Kein Python gefunden, der eine Umgebung anlegen kann")
    for line in skipped:
        reporter.info(line)
    reporter.info(f"Hilfe: {venv_hint()}")
    reporter.info(
        "Oder eine passende Version installieren (python3.12 + python3.12-venv) "
        "bzw. 'uv' nutzen – das bringt seinen eigenen Python mit."
    )
    return None


def ensure_client(
    root: Path,
    reporter: Reporter,
    *,
    extras: str = CLIENT_EXTRAS,
    index_url: str = "",
    python_override: str = "",
) -> None:
    """Aufnahme-Client in ``.venv-client`` installieren."""
    source = root / "client"
    if not (source / "pyproject.toml").is_file():
        # Der Client liegt im eigenen Repo (smemo-client). Im kombinierten
        # Checkout (alle Repos nebeneinander) über den Schwesterordner finden.
        sibling = root.parent / "smemo-client" / "client"
        if (sibling / "pyproject.toml").is_file():
            source = sibling
        else:
            reporter.fail(f"Client-Quelle fehlt: {source}")
            return
    interpreter = venv_python_for(reporter, override=python_override)
    if interpreter is None:
        return
    python = create_venv(
        root,
        CLIENT_VENV,
        reporter,
        log_name="pip-client.log",
        python_exe=interpreter,
    )
    if python is None:
        return
    index = pip_index_args(index_url)
    if not reporter.dry_run and not pip_available(python):
        reporter.warn("pip fehlt in der Umgebung – wird über ensurepip nachgezogen")
        run_pip(
            [str(python), "-m", "ensurepip", "--upgrade", *index],
            reporter,
            root=root,
            log_name="pip-client.log",
        )
    code, _ = run_pip(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--upgrade",
            "--quiet",
            "pip",
            *PIP_NETWORK_ARGS,
            *index,
        ],
        reporter,
        root=root,
        log_name="pip-client.log",
    )
    if code:
        reporter.warn("pip konnte nicht aktualisiert werden – fahre fort")
    spec = f"{source}[{extras}]" if extras else str(source)
    ok, output = install_package(
        python,
        spec,
        reporter,
        root=root,
        log_name="pip-client.log",
        index_url=index_url,
    )
    if not ok:
        cause = pip_cause(output)
        reporter.fail(
            "Aufnahme-Client konnte nicht installiert werden"
            + (f" – {cause}" if cause else "")
        )
        reporter.info(f"Hilfe: {pip_hint(output)}")
        if is_network_error(output):
            reporter.info(
                "Netzwerk war instabil: einfach erneut starten – bereits geladene "
                "Pakete liegen im pip-Cache und werden nicht neu geholt."
            )
            reporter.info("Alternativ anderen Index nutzen: --pip-index https://…/simple")
        reporter.info("Details/Protokoll: pip-client.log im Projektordner")
        return
    reporter.ok(f"Aufnahme-Client bereit: {python}")


def ensure_backend(
    root: Path,
    reporter: Reporter,
    *,
    index_url: str = "",
    python_override: str = "",
) -> None:
    """Backend-Abhängigkeiten in ``.venv`` (nur für lokale Entwicklung)."""
    requirements = root / "backend" / "requirements.txt"
    if not requirements.is_file():
        reporter.fail(f"backend/requirements.txt fehlt in {root}")
        return
    interpreter = venv_python_for(reporter, override=python_override)
    if interpreter is None:
        return
    python = create_venv(
        root,
        BACKEND_VENV,
        reporter,
        log_name="pip-backend.log",
        python_exe=interpreter,
    )
    if python is None:
        return
    index = pip_index_args(index_url)
    if not reporter.dry_run and not pip_available(python):
        reporter.warn("pip fehlt in der Umgebung – wird über ensurepip nachgezogen")
        run_pip(
            [str(python), "-m", "ensurepip", "--upgrade", *index],
            reporter,
            root=root,
            log_name="pip-backend.log",
        )
    code, _ = run_pip(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--upgrade",
            "--quiet",
            "pip",
            "setuptools",
            "wheel",
            *PIP_NETWORK_ARGS,
            *index,
        ],
        reporter,
        root=root,
        log_name="pip-backend.log",
    )
    if code:
        reporter.warn("pip konnte nicht aktualisiert werden – fahre fort")
    code, output = run_pip(
        [
            str(python),
            "-m",
            "pip",
            "install",
            "--disable-pip-version-check",
            *PIP_NETWORK_ARGS,
            *index,
            "-r",
            str(requirements),
        ],
        reporter,
        root=root,
        log_name="pip-backend.log",
    )
    if code != 0:
        cause = pip_cause(output)
        reporter.fail(
            "Backend-Abhängigkeiten konnten nicht installiert werden"
            + (f" – {cause}" if cause else "")
        )
        reporter.info(f"Hilfe: {pip_hint(output)}")
        return
    reporter.ok(f"Backend-Umgebung bereit: {python}")


def fetch_speaker_models(root: Path, reporter: Reporter) -> None:
    """Sprecher-Modelle (Segmentierung + Embedding) laden."""
    script = root / "scripts" / "fetch_models.py"
    if not script.is_file():
        reporter.fail(f"fetch_models.py fehlt: {script}")
        return
    reporter.info("Sprecher-Modelle (ca. 35 MB, kein Login nötig) …")
    if run([sys.executable, str(script)], reporter, cwd=root):
        reporter.fail("Sprecher-Modelle konnten nicht geladen werden")
        return
    reporter.ok("Sprecher-Modelle liegen in models/sherpa")


def fetch_whisper(root: Path, reporter: Reporter) -> None:
    """Whisper-Modell (faster-whisper small) laden."""
    script = root / "scripts" / "fetch_whisper.py"
    if not script.is_file():
        reporter.fail(f"fetch_whisper.py fehlt: {script}")
        return
    reporter.info("Whisper small (ca. 500 MB, wird geprüft) …")
    if run([sys.executable, str(script)], reporter, cwd=root):
        reporter.fail("Whisper-Modell konnte nicht geladen werden")
        return
    reporter.ok("Whisper-Modell liegt in models/whisper/small")


def build_images(root: Path, reporter: Reporter, runtime: str) -> None:
    """Container-Image bauen (``docker compose build api`` bzw. podman)."""
    if not runtime:
        reporter.skip("keine Container-Laufzeit gefunden – Image wird nicht gebaut")
        return
    if runtime == "podman":
        command = [
            "podman",
            "build",
            "--format",
            "docker",
            "-t",
            API_IMAGE,
            "-f",
            "backend/Dockerfile",
            "backend",
        ]
    else:
        command = docker_command(["docker", "compose", "build", "api"])
    if run(command, reporter, cwd=root):
        reporter.fail("Container-Image konnte nicht gebaut werden (Läuft der Daemon?)")
        return
    reporter.ok("Container-Image gebaut")


def pull_llm(root: Path, reporter: Reporter, runtime: str) -> None:
    """LLM-Modell in Ollama ziehen (mehrere GB)."""
    if not runtime:
        reporter.skip("keine Container-Laufzeit gefunden – LLM wird nicht geladen")
        return
    if runtime == "podman":
        command = ["podman", "exec", "smemo-ollama", "ollama", "pull", LLM_MODEL]
    else:
        command = docker_command(
            ["docker", "compose", "exec", "-T", "ollama", "ollama", "pull", LLM_MODEL]
        )
    if run(command, reporter, cwd=root):
        reporter.fail(
            f"{LLM_MODEL} nicht geladen – Container muss laufen "
            "(docker compose up -d ollama)"
        )
        return
    reporter.ok(f"{LLM_MODEL} liegt in Ollama")


# -- Backend starten ---------------------------------------------------------
def env_port(root: Path, default: str = "8080") -> str:
    """Port des Backends aus ``.env`` (``SMEMO_PORT``), sonst 8080."""
    try:
        text = (root / ".env").read_text(encoding="utf-8-sig")
    except OSError:
        return default
    for line in text.splitlines():
        if line.startswith("SMEMO_PORT="):
            value = line.split("=", 1)[1].strip().strip("'\"")
            if value.isdigit():
                return value
    return default


def backend_healthy(url: str) -> bool:
    """Antwortet ``/api/health`` mit ``ok``?"""
    import json
    import urllib.error
    import urllib.request

    request = urllib.request.Request(f"{url}/api/health")
    try:
        with urllib.request.urlopen(request, timeout=4) as response:  # noqa: S310 - lokal
            payload = json.load(response)
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return False
    return str(payload.get("status") or "") == "ok"


def wait_for_backend(root: Path, reporter: Reporter, *, timeout: float = 180.0) -> bool:
    """Warten, bis das Backend antwortet (erster Start braucht Zeit)."""
    url = f"http://127.0.0.1:{env_port(root)}"
    reporter.info(f"warte auf {url} (bis zu {int(timeout)} s) …")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if backend_healthy(url):
            return True
        time.sleep(2)
    return False


def start_backend(root: Path, reporter: Reporter, runtime: str) -> None:
    """Backend starten (``docker compose up -d``) und Erreichbarkeit prüfen."""
    if runtime == "podman":
        reporter.skip("Podman: Backend starten mit ./scripts/podman.sh start")
        return
    if runtime != "docker":
        reporter.skip("keine Container-Laufzeit – Backend wird nicht gestartet")
        return
    if reporter.dry_run:
        reporter.info("würde Backend starten: docker compose up -d")
        return
    has_image = _quiet(docker_command(["docker", "image", "inspect", API_IMAGE]))[0] == 0
    command = docker_command(
        ["docker", "compose", "up", "-d"] + ([] if has_image else ["--build"])
    )
    if has_image:
        reporter.info("Starte Backend …")
    else:
        reporter.info("Starte Backend (erster Start baut das Image – das dauert einige Minuten) …")
    if run(command, reporter, cwd=root):
        reporter.warn(
            "Backend konnte nicht gestartet werden – der Launcher (smemo.sh/smemo.cmd) "
            "holt das nach, sobald Docker bereit ist."
        )
        return
    reporter.ok("Container gestartet")
    if wait_for_backend(root, reporter):
        reporter.ok(f"Backend erreichbar: http://127.0.0.1:{env_port(root)}")
    else:
        reporter.warn(
            "Backend antwortet noch nicht – Protokoll: docker compose logs api "
            "(der Launcher wartet beim Start erneut)"
        )


# -- Prüfung und Start -------------------------------------------------------
def report_environment(root: Path, reporter: Reporter) -> bool:
    """Voraussetzungen prüfen (Python, Tkinter, ffmpeg, Container, Dateien)."""
    reporter.head(f"Prüfung (preinstall {PREINSTALL_VERSION}): {root}")
    healthy = True
    info = probe_python(sys.executable)
    version = info.get("version", "?")
    meets = tuple(int(part) for part in version.split(".")) >= MIN_PYTHON if version != "?" else False
    if meets:
        reporter.ok(f"Python {version} ({sys.executable})")
    else:
        reporter.fail(f"Python {version} – benötigt werden {MIN_PYTHON[0]}.{MIN_PYTHON[1]}+")
        healthy = False
    if info.get("venv") == "ok":
        reporter.ok("Modul venv vorhanden")
    else:
        reporter.fail(f"Modul venv fehlt – {venv_hint()}")
        healthy = False
    chosen = venv_python_for(reporter)
    if chosen is None:
        healthy = False
    elif has_ensurepip(str(chosen)):
        reporter.ok("pip: ensurepip vorhanden")
    elif ALLOW_GET_PIP:
        reporter.warn("pip: ensurepip fehlt – wird über get-pip.py nachgezogen")
    else:
        reporter.warn("pip: ensurepip fehlt und get-pip.py ist abgeschaltet (--no-get-pip)")
    tkinter = info.get("tkinter", "fehlt")
    if tkinter == "ok":
        reporter.ok("Tkinter vorhanden (Aufnahme-Fenster)")
    else:
        reporter.fail(
            f"Tkinter fehlt ({tkinter}) – Linux: python3-tk / Fedora: python3-tkinter"
        )
        healthy = False
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg:
        reporter.ok(f"ffmpeg: {ffmpeg}")
    else:
        reporter.warn("ffmpeg fehlt (nur nötig, wenn das Backend lokal statt im Container läuft)")
    runtime, detail = detect_runtime()
    if runtime:
        reporter.ok(f"Container: {runtime} ({detail})")
        if runtime == "docker":
            module = docker_access_module()
            access = docker_access()
            if module is not None and access is not None and access.usable:
                reporter.ok(module.explain(access))
            else:
                daemon_ok, daemon_note = docker_daemon_state()
                if daemon_ok:
                    reporter.ok("Docker-Daemon erreichbar")
                else:
                    healthy = False
                    report = docker_doctor().splitlines()
                    if report:
                        # Die Diagnose enthält Ursache und Reparaturhinweis.
                        for line in report:
                            reporter.info(line)
                    elif daemon_note:
                        reporter.fail(daemon_note)
                    else:
                        hint = (
                            "Docker Desktop starten"
                            if os.name == "nt"
                            else "sudo systemctl start docker"
                        )
                        reporter.warn(f"Docker-Daemon nicht erreichbar – {hint}")
    else:
        reporter.warn("weder docker noch podman gefunden – Backend läuft dann nur lokal")
    for name, label in ((".env", "Konfiguration"), (".venv-client", "Aufnahme-Client")):
        if (root / name).exists():
            reporter.ok(f"{name} vorhanden")
        else:
            reporter.warn(f"{name} fehlt ({label}) – wird beim Ausführen angelegt")
    if (root / "models" / "sherpa").is_dir() and any((root / "models" / "sherpa").glob("*/*.onnx")):
        reporter.ok("Sprecher-Modelle vorhanden")
    else:
        reporter.warn("Sprecher-Modelle fehlen – Schritt models ausführen")
    return healthy


def running_as_root() -> bool:
    """Läuft das Skript als root (nur Unix)?"""
    return os.name != "nt" and hasattr(os, "geteuid") and os.geteuid() == 0


def main(argv: list[str] | None = None) -> int:
    try:
        return _main(argv)
    except KeyboardInterrupt:
        print("\n[--]   Abgebrochen (Strg+C) – nichts weiter geändert.")
        return 130


def _main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Smemo-Vorbereitung: .env, Ordner, Client-Umgebung und Modelle anlegen.",
    )
    parser.add_argument("--root", default=None, help="Projektordner (Standard: dieses Repo)")
    parser.add_argument(
        "--version",
        action="store_true",
        help="Version dieses Skripts anzeigen und beenden",
    )
    parser.add_argument("--check", action="store_true", help="nur prüfen, nichts ändern")
    parser.add_argument("--dry-run", action="store_true", help="nur zeigen, was passieren würde")
    parser.add_argument(
        "--skip",
        default="",
        help=f"Schritte überspringen (Komma): {', '.join(STEPS)}",
    )
    parser.add_argument("--with-backend", action="store_true", help=".venv mit Backend-Abhängigkeiten")
    parser.add_argument("--with-docker", action="store_true", help="Container-Image bauen")
    parser.add_argument("--with-llm", action="store_true", help=f"{LLM_MODEL} nach Ollama laden")
    parser.add_argument("--client-extras", default=CLIENT_EXTRAS, help="Extras des Clients")
    parser.add_argument(
        "--pip-index",
        default="",
        help="eigener Paketindex/Proxy für pip (z. B. https://pypi.local/simple)",
    )
    parser.add_argument(
        "--python",
        default="",
        help="Interpreter für die Umgebungen (Standard: automatisch den besten wählen)",
    )
    parser.add_argument(
        "--no-get-pip",
        action="store_true",
        help="kein Download von get-pip.py (offline/air-gapped)",
    )
    parser.add_argument(
        "--allow-root",
        action="store_true",
        help="Ausführung als root erlauben (standardmäßig abgelehnt)",
    )
    args = parser.parse_args(argv)

    root = Path(args.root).expanduser().resolve() if args.root else repo_root()
    reporter = Reporter(dry_run=args.dry_run)
    _VENV_PYTHON.clear()  # frischer Lauf → Interpreter neu bestimmen
    reset_docker_access()  # frischer Lauf → Docker-Zugriff neu prüfen
    if args.version:
        print(f"preinstall {PREINSTALL_VERSION}")
        print(f"Skript:  {Path(__file__).resolve()}")
        print(f"Python:  {sys.version.split()[0]} ({sys.executable})")
        return 0

    # Nicht als root arbeiten: sonst gehören .venv*/Dateien root und spätere
    # Läufe als normaler Benutzer scheitern.
    if not args.allow_root and running_as_root():
        reporter.fail("Nicht als root ausführen – die Dateien würden root gehören")
        reporter.info("Ohne sudo starten (nur die Systempakete brauchen sudo)")
        reporter.info("Wenn es sein muss: --allow-root")
        return 2

    global ALLOW_GET_PIP
    ALLOW_GET_PIP = not args.no_get_pip
    skip = {name.strip() for name in args.skip.split(",") if name.strip()}
    unknown = skip - set(STEPS)
    if unknown:
        parser.error(f"Unbekannte Schritte: {', '.join(sorted(unknown))}")
    if args.check:
        return 0 if report_environment(root, reporter) else 1

    runtime, detail = detect_runtime()
    reporter.head(f"Smemo vorbereiten (preinstall {PREINSTALL_VERSION}): {root}")
    reporter.info(f"Skript: {Path(__file__).resolve()}")
    if runtime:
        reporter.info(f"Container-Laufzeit: {runtime} ({detail})")
    if "env" not in skip:
        ensure_env(root, reporter)
    if "dirs" not in skip:
        ensure_dirs(root, reporter)
    if "client" not in skip:
        ensure_client(
            root,
            reporter,
            extras=args.client_extras,
            index_url=args.pip_index,
            python_override=args.python,
        )
    if "models" not in skip:
        fetch_speaker_models(root, reporter)
    if "whisper" not in skip:
        fetch_whisper(root, reporter)
    if args.with_backend and "backend" not in skip:
        ensure_backend(root, reporter, index_url=args.pip_index, python_override=args.python)
    if args.with_docker and "docker" not in skip:
        build_images(root, reporter, runtime)
    if args.with_llm and "llm" not in skip:
        pull_llm(root, reporter, runtime)
    if "start" not in skip:
        start_backend(root, reporter, runtime)

    reporter.head("Ergebnis")
    if reporter.failures:
        # Wichtig: hier NICHT reporter.fail() nutzen – das würde die Liste
        # verlängern, über die gerade iteriert wird (Endlosschleife).
        for message in list(reporter.failures):
            reporter.info(f"[xx]   {message}")
        reporter.info("Einzelne Schritte lassen sich wiederholen: --skip …")
        return 1
    reporter.ok(
        "Alles vorbereitet"
        + (" (Trockenlauf – nichts geändert)" if reporter.dry_run else "")
    )
    reporter.info(f"Backend:          http://127.0.0.1:{env_port(root)}")
    reporter.info("Launcher:         ./smemo.sh   (Windows: smemo.cmd)")
    if os.name == "nt":
        reporter.info("Aufnahme-Fenster: .venv-client\\Scripts\\python.exe -m smemo_client gui")
    else:
        reporter.info("Aufnahme-Fenster: .venv-client/bin/python -m smemo_client gui")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
