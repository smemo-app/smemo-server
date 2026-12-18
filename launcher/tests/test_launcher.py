"""Tests für den Launcher (ohne GUI, Docker oder Netzwerk)."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher import actions as actions_module  # noqa: E402
from launcher import docker_access  # noqa: E402
from launcher.actions import CheckResult, LauncherActions  # noqa: E402
from launcher.commands import CommandResult  # noqa: E402
from launcher.config import (  # noqa: E402
    base_url,
    ensure_env,
    read_env,
    update_env,
    write_env,
)


class FakeRunner:
    """Sammelt Befehle und liefert feste Rückgabecodes (und optional Ausgabe)."""

    def __init__(
        self,
        codes: dict[str, int] | None = None,
        outputs: dict[str, list[str]] | None = None,
    ) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.codes = codes or {}
        self.outputs = outputs or {}

    def run(self, command, **kwargs) -> CommandResult:
        argv = tuple(str(part) for part in command)
        self.calls.append(argv)
        return CommandResult(
            argv,
            self.codes.get(argv[0], 0),
            list(self.outputs.get(argv[0], [])),
        )

    def has(self, *parts: str) -> bool:
        return any(all(part in " ".join(call) for part in parts) for call in self.calls)


class FakeProcess:
    pid = 4242


def make_actions(
    tmp_path: Path,
    *,
    runner: FakeRunner | None = None,
    capture=None,
    health=None,
    popen=None,
    browser=None,
    on_output=None,
) -> LauncherActions:
    return LauncherActions(
        root=tmp_path,
        runner=runner or FakeRunner(),
        capture=capture or (lambda command, **kwargs: CommandResult(tuple(command), 0, [])),
        health=health or (lambda url: (True, "ok")),
        popen=popen or (lambda command, **kwargs: FakeProcess()),
        browser=browser or (lambda url: url),
        sleep=lambda seconds: None,
        on_output=on_output,
    )


def capture_with(codes: dict[tuple[str, ...], int], *, default: int = 0):
    """``capture``-Stub, der je Befehl einen Rückgabecode liefert."""

    def capture(command, **kwargs) -> CommandResult:
        argv = tuple(str(part) for part in command)
        return CommandResult(argv, codes.get(argv, default), [])

    return capture


def capture_text(
    outputs: dict[tuple[str, ...], tuple[int, list[str]]],
    *,
    default: tuple[int, list[str]] = (0, []),
):
    """``capture``-Stub mit Ausgabe (z. B. für „permission denied")."""

    def capture(command, **kwargs) -> CommandResult:
        argv = tuple(str(part) for part in command)
        code, lines = outputs.get(argv, default)
        return CommandResult(argv, code, list(lines))

    return capture


# -- config ------------------------------------------------------------------
def test_env_roundtrip_and_base_url(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    write_env({"SMEMO_PORT": "9090", "SMEMO_LAN_BIND": "0.0.0.0"}, path)
    assert read_env(path) == {"SMEMO_PORT": "9090", "SMEMO_LAN_BIND": "0.0.0.0"}
    assert base_url({"SMEMO_PORT": "9090"}) == "http://127.0.0.1:9090"
    assert base_url({}) == "http://127.0.0.1:8080"


def test_read_env_ignores_comments_and_quotes(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("# Kommentar\nSMEMO_PORT=8081\n\nSMEMO_PUBLIC_HOST='x'\n", encoding="utf-8")
    assert read_env(path) == {"SMEMO_PORT": "8081", "SMEMO_PUBLIC_HOST": "x"}


def test_ensure_env_creates_file(tmp_path: Path) -> None:
    example = tmp_path / ".env.example"
    example.write_text("SMEMO_PORT=9091\nSMEMO_ADMIN_INITIAL_PASSWORD=\n", encoding="utf-8")
    target = tmp_path / ".env"

    settings, messages = ensure_env(target, example)
    assert target.is_file()
    assert settings["SMEMO_PORT"] == "9091"
    assert target.read_text(encoding="utf-8") == example.read_text(encoding="utf-8")
    assert any("erstellt" in message for message in messages)

    again, _ = ensure_env(target, example)
    assert again["SMEMO_PORT"] == "9091"


def test_update_env_keeps_comments_and_order(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text(
        "# Kopf\nSMEMO_PORT=8080\n\n# Host\nSMEMO_PUBLIC_HOST=abc\n", encoding="utf-8"
    )
    update_env({"SMEMO_PORT": "9090", "SMEMO_LAN_BIND": "0.0.0.0"}, path)
    text = path.read_text(encoding="utf-8")
    assert text.startswith("# Kopf\n")
    assert "# Host" in text
    assert "SMEMO_PORT=9090" in text
    assert (
        text.index("SMEMO_PORT")
        < text.index("SMEMO_PUBLIC_HOST")
        < text.index("SMEMO_LAN_BIND")
    )
    assert read_env(path)["SMEMO_LAN_BIND"] == "0.0.0.0"


def test_update_env_writes_backup_only_on_change(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("SMEMO_PORT=8080\n", encoding="utf-8")
    update_env({"SMEMO_PORT": "9090"}, path)
    backup = tmp_path / ".env.bak"
    assert backup.is_file()
    assert "SMEMO_PORT=8080" in backup.read_text(encoding="utf-8")
    assert not (tmp_path / ".env.tmp").exists()

    # Unveränderte Werte erzeugen kein neues Backup.
    backup.write_text("marker\n", encoding="utf-8")
    update_env({"SMEMO_PORT": "9090"}, path)
    assert backup.read_text(encoding="utf-8") == "marker\n"


def test_update_env_creates_file_without_backup(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    update_env({"SMEMO_PORT": "8080"}, path)
    assert read_env(path) == {"SMEMO_PORT": "8080"}
    assert not (tmp_path / ".env.bak").exists()
    assert not (tmp_path / ".env.tmp").exists()


# -- requirements ------------------------------------------------------------
def test_check_result_symbol() -> None:
    assert CheckResult("x", True).symbol == "✓"
    assert CheckResult("x", False).symbol == "✗"
    assert CheckResult("x", False, optional=True).symbol == "–"


def test_requirements_flags_missing_docker(tmp_path: Path) -> None:
    failing = lambda command, **kwargs: CommandResult(tuple(command), 1, [])  # noqa: E731
    actions = make_actions(tmp_path, capture=failing)
    checks = {check.name: check for check in actions.requirements()}
    assert {"Docker (CLI)", "Docker-Dienst", "docker compose", ".env"} <= set(checks)
    assert checks["Docker (CLI)"].ok is False
    assert checks["Docker-Dienst"].ok is False
    assert checks["Sprecher-Modelle"].ok is False


# -- Starten -----------------------------------------------------------------
def test_start_backend_runs_compose_and_creates_env(tmp_path: Path) -> None:
    runner = FakeRunner()
    actions = make_actions(tmp_path, runner=runner)
    assert actions.start_backend() is True
    assert runner.has("docker", "compose", "up", "-d")
    assert (tmp_path / ".env").is_file()


def test_start_backend_adds_build_flag(tmp_path: Path) -> None:
    runner = FakeRunner()
    actions = make_actions(tmp_path, runner=runner)
    assert actions.start_backend(rebuild=True) is True
    assert runner.has("docker", "compose", "up", "-d", "--build")


def test_start_backend_stops_when_docker_missing(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(actions_module, "WINDOWS", False)
    runner = FakeRunner()
    failing = lambda command, **kwargs: CommandResult(tuple(command), 1, [])  # noqa: E731
    actions = make_actions(tmp_path, runner=runner, capture=failing)
    assert actions.start_backend() is False
    assert not runner.has("docker", "compose", "up")


def test_docker_problem_reports_missing_cli(tmp_path: Path) -> None:
    actions = make_actions(tmp_path, capture=capture_with({}, default=1))
    problem = actions.docker_problem()
    assert problem is not None
    assert "nicht installiert" in problem


def test_docker_problem_reports_stopped_daemon(tmp_path: Path) -> None:
    actions = make_actions(tmp_path, capture=capture_with({("docker", "info"): 1}))
    problem = actions.docker_problem()
    assert problem is not None
    assert "läuft nicht" in problem


def test_docker_problem_is_none_when_ready(tmp_path: Path) -> None:
    assert make_actions(tmp_path).docker_problem() is None


# -- Docker-Socket ohne Zugriff (Gruppe "docker" noch nicht aktiv) ------------
SOCKET_DENIED = [
    "permission denied while trying to connect to the Docker daemon socket at "
    "unix:///var/run/docker.sock: Get \"http://%2Fvar%2Frun%2Fdocker.sock/v1.45/info\": "
    "dial unix /var/run/docker.sock: connect: permission denied"
]


def test_docker_problem_detects_missing_group(tmp_path: Path, monkeypatch) -> None:
    """Daemon läuft, aber ohne Socket-Zugriff – darf nicht 'läuft nicht' heißen."""
    no_docker_access(monkeypatch)
    actions = make_actions(
        tmp_path, capture=capture_text({("docker", "info"): (1, SOCKET_DENIED)})
    )
    problem = actions.docker_problem()
    assert problem is not None
    assert "usermod -aG docker" in problem
    assert "läuft nicht" not in problem


def test_start_docker_explains_group_problem(tmp_path: Path, monkeypatch) -> None:
    no_docker_access(monkeypatch)
    lines: list[str] = []
    actions = make_actions(
        tmp_path,
        capture=capture_text({("docker", "info"): (1, SOCKET_DENIED)}),
        on_output=lines.append,
    )
    assert actions.start_docker() is False
    assert any("usermod -aG docker" in line for line in lines)
    assert not any("systemctl start docker" in line for line in lines)


def test_requirements_marks_socket_permission(tmp_path: Path, monkeypatch) -> None:
    no_docker_access(monkeypatch)
    actions = make_actions(
        tmp_path, capture=capture_text({("docker", "info"): (1, SOCKET_DENIED)})
    )
    checks = {check.name: check for check in actions.requirements()}
    assert checks["Docker-Dienst"].ok is False
    assert "kein Zugriff" in checks["Docker-Dienst"].detail
    assert "usermod" in checks["Docker-Dienst"].hint


def test_status_contains_docker_problem(tmp_path: Path) -> None:
    actions = make_actions(tmp_path, capture=capture_with({("docker", "info"): 1}))
    status = actions.status()
    assert status["docker"] is False
    assert "läuft nicht" in str(status["docker_problem"])


def test_start_backend_explains_when_docker_cannot_start(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(actions_module, "WINDOWS", False)
    lines: list[str] = []
    runner = FakeRunner()
    actions = make_actions(
        tmp_path,
        runner=runner,
        capture=capture_with({}, default=1),
        on_output=lines.append,
    )
    assert actions.start_backend() is False
    assert any("weil Docker nicht gestartet werden kann" in line for line in lines)
    assert not runner.has("docker", "compose", "up")


def test_stop_backend_runs_compose_down(tmp_path: Path) -> None:
    runner = FakeRunner()
    actions = make_actions(tmp_path, runner=runner)
    assert actions.stop_backend() is True
    assert runner.has("docker", "compose", "down")


def test_wait_for_health_gives_up(tmp_path: Path) -> None:
    actions = make_actions(tmp_path, health=lambda url: (False, "offline"))
    assert actions.wait_for_health(timeout=0.01, interval=0) is False


# -- Client / Aufnahme -------------------------------------------------------
def test_ensure_client_installs_package(tmp_path: Path, monkeypatch) -> None:
    python = tmp_path / "venv" / "python.exe"
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    monkeypatch.setattr(actions_module, "venv_python", lambda: python)
    runner = FakeRunner()
    actions = make_actions(tmp_path, runner=runner)
    assert actions.ensure_client() is True
    assert runner.has("pip", "install", "-e", str(tmp_path / "client"))


def test_start_recorder_uses_client_venv(tmp_path: Path, monkeypatch) -> None:
    python = tmp_path / "venv" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    monkeypatch.setattr(actions_module, "venv_python", lambda: python)
    monkeypatch.setattr(actions_module, "venv_pythonw", lambda: None)
    monkeypatch.setattr(actions_module, "WINDOWS", False)

    captured: dict = {}

    def fake_popen(command, **kwargs):
        captured["command"] = command
        captured["kwargs"] = kwargs
        return FakeProcess()

    actions = make_actions(tmp_path, popen=fake_popen)
    actions.start_recorder()

    assert captured["command"][-2:] == ["smemo_client", "gui"]
    assert captured["kwargs"]["env"]["SMEMO_API"] == actions.url
    assert captured["kwargs"]["env"]["SMEMO_ROOT"] == str(tmp_path)
    assert captured["kwargs"].get("start_new_session") is True


def test_start_recorder_without_client_raises(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(actions_module, "venv_python", lambda: tmp_path / "missing" / "python")
    actions = make_actions(tmp_path)
    # Ein auf dem Rechner installierter Client darf den Test nicht beeinflussen.
    monkeypatch.setattr(actions, "_installed_recorder", lambda: None)
    with pytest.raises(RuntimeError, match="Client-Umgebung fehlt"):
        actions.start_recorder()


def test_open_frontend_opens_browser(tmp_path: Path) -> None:
    opened: list[str] = []
    actions = make_actions(tmp_path, browser=opened.append)
    assert actions.open_frontend() == actions.url
    assert opened == [actions.url]


def test_install_runs_setup_steps(tmp_path: Path) -> None:
    runner = FakeRunner()
    actions = make_actions(tmp_path, runner=runner)
    assert actions.install(rebuild=False, with_client=False) is True
    assert runner.has("docker", "compose", "up", "-d")
    assert (tmp_path / ".env").is_file()


# -- Docker-Zugriff (Gruppe "docker" ohne Neuanmeldung) -----------------------
def docker_access_as(
    monkeypatch,
    kind: str,
    *,
    group: str = "docker",
) -> None:
    """Zugriff für den Test fest vorgeben (``docker-access.sh`` wird nicht befragt)."""
    access = docker_access.Access(kind, group)
    monkeypatch.setattr(
        actions_module.docker_access,
        "resolve",
        lambda probe, *, script=None, root=None: access,
    )


def no_docker_access(monkeypatch) -> None:
    """Kein Eintrag in der Gruppe und kein sudo – es bleibt beim klaren Hinweis."""
    monkeypatch.setattr(actions_module, "WINDOWS", False)
    docker_access_as(monkeypatch, docker_access.DENIED)
    monkeypatch.setattr(
        actions_module.docker_access, "member_of_group", lambda user=None: False
    )


def test_docker_uses_group_without_relogin(tmp_path: Path, monkeypatch) -> None:
    """Nach ``usermod -aG docker`` startet das Backend trotzdem (über ``sg``)."""
    monkeypatch.setattr(actions_module, "WINDOWS", False)
    docker_access_as(monkeypatch, docker_access.GROUP_ACCESS)
    lines: list[str] = []
    runner = FakeRunner()
    actions = make_actions(tmp_path, runner=runner, on_output=lines.append)

    assert actions.docker_problem() is None
    assert actions.docker("compose", "up", "-d") == [
        "sg",
        "docker",
        "-c",
        "docker compose up -d",
    ]
    assert actions.start_backend() is True
    assert ("sg", "docker", "-c", "docker compose up -d") in runner.calls
    assert any("ohne Abmelden" in line for line in lines)


def test_status_marks_socket_problem_as_fixable(tmp_path: Path, monkeypatch) -> None:
    """Ohne Zugriff nennt der Status den Einrichten-Weg (Button)."""
    monkeypatch.setattr(actions_module, "WINDOWS", False)
    docker_access_as(monkeypatch, docker_access.DENIED)
    status = make_actions(tmp_path).status()
    assert status["docker"] is False
    assert status["docker_fix"] is True
    assert "Docker-Zugriff einrichten" in str(status["docker_problem"])


def test_status_uses_group_without_complaining(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(actions_module, "WINDOWS", False)
    docker_access_as(monkeypatch, docker_access.GROUP_ACCESS)
    status = make_actions(tmp_path).status()
    assert status["docker"] is True
    assert status["docker_problem"] is None


def test_docker_stays_direct_without_group_entry(tmp_path: Path, monkeypatch) -> None:
    """Ohne Eintrag in der Gruppe bleibt der klare Hinweis (kein Wrapper)."""
    no_docker_access(monkeypatch)
    actions = make_actions(
        tmp_path, capture=capture_text({("docker", "info"): (1, SOCKET_DENIED)})
    )
    assert actions.docker("info") == ["docker", "info"]
    assert "usermod -aG docker" in (actions.docker_problem() or "")


def test_fix_docker_access_runs_the_script(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(actions_module, "WINDOWS", False)
    monkeypatch.setattr(actions_module.shutil, "which", lambda name: None)
    script = tmp_path / "scripts" / "docker-access.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    docker_access_as(monkeypatch, docker_access.DIRECT)
    runner = FakeRunner()
    actions = make_actions(tmp_path, runner=runner)
    assert actions.fix_docker_access() is True
    assert runner.calls[0] == ("bash", str(script), "fix")


def test_fix_docker_access_without_script_is_reported(tmp_path: Path) -> None:
    lines: list[str] = []
    actions = make_actions(tmp_path, on_output=lines.append)
    assert actions.fix_docker_access() is False
    assert any("Reparatur-Skript fehlt" in line for line in lines)


# -- gemeinsame Zugriffslogik (``launcher/docker_access.py``) -----------------
def test_parse_prefix_output() -> None:
    assert docker_access.parse("direct\n").kind == docker_access.DIRECT
    assert docker_access.parse("sg:docker\n") == docker_access.Access("sg", "docker")
    assert docker_access.parse("sudo") == docker_access.Access("sudo")
    assert docker_access.parse("denied") == docker_access.Access("denied")
    assert docker_access.parse("quatsch") is None
    assert docker_access.parse("") is None


def test_access_usable_and_explain() -> None:
    assert docker_access.Access("direct").usable
    assert docker_access.Access("sg", "docker").usable
    assert docker_access.Access("sudo").usable
    assert not docker_access.Access("denied").usable
    assert not docker_access.Access("stopped").usable
    assert "Gruppe" in docker_access.explain(docker_access.Access("sg", "docker"))


def test_permission_denied_markers() -> None:
    assert docker_access.permission_denied(
        "dial unix /var/run/docker.sock: connect: permission denied"
    )
    assert docker_access.permission_denied("Zugriff verweigert")
    assert not docker_access.permission_denied("Docker version 27.0.3, build abc")


def test_command_prefixes() -> None:
    group = docker_access.Access("sg", "docker")
    assert docker_access.command(["docker", "info"], group) == [
        "sg",
        "docker",
        "-c",
        "docker info",
    ]
    spaced = docker_access.command(["docker", "-c", "/tmp/a b"], group)
    assert spaced[3] == "docker -c '/tmp/a b'"
    sudo = docker_access.Access("sudo")
    assert docker_access.command(["docker", "info"], sudo) == [
        "sudo",
        "-n",
        "docker",
        "info",
    ]
    direct = docker_access.Access("direct")
    assert docker_access.command(["docker", "info"], direct) == ["docker", "info"]


def test_resolve_asks_the_script(tmp_path: Path) -> None:
    script = tmp_path / "scripts" / "docker-access.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/usr/bin/env bash\n", encoding="utf-8")

    def probe(command):
        # relativer Aufruf: POSIX-Shells verstehen "C:\…" nicht
        assert command[:2] == ["bash", "scripts/docker-access.sh"]
        return 0, "sg:docker\n"

    assert docker_access.resolve(probe, script=script, root=tmp_path) == (
        docker_access.Access("sg", "docker")
    )


def test_resolve_falls_back_when_script_is_unusable(
    tmp_path: Path, monkeypatch
) -> None:
    script = tmp_path / "scripts" / "docker-access.sh"
    script.parent.mkdir(parents=True)
    script.write_text("#!/usr/bin/env bash\n", encoding="utf-8")
    monkeypatch.setattr(docker_access, "group_gid", lambda: None)

    def probe(command):
        if command[0] == "bash":
            return 1, "kaputt\n"
        if command[1] == "--version":
            return 0, "Docker version 27.0.3"
        return 1, "permission denied while trying to connect to the Docker daemon"

    assert docker_access.resolve(probe, script=script) == docker_access.Access(
        "denied"
    )


# -- Backend-Start: Fortschritt und Abbruchgrund -----------------------------
def test_container_status_shows_only_smemo_lines(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(actions_module, "WINDOWS", False)
    docker_access_as(monkeypatch, docker_access.DIRECT)
    ps = [
        "NAME          IMAGE   STATUS",
        "smemo-api     local   Up 2 minutes (healthy)",
        "smemo-ollama  ollama  Up 3 minutes",
    ]
    actions = make_actions(
        tmp_path,
        capture=capture_text({("docker", "compose", "ps", "-a"): (0, ps)}),
    )
    status = actions.container_status()
    assert "smemo-api" in status and "smemo-ollama" in status
    assert "IMAGE" not in status


def test_containers_stopped_detects_exited(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(actions_module, "WINDOWS", False)
    docker_access_as(monkeypatch, docker_access.DIRECT)
    ps = ["smemo-api  local  Exited (1) 2 minutes ago"]
    actions = make_actions(
        tmp_path,
        capture=capture_text({("docker", "compose", "ps", "-a"): (0, ps)}),
    )
    assert actions._containers_stopped() is True


def test_containers_stopped_false_when_running(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(actions_module, "WINDOWS", False)
    docker_access_as(monkeypatch, docker_access.DIRECT)
    ps = ["smemo-api  local  Up 30 seconds (health: starting)"]
    actions = make_actions(
        tmp_path,
        capture=capture_text({("docker", "compose", "ps", "-a"): (0, ps)}),
    )
    assert actions._containers_stopped() is False


def test_wait_for_health_reports_status_and_container_logs(
    tmp_path: Path, monkeypatch
) -> None:
    """Kein stummes Warten: Status alle 10 s, bei beendetem Container sofort Log."""
    monkeypatch.setattr(actions_module, "WINDOWS", False)
    docker_access_as(monkeypatch, docker_access.DIRECT)
    lines: list[str] = []
    capture = capture_text(
        {
            ("docker", "compose", "ps", "-a"): (0, ["smemo-api  local  Exited (1)"]),
            ("docker", "compose", "logs", "--tail", "40", "api"): (
                0,
                ["api  | Traceback", "api  | Start fehlgeschlagen"],
            ),
        }
    )
    actions = make_actions(
        tmp_path,
        capture=capture,
        health=lambda url: (False, "URLError"),
        on_output=lines.append,
    )
    assert actions.wait_for_health(timeout=0.05, interval=0) is False
    assert any("Backend antwortet nicht" in line for line in lines)
    assert any("Container-Status" in line for line in lines)
    assert any("Start fehlgeschlagen" in line for line in lines)


def test_start_backend_failure_explains_access_problem(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(actions_module, "WINDOWS", False)
    docker_access_as(monkeypatch, docker_access.DIRECT)
    lines: list[str] = []
    runner = FakeRunner(
        codes={"docker": 1},
        outputs={"docker": ["permission denied while trying to connect to the Docker API"]},
    )
    actions = make_actions(
        tmp_path,
        runner=runner,
        capture=capture_text({("docker", "compose", "ps", "-a"): (0, ["smemo-api  local  Created"])}),
        on_output=lines.append,
    )
    assert actions.start_backend() is False
    assert any("konnte nicht gestartet werden" in line for line in lines)
    assert any("Docker-Socket" in line for line in lines)
    assert any("Container-Status" in line for line in lines)


def test_start_backend_reports_progress(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(actions_module, "WINDOWS", False)
    docker_access_as(monkeypatch, docker_access.DIRECT)
    lines: list[str] = []
    actions = make_actions(tmp_path, on_output=lines.append)
    assert actions.start_backend() is True
    assert any("Container gestartet" in line for line in lines)
    assert any("Backend bereit" in line for line in lines)

