"""Fachlogik des Launchers: Status prüfen, installieren, starten, stoppen."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import docker_access
from .commands import CommandRunner, OutputSink, run_capture
from .config import base_url, ensure_env, read_env
from .database import install_command, verify_command
from .paths import (
    WINDOWS,
    docker_desktop_path,
    platform_label,
    project_root,
    venv_python,
    venv_pythonw,
)
from .settings import config_path, ensure_config, load_config, read_value, save_config


@dataclass(slots=True)
class CheckResult:
    """Ergebnis einer Voraussetzungs-Prüfung."""

    name: str
    ok: bool
    detail: str = ""
    hint: str = ""
    optional: bool = False

    @property
    def symbol(self) -> str:
        if self.ok:
            return "✓"
        return "–" if self.optional else "✗"


class LauncherActions:
    """Alle Aktionen des Launchers (ohne Tkinter – dadurch testbar)."""

    def __init__(
        self,
        *,
        on_output: OutputSink | None = None,
        runner: CommandRunner | None = None,
        health: Callable[[str, str], tuple[bool, str]] | None = None,
        popen: Callable[..., Any] | None = None,
        browser: Callable[[str], Any] | None = None,
        sleep: Callable[[float], None] | None = None,
        capture: Callable[..., Any] | None = None,
        root: Path | None = None,
    ) -> None:
        self.root = Path(root) if root is not None else project_root()
        self.on_output = on_output or (lambda _line: None)
        self.runner = runner or CommandRunner(self.on_output)
        self._health = health or self._default_health
        self._popen = popen or subprocess.Popen
        self._browser = browser or webbrowser.open
        self._sleep = sleep or time.sleep
        self._capture = capture or run_capture
        self.recorder_process: Any | None = None
        # Einmal ermittelt: direct / sg / sudo / denied / stopped / none.
        self._docker_access: docker_access.Access | None = None
        self.refresh()

    # -- Zustand -------------------------------------------------------------
    def refresh(self) -> None:
        self.settings = read_env(self.root / ".env")
        self.url = base_url(self.settings)

    def environment(self) -> dict[str, str]:
        return {
            "platform": platform_label(),
            "python": f"{sys.version_info.major}.{sys.version_info.minor}",
            "root": str(self.root),
            "url": self.url,
            "install": "Startskripte + .env + Docker + Modelle",
        }

    # -- Docker-Zugriff (Linux: Gruppe "docker") ------------------------------
    def docker_state(self) -> docker_access.Access:
        """Wie Docker erreichbar ist – einmal ermittelt, über das Skript.

        Die Entscheidung trifft ``scripts/docker-access.sh`` (dieselbe Logik wie
        in ``pre-install.sh``/``preinstall.py``). Fehlt das Skript, wird dieselbe
        Regel in Python angewandt.
        """
        if self._docker_access is None:
            self._docker_access = self._detect_docker_access()
            if self._docker_access.kind == docker_access.GROUP_ACCESS:
                self.on_output(docker_access.pending_note())
            elif self._docker_access.kind == docker_access.SUDO:
                self.on_output("Docker wird über „sudo -n“ angesprochen.")
        return self._docker_access

    def docker(self, *args: str) -> list[str]:
        """Docker-Befehl mit dem Zugriff, der auf diesem Rechner funktioniert."""
        return docker_access.command(["docker", *args], self.docker_state())

    def _probe(self, command) -> tuple[int, str]:
        """Kurzer Testbefehl im Projektordner: ``(Rückgabecode, Ausgabe)``."""
        result = self._capture(command, cwd=self.root)
        return (0 if result.ok else 1), result.text

    def _detect_docker_access(self) -> docker_access.Access:
        if WINDOWS:
            # Windows/Docker Desktop: keine Gruppe, kein sg – nur der Daemon zählt.
            if not self._capture(["docker", "--version"]).ok:
                return docker_access.Access(docker_access.MISSING)
            if self._capture(["docker", "info"]).ok:
                return docker_access.Access(docker_access.DIRECT)
            return docker_access.Access(docker_access.STOPPED)
        return docker_access.resolve(
            self._probe, script=docker_access.script_path(self.root), root=self.root
        )

    def reset_docker_access(self) -> None:
        """Zugriff neu prüfen (nach dem Einrichten der Gruppe)."""
        self._docker_access = None

    def fix_docker_access(self) -> bool:
        """Gruppe einrichten und verifizieren (``docker-access.sh fix``).

        Braucht root-Rechte: im Terminal wird nach dem Passwort gefragt, unter
        Linux mit grafischer Sitzung übernimmt das ``pkexec``.
        """
        script = docker_access.script_path(self.root)
        if not script.is_file():
            self.on_output(f"Reparatur-Skript fehlt: {script}")
            return False
        command = ["bash", str(script), "fix"]
        if not WINDOWS and shutil.which("pkexec"):
            command = ["pkexec", *command]
        self.on_output(
            "Docker-Zugriff einrichten – ggf. wird jetzt das Administrator-Passwort "
            "verlangt …"
        )
        result = self.runner.run(command)
        self.reset_docker_access()
        if not result.ok:
            self.on_output(
                "Einrichtung nicht erfolgreich (Details oben). Alternative: "
                "sudo ./scripts/docker-access.sh fix"
            )
            return False
        self.on_output(docker_access.explain(self.docker_state()))
        return True

    # -- Erreichbarkeit ------------------------------------------------------
    def _default_health(self, url: str) -> tuple[bool, str]:
        request = urllib.request.Request(f"{url}/api/health")
        try:
            with urllib.request.urlopen(request, timeout=4) as response:  # noqa: S310 - lokal
                payload = json.load(response)
                status = str(payload.get("status") or "?")
                return status == "ok", status
        except (urllib.error.URLError, TimeoutError, ValueError, OSError) as exc:
            return False, str(exc)

    def health(self) -> tuple[bool, str]:
        return self._health(self.url)

    def docker_ready(self) -> bool:
        return self._capture(self.docker("info")).ok

    def docker_permission_denied(self) -> bool:
        """Kein Zugriff auf den Docker-Socket (Linux: Gruppe ``docker`` fehlt).

        ``docker info`` scheitert dann mit „permission denied", obwohl der Daemon
        läuft – genau das wurde vorher als „Docker läuft nicht" gemeldet.
        """
        return docker_access.permission_denied(self._capture(self.docker("info")).text)

    def compose_ready(self) -> bool:
        return self._capture(self.docker("compose", "version")).ok

    def docker_problem(self) -> str | None:
        """Grund, warum Docker nicht nutzbar ist (``None`` = alles bereit).

        Wird beim Start des Launchers und vor dem Backend-Start abgefragt, damit
        die Oberfläche klar sagen kann: „Backend kann nicht gestartet werden,
        weil Docker nicht gestartet werden kann.“ Dabei wird bewusst zwischen
        fehlender CLI, gestopptem Daemon, fehlender Gruppenmitgliedschaft und
        einem Socket unterschieden, der trotz Gruppe verweigert – sonst liest man
        „usermod“, obwohl die Gruppe längst eingetragen ist.
        """
        access = self.docker_state()
        if access.kind == docker_access.MISSING:
            return "Docker ist nicht installiert (Befehl „docker“ nicht gefunden)."
        if access.usable:
            if not self.compose_ready():
                return "docker compose fehlt (Compose-Plugin in Docker Desktop aktivieren)."
            return None
        if access.kind == docker_access.STOPPED:
            if WINDOWS and docker_desktop_path() is None:
                return "Docker Desktop wurde nicht gefunden bzw. Docker läuft nicht."
            return "Docker läuft nicht (Docker Desktop bzw. Docker-Dienst starten)."
        if WINDOWS:
            return (
                "Kein Zugriff auf die Docker-Pipe – Docker Desktop mit demselben "
                "Benutzer starten (nicht als Administrator)."
            )
        if not docker_access.member_of_group():
            return (
                "Docker läuft, aber dein Benutzer ist nicht in der Gruppe „docker“: "
                "„Docker-Zugriff einrichten“ im Launcher wählen (oder einmalig "
                "„sudo usermod -aG docker $USER“) – eine neue Anmeldung ist danach "
                "nicht nötig."
            )
        return (
            "Docker läuft, aber der Socket verweigert den Zugriff, obwohl die Gruppe "
            "eingetragen ist: „Docker-Zugriff einrichten“ im Launcher wählen "
            "(oder: sudo ./scripts/docker-access.sh fix)."
        )

    def client_ready(self) -> bool:
        return venv_python().is_file() or self._installed_recorder() is not None

    def status(self) -> dict[str, Any]:
        """Kompakter Status für die Kopfzeile (Netz + Docker)."""
        backend_ok, detail = self.health()
        access = self.docker_state()
        return {
            "backend": backend_ok,
            "detail": detail,
            "url": self.url,
            "docker": access.usable,
            "docker_access": access.kind,
            # Nur bei fehlendem Socket-Zugriff lohnt der Einrichten-Button.
            "docker_fix": access.kind == docker_access.DENIED and not WINDOWS,
            # Grund nur abfragen, wenn Docker nicht bereit ist (spart Aufrufe).
            "docker_problem": None if access.usable else self.docker_problem(),
            "client": self.client_ready(),
        }

    # -- Einstellungen (config.json) -----------------------------------------
    def settings_path(self) -> Path:
        return config_path(self.root)

    def ensure_settings(self) -> tuple[Path, bool]:
        """``config.json`` anlegen, falls sie fehlt (Defaults)."""
        path, created = ensure_config(self.root)
        if created:
            self.on_output(f"Einstellungen angelegt: {path}")
        return path, created

    def load_settings(self) -> dict[str, Any]:
        return load_config(self.root)

    def save_settings(self, values: dict[str, Any]) -> Path:
        path = save_config(values, self.root)
        self.on_output(f"Einstellungen gespeichert: {path}")
        return path

    def restart_backend(self) -> bool:
        """Backend neu starten, damit geänderte Einstellungen greifen."""
        self.on_output("Starte Backend neu (Einstellungen anwenden) …")
        ok = self.runner.run(self.docker("compose", "restart", "api")).ok
        if ok:
            self.wait_for_health()
        else:
            self.on_output("Neustart fehlgeschlagen.")
        return ok

    # -- Voraussetzungen -----------------------------------------------------
    def requirements(self) -> list[CheckResult]:
        """Prüft alle Voraussetzungen (Docker, .env, Client, Modelle)."""
        self.refresh()
        checks: list[CheckResult] = []

        docker_cli = self._capture(self.docker("--version"))
        checks.append(
            CheckResult(
                "Docker (CLI)",
                docker_cli.ok,
                (docker_cli.text.strip().splitlines() or [""])[-1],
                "Docker Desktop (Windows) bzw. docker.io (Linux) installieren.",
            )
        )
        daemon_ok = self.docker_ready()
        access = self.docker_state()
        if daemon_ok:
            daemon_hint = ""
            daemon_detail = (
                "läuft"
                if access.kind == docker_access.DIRECT
                else docker_access.explain(access).split(": ", 1)[-1]
            )
        elif access.kind == docker_access.MISSING:
            daemon_detail = "docker fehlt"
            daemon_hint = "Docker installieren: ./scripts/pre-install.sh"
        elif access.kind == docker_access.STOPPED:
            daemon_detail = "nicht erreichbar"
            daemon_hint = (
                "Docker Desktop starten" if WINDOWS else "sudo systemctl start docker"
            )
        elif WINDOWS or docker_access.member_of_group():
            daemon_detail = "Socket-Zugriff verweigert"
            daemon_hint = (
                "„Docker-Zugriff einrichten“ im Launcher bzw. "
                "sudo ./scripts/docker-access.sh fix"
            )
        else:
            daemon_detail = "kein Zugriff auf den Socket"
            daemon_hint = (
                "„Docker-Zugriff einrichten“ im Launcher bzw. "
                "sudo usermod -aG docker $USER"
            )
        checks.append(
            CheckResult("Docker-Dienst", daemon_ok, daemon_detail, daemon_hint)
        )
        checks.append(
            CheckResult(
                "docker compose",
                self.compose_ready(),
                "",
                "Compose-Plugin installieren (in Docker Desktop enthalten).",
            )
        )

        env_file = self.root / ".env"
        has_env = env_file.is_file()
        checks.append(
            CheckResult(
                ".env",
                has_env,
                "vorhanden" if has_env else ".env fehlt",
                "Wird beim Installieren automatisch erzeugt.",
            )
        )

        python = venv_python()
        checks.append(
            CheckResult(
                "Client-Umgebung",
                python.is_file(),
                str(python),
                "„Fehlendes installieren“ legt .venv-client an.",
            )
        )
        if python.is_file():
            client = self._capture(
                [str(python), "-c", "import smemo_client; print(smemo_client.__version__)"]
            )
            checks.append(
                CheckResult(
                    "Aufnahme-Client",
                    client.ok,
                    (client.text.strip().splitlines() or [""])[-1] if client.ok else "",
                    "pip install -e client im .venv-client.",
                )
            )
            ui = self._capture([str(python), "-c", "import sv_ttk"])
            checks.append(
                CheckResult(
                    "Modernes Fenster-Design",
                    ui.ok,
                    "sv-ttk" if ui.ok else "fehlt",
                    "Optional: pip install sv-ttk.",
                    optional=True,
                )
            )
            if WINDOWS:
                apps = self._capture([str(python), "-c", "import proctap"])
                checks.append(
                    CheckResult(
                        "Programm-Audio (proc-tap)",
                        apps.ok,
                        "verfügbar" if apps.ok else "fehlt",
                        "Optional: pip install proc-tap.",
                        optional=True,
                    )
                )

        model_root = self.root / "models"
        segmentation = list((model_root / "sherpa" / "segmentation").glob("*.onnx"))
        embedding = list((model_root / "sherpa" / "embedding").glob("*.onnx"))
        checks.append(
            CheckResult(
                "Sprecher-Modelle",
                bool(segmentation and embedding),
                f"{len(segmentation)} Segmentierung, {len(embedding)} Embedding",
                "scripts/fetch_models.py lädt sie (ca. 35 MB).",
            )
        )

        whisper = str(read_value(load_config(self.root), "whisper_model") or "small")
        whisper_root = model_root / "whisper"
        has_whisper = whisper_root.is_dir() and any(whisper_root.glob(f"*{whisper}*"))
        checks.append(
            CheckResult(
                f"Whisper-Modell ({whisper})",
                has_whisper,
                "vorhanden" if has_whisper else "wird beim ersten Transkript geladen",
                "Das Backend lädt es beim ersten Lauf automatisch.",
                optional=True,
            )
        )
        return checks

    # -- Docker & Warten -----------------------------------------------------
    def start_docker(self) -> bool:
        """Docker starten (Windows: Docker Desktop; Linux: Hinweis)."""
        if self.docker_ready():
            return True
        if not WINDOWS:
            access = self.docker_state()
            if access.kind == docker_access.DENIED:
                self.on_output(
                    "Docker läuft, aber ohne Socket-Zugriff: „Docker-Zugriff einrichten“ "
                    "im Launcher wählen – oder einmalig sudo usermod -aG docker $USER "
                    "(eine neue Anmeldung ist danach nicht nötig)."
                )
                return False
            self.on_output("Docker läuft nicht. Starten mit: sudo systemctl start docker")
            return False
        desktop = docker_desktop_path()
        if desktop is None:
            self.on_output("Docker Desktop wurde nicht gefunden (Standardpfad).")
            return False
        self.on_output("Starte Docker Desktop …")
        try:
            os.startfile(str(desktop))  # type: ignore[attr-defined]
        except OSError:
            self._popen([str(desktop)])
        for _ in range(60):
            self._sleep(5)
            if self.docker_ready():
                self.on_output("Docker ist bereit.")
                return True
        self.on_output("Docker wurde nicht rechtzeitig bereit.")
        return False

    def wait_for_health(self, timeout: float = 180.0, interval: float = 2.0) -> bool:
        """Warten, bis das Backend antwortet – mit Fortschritt und Abbruchgrund.

        Ohne Zwischenmeldungen sah ein Start wie „passiert nichts“ aus: Der
        Launcher wartete bis zu fünf Minuten. Jetzt wird alle 10 s der Zustand
        gemeldet, und ist der API-Container beendet, kommen sofort dessen letzte
        Logzeilen statt eines endlosen Wartens.
        """
        self.on_output(f"Warte auf Backend ({self.url}) …")
        deadline = time.monotonic() + max(1.0, timeout)
        started = time.monotonic()
        detail = ""
        reported = 0.0
        while time.monotonic() < deadline:
            ok, detail = self.health()
            if ok:
                self.on_output(f"Backend bereit: {self.url}")
                return True
            elapsed = time.monotonic() - started
            if elapsed - reported >= 10:
                reported = elapsed
                self.on_output(f"… noch nicht bereit ({int(elapsed)} s): {detail}")
                status = self.container_status()
                if status:
                    self.on_output("  " + status.replace(chr(10), " / "))
                if self._containers_stopped():
                    self.on_output(
                        "Der API-Container ist beendet – das Backend kann so nicht "
                        "antworten. Protokoll:"
                    )
                    self._report_containers(logs=True)
                    return False
            self._sleep(interval)
        self.on_output(f"Backend antwortet nicht ({detail}).")
        self._report_containers(logs=True)
        return False

    # -- Container-Zustand (Diagnose beim Start) -----------------------------
    def container_status(self) -> str:
        """Einzeiler zum Zustand der Container (``docker compose ps -a``)."""
        result = self._capture(self.docker("compose", "ps", "-a"), timeout=25)
        if not result.ok:
            return ""
        lines = [line.strip() for line in result.text.splitlines() if line.strip()]
        # Kopfzeile und Trennlinien weglassen, nur Datenzeilen zeigen.
        data = [line for line in lines if "smemo" in line.lower()]
        return " | ".join(data) if data else ""

    def _containers_stopped(self) -> bool:
        """Ist der API-Container beendet oder in einer Neustart-Schleife?"""
        text = self.container_status().lower()
        if not text:
            return False
        return "exited" in text or "dead" in text or "restarting" in text

    def _report_containers(self, *, logs: bool = False) -> None:
        """Container-Status (und optional das API-Log) ins Protokoll schreiben."""
        status = self.container_status()
        if status:
            self.on_output("Container-Status:")
            for part in status.split(" | "):
                self.on_output("  " + part)
        if logs:
            result = self._capture(
                self.docker("compose", "logs", "--tail", "40", "api"), timeout=40
            )
            lines = [line for line in result.text.splitlines() if line.strip()]
            if lines:
                self.on_output("Protokoll des API-Containers (letzte Zeilen):")
                for line in lines[-40:]:
                    self.on_output("  " + line)

    # -- Client-Umgebung -----------------------------------------------------
    def _client_source(self) -> Path:
        """Quelle des Aufnahme-Client-Pakets (``client/``).

        Der Client liegt in einem eigenen Repository (``smemo-client``). Im
        kombinierten Checkout (alle vier Repos nebeneinander) wird er über den
        Schwesterordner gefunden; ``SMEMO_CLIENT_SOURCE`` überschreibt das.
        """
        candidates: list[Path] = []
        override = os.environ.get("SMEMO_CLIENT_SOURCE", "").strip()
        if override:
            candidates.append(Path(override))
        candidates.append(self.root / "client")
        candidates.append(self.root.parent / "smemo-client" / "client")
        for candidate in candidates:
            if (candidate / "pyproject.toml").is_file():
                return candidate
        return self.root / "client"

    def _installed_recorder(self) -> Path | None:
        """Pfad zum separat installierten Aufnahme-Programm (``smemo-recorder``)."""
        found = shutil.which("smemo-recorder")
        if found:
            return Path(found)
        candidates: list[Path] = []
        local = os.environ.get("LOCALAPPDATA")
        if local:
            candidates.append(
                Path(local) / "SmemoRecorder" / ".venv" / "Scripts" / "smemo-recorder.exe"
            )
        home = Path.home()
        candidates.append(
            home / ".local" / "share" / "SmemoRecorder" / "venv" / "bin" / "smemo-recorder"
        )
        candidates.append(home / ".local" / "bin" / "smemo-recorder")
        for candidate in candidates:
            if candidate.is_file():
                return candidate
        return None

    def ensure_client(self, *, with_apps: bool = True) -> bool:
        python = venv_python()
        if not python.is_file():
            venv_dir = python.parent.parent
            self.on_output(f"Lege {venv_dir.name} an (einmalig) …")
            result = self.runner.run([sys.executable, "-m", "venv", str(venv_dir)])
            if not result.ok or not python.is_file():
                self.on_output("Virtuelle Umgebung konnte nicht angelegt werden.")
                return False
        self.runner.run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--quiet",
                "--upgrade",
                "pip",
            ]
        )
        result = self.runner.run(
            [
                str(python),
                "-m",
                "pip",
                "install",
                "--disable-pip-version-check",
                "--quiet",
                "-e",
                str(self._client_source()),
            ]
        )
        if not result.ok:
            self.on_output("Client-Installation fehlgeschlagen.")
            return False
        if with_apps and WINDOWS:
            apps = self.runner.run(
                [
                    str(python),
                    "-m",
                    "pip",
                    "install",
                    "--disable-pip-version-check",
                    "--quiet",
                    "proc-tap",
                ]
            )
            if not apps.ok:
                self.on_output(
                    "Hinweis: Programm-Audio (proc-tap) fehlt – die App-Auswahl bleibt aus."
                )
        return True

    # -- Datenbank-Treiber ---------------------------------------------------
    def backend_python(self) -> Path:
        """Python der Backend-Umgebung (``.venv``) – dort gehört der DB-Treiber hin."""
        for candidate in (
            self.root / ".venv" / "Scripts" / "python.exe",
            self.root / ".venv" / "bin" / "python",
        ):
            if candidate.is_file():
                return candidate
        return Path(sys.executable)

    def install_database_driver(self, engine: str, *, target: str = "backend") -> bool:
        """DB-Treiber per ``pip`` installieren (Ausgabe im Launcher-Protokoll).

        ``target="backend"`` nutzt die Backend-Umgebung (``.venv``), ``"this"``
        das laufende Python (nur für den Verbindungstest im Assistenten).
        """
        python = self.backend_python() if target == "backend" else Path(sys.executable)
        try:
            command = install_command(python, engine)
            verify = verify_command(python, engine)
        except ValueError as exc:
            self.on_output(str(exc))
            return False
        self.on_output(f"Installiere Datenbank-Treiber für {engine} in {python} …")
        try:
            has_pip = self.runner.run([str(python), "-m", "pip", "--version"]).ok
        except Exception:  # noqa: BLE001 - fehlendes pip wird unten nachgeholt
            has_pip = False
        if not has_pip:
            self.on_output("pip fehlt in dieser Umgebung – versuche ensurepip …")
            self.runner.run([str(python), "-m", "ensurepip", "--upgrade"])
        if not self.runner.run(command).ok:
            self.on_output("Installation fehlgeschlagen. Manuell: " + " ".join(command))
            return False
        try:
            verified = self.runner.run(verify).ok
        except Exception:  # noqa: BLE001 - Prüfung ist optional
            verified = False
        self.on_output(
            "Treiber installiert und importierbar."
            if verified
            else "pip meldet Erfolg, der Import schlägt aber fehl – bitte Umgebung prüfen."
        )
        return verified

    # -- Installation --------------------------------------------------------
    def install(self, *, rebuild: bool = True, with_client: bool = True) -> bool:
        """Richtet alles ein: .env, Container, Modelle, Client-Umgebung."""
        self.on_output("== Einrichtung ==")
        _, messages = ensure_env(self.root / ".env")
        for message in messages:
            self.on_output("  " + message)
        self.refresh()

        if not WINDOWS and self.docker_state().kind == docker_access.DENIED:
            self.on_output(
                "Kein Zugriff auf den Docker-Socket – richte die Gruppe „docker“ ein …"
            )
            self.fix_docker_access()

        if not self.start_docker():
            problem = self.docker_problem() or "Docker ist nicht bereit."
            self.on_output(
                "Einrichtung abgebrochen: Backend kann nicht gestartet werden, "
                f"weil Docker nicht gestartet werden kann ({problem})."
            )
            return False
        problem = self.docker_problem()
        if problem is not None:
            self.on_output(
                "Einrichtung abgebrochen: Backend kann nicht gestartet werden, "
                f"weil Docker nicht gestartet werden kann ({problem})."
            )
            return False

        command = self.docker("compose", "up", "-d") + (["--build"] if rebuild else [])
        if not self.runner.run(command).ok:
            self.on_output("Container konnten nicht gestartet werden.")
            return False
        if not self.wait_for_health():
            return False

        model_root = self.root / "models"
        segmentation = list((model_root / "sherpa" / "segmentation").glob("*.onnx"))
        embedding = list((model_root / "sherpa" / "embedding").glob("*.onnx"))
        if segmentation and embedding:
            self.on_output("Sprecher-Modelle vorhanden.")
        else:
            self.on_output("Lade Sprecher-Modelle (einmalig, ca. 35 MB) …")
            fetch = self.runner.run([sys.executable, str(self.root / "scripts" / "fetch_models.py")])
            if not fetch.ok:
                self.on_output("Hinweis: Sprecher-Modelle fehlen – Trennung bleibt inaktiv.")

        model = str(read_value(load_config(self.root), "ollama_model") or "llama3.1:8b")
        self.on_output(f"Prüfe LLM-Modell ({model}) …")
        listing = self._capture(
            self.docker("compose", "exec", "-T", "ollama", "ollama", "list"), timeout=30
        )
        if listing.ok and model.split(":")[0] in listing.text:
            self.on_output("LLM-Modell vorhanden.")
        else:
            pull = self.runner.run(
                self.docker("compose", "exec", "-T", "ollama", "ollama", "pull", model)
            )
            if not pull.ok:
                self.on_output(
                    "Hinweis: LLM-Modell nicht geladen – KI-Auswertung später nachholbar."
                )

        if with_client and not self.ensure_client():
            return False
        self.on_output("Einrichtung abgeschlossen.")
        return True

    # -- Starten / Stoppen ---------------------------------------------------
    def start_backend(self, *, rebuild: bool = False, wait: bool = True) -> bool:
        self.refresh()
        env_file = self.root / ".env"
        if not env_file.is_file():
            _, messages = ensure_env(env_file)
            for message in messages:
                self.on_output("  " + message)
            self.refresh()
        self._ensure_docker_for_backend()
        problem = self.docker_problem()
        if problem is not None:
            self.on_output(
                "Backend kann nicht gestartet werden, weil Docker nicht "
                f"gestartet werden kann ({problem})."
            )
            return False
        command = self.docker("compose", "up", "-d") + (["--build"] if rebuild else [])
        result = self.runner.run(command)
        if not result.ok:
            self.on_output("Backend konnte nicht gestartet werden – Ausgabe oben.")
            self._docker_failure_hint("\n".join(result.output))
            self._report_containers(logs=True)
            return False
        self.on_output("Container gestartet – prüfe Erreichbarkeit …")
        if not wait:
            return True
        return self.wait_for_health()

    def _docker_failure_hint(self, text: str) -> None:
        """Typische Fehlerausgaben in einen konkreten nächsten Schritt übersetzen."""
        lowered = (text or "").lower()
        if "cannot open terminal" in lowered or "no tty" in lowered or "sg:" in lowered:
            self.on_output(
                "Hinweis: „sg“ braucht ein Terminal. Einmalig "
                "sudo ./scripts/docker-access.sh fix (richtet „sudo -n“ ein), danach "
                "den Launcher neu starten."
            )
            return
        if "permission denied" in lowered or "access is denied" in lowered:
            self.on_output(
                "Hinweis: kein Zugriff auf den Docker-Socket – Button „Docker-Zugriff "
                "einrichten“ verwenden (oder sudo ./scripts/docker-access.sh fix)."
            )
            return
        if "cannot connect" in lowered or "is the docker daemon running" in lowered:
            self.on_output(
                "Hinweis: der Docker-Daemon läuft nicht – Docker Desktop starten bzw. "
                "sudo systemctl start docker."
            )
            return
        if "no such file" in lowered and "docker-compose.yml" in lowered:
            self.on_output(f"Hinweis: docker-compose.yml fehlt in {self.root}.")

    def _ensure_docker_for_backend(self) -> None:
        """Docker bei Bedarf starten – nur wenn die CLI überhaupt vorhanden ist."""
        if self.docker_ready():
            return
        if not self._capture(self.docker("--version")).ok:
            return
        # Kein pauschales „läuft nicht": Zugriff (Gruppe) und Dienst unterscheiden.
        problem = self.docker_problem() or "Docker ist nicht bereit."
        self.on_output(f"Docker ist nicht bereit: {problem}")
        self.start_docker()

    def stop_backend(self) -> bool:
        self.on_output("Stoppe Container …")
        ok = self.runner.run(self.docker("compose", "down")).ok
        self.on_output("Container gestoppt." if ok else "Stoppen fehlgeschlagen.")
        return ok

    def open_frontend(self) -> str:
        self.refresh()
        self.on_output(f"Öffne {self.url} im Browser …")
        self._browser(self.url)
        return self.url

    def start_recorder(self) -> Any:
        """Aufnahme-Fenster (Client-GUI) in eigenem Prozess starten.

        Bevorzugt den in ``.venv-client`` installierten Client; fehlt der, wird
        das separat installierte Programm ``smemo-recorder`` (Repo
        ``smemo-client``, ``installer/``) gestartet.
        """
        python = venv_python()
        self.refresh()
        if python.is_file():
            executable = venv_pythonw() or python
            command = [str(executable), "-m", "smemo_client", "gui"]
        else:
            recorder = self._installed_recorder()
            if recorder is None:
                raise RuntimeError(
                    "Client-Umgebung fehlt – bitte zuerst den Smemo-Aufnahme-Client "
                    "installieren (Repo smemo-client, installer) oder „Fehlendes "
                    "installieren“ ausführen."
                )
            command = [str(recorder)]
        env = {**os.environ, "SMEMO_ROOT": str(self.root), "SMEMO_API": self.url}
        kwargs: dict[str, Any] = {"cwd": str(self.root), "env": env}
        if not WINDOWS:
            kwargs["start_new_session"] = True
        process = self._popen(command, **kwargs)
        self.recorder_process = process
        self.on_output(f"Aufnahme-Fenster gestartet (PID {getattr(process, 'pid', '?')}).")
        return process
