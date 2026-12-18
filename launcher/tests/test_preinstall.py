"""Tests für die Vorinstallation (``scripts/preinstall.py``).

Der Systemteil (apt/dnf/winget) lässt sich nicht testen – der projektlokale Teil
schon: ``.env``, Ordner, Client-Umgebung und das Laden der Sprecher-Modelle.
"""

from __future__ import annotations

import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPT = REPO_ROOT / "scripts" / "preinstall.py"

EXAMPLE = """\
# Testdatei
SMEMO_HOST=127.0.0.1
SMEMO_LOG_LEVEL=INFO
SMEMO_PORT=8080
"""


def load_module():
    spec = importlib.util.spec_from_file_location("smemo_preinstall", SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


preinstall = load_module()


@pytest.fixture()
def project(tmp_path: Path) -> Path:
    """Minimaler Projektordner."""
    (tmp_path / ".env.example").write_text(EXAMPLE, encoding="utf-8")
    (tmp_path / "client").mkdir()
    (tmp_path / "client" / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "requirements.txt").write_text("", encoding="utf-8")
    for name in ("fetch_models.py", "fetch_whisper.py"):
        (tmp_path / "scripts").mkdir(exist_ok=True)
        (tmp_path / "scripts" / name).write_text("", encoding="utf-8")
    return tmp_path


def test_env_is_created_with_secure_permissions(project: Path) -> None:
    reporter = preinstall.Reporter()
    preinstall.ensure_env(project, reporter)
    text = (project / ".env").read_text(encoding="utf-8")
    assert "SMEMO_PORT=8080" in text
    if os.name != "nt":
        assert (project / ".env").stat().st_mode & 0o777 == 0o600
    assert not reporter.failures


def test_env_is_not_overwritten_on_second_run(project: Path) -> None:
    preinstall.ensure_env(project, preinstall.Reporter())
    first = (project / ".env").read_text(encoding="utf-8")
    preinstall.ensure_env(project, preinstall.Reporter())
    assert (project / ".env").read_text(encoding="utf-8") == first


def test_env_adds_container_user_ids(project: Path, monkeypatch) -> None:
    """Container soll wie der Host-Benutzer schreiben (Bind-Mounts)."""
    monkeypatch.setattr(preinstall, "runtime_ids", lambda: ("1000", "1001"))
    preinstall.ensure_env(project, preinstall.Reporter())
    text = (project / ".env").read_text(encoding="utf-8")
    assert "SMEMO_RUN_UID=1000" in text
    assert "SMEMO_RUN_GID=1001" in text


def test_env_completes_ids_in_existing_file(project: Path, monkeypatch) -> None:
    """Bestehende .env (alt) bekommt die Zeilen ergänzt, andere Werte bleiben."""
    (project / ".env").write_text("SMEMO_LOG_LEVEL=INFO\nSMEMO_PORT=9000\n", encoding="utf-8")
    monkeypatch.setattr(preinstall, "runtime_ids", lambda: ("7", "8"))
    reporter = preinstall.Reporter()
    preinstall.ensure_env(project, reporter)
    text = (project / ".env").read_text(encoding="utf-8")
    assert "SMEMO_LOG_LEVEL=INFO" in text
    assert "SMEMO_RUN_UID=7" in text and "SMEMO_RUN_GID=8" in text
    assert not reporter.failures


def test_env_keeps_existing_ids(project: Path, monkeypatch) -> None:
    (project / ".env").write_text(
        "SMEMO_LOG_LEVEL=INFO\nSMEMO_RUN_UID=5\nSMEMO_RUN_GID=6\n", encoding="utf-8"
    )
    monkeypatch.setattr(preinstall, "runtime_ids", lambda: ("1000", "1001"))
    preinstall.ensure_env(project, preinstall.Reporter())
    text = (project / ".env").read_text(encoding="utf-8")
    assert "SMEMO_RUN_UID=5" in text and "SMEMO_RUN_GID=6" in text


def test_linux_wrapper_fixes_data_ownership() -> None:
    """Dateien aus alten Läufen (UID 10001) gehören danach dem Host-Benutzer."""
    text = (REPO_ROOT / "scripts" / "pre-install.sh").read_text(encoding="utf-8")
    assert "chown -R" in text
    assert 'OWNER_UID="$(id -u "$SUDO_USER"' in text
    assert "! -user" in text


def test_env_keeps_existing_file_unchanged(project: Path, monkeypatch) -> None:
    monkeypatch.setattr(preinstall, "runtime_ids", lambda: ("", ""))
    (project / ".env").write_text("SMEMO_PORT=9000\n", encoding="utf-8")
    reporter = preinstall.Reporter()
    preinstall.ensure_env(project, reporter)
    text = (project / ".env").read_text(encoding="utf-8")
    assert text == "SMEMO_PORT=9000\n"  # nichts ergänzt, nichts überschrieben
    assert not reporter.failures


def test_directories_are_created(project: Path) -> None:
    reporter = preinstall.Reporter()
    preinstall.ensure_dirs(project, reporter)
    for name in preinstall.DIRECTORIES:
        assert (project / name).is_dir(), name


def test_dry_run_changes_nothing(project: Path) -> None:
    reporter = preinstall.Reporter(dry_run=True)
    preinstall.ensure_env(project, reporter)
    preinstall.ensure_dirs(project, reporter)
    assert not (project / ".env").exists()
    assert not (project / "data").exists()


def test_client_install_uses_venv_and_extras(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    commands: list[list[str]] = []
    created: list[str] = []
    fake_python = project / ".venv-client" / "bin" / "python"
    monkeypatch.setattr(
        preinstall,
        "create_venv",
        lambda root, name, reporter, **kwargs: created.append(name) or fake_python,
    )

    def fake_run_pip(command, reporter, *, root, log_name):
        commands.append(list(command))
        return 0, ""

    monkeypatch.setattr(preinstall, "run_pip", fake_run_pip)
    monkeypatch.setattr(preinstall, "pip_available", lambda python: True)
    monkeypatch.setattr(
        preinstall, "venv_python_for", lambda reporter, override="": Path(sys.executable)
    )
    reporter = preinstall.Reporter()
    preinstall.ensure_client(project, reporter)
    assert not reporter.failures
    assert created == [".venv-client"]
    joined = [" ".join(command) for command in commands]
    assert any("client[mic,apps]" in text and "-e" in text for text in joined)


def test_speaker_models_and_whisper_are_fetched(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``fetch-model`` muss aus der Vorinstallation heraus laufen."""
    commands: list[list[str]] = []
    monkeypatch.setattr(
        preinstall, "run", lambda command, reporter, cwd=None: commands.append(list(command)) or 0
    )
    reporter = preinstall.Reporter()
    preinstall.fetch_speaker_models(project, reporter)
    preinstall.fetch_whisper(project, reporter)
    assert not reporter.failures
    assert any("fetch_models.py" in command[-1] for command in commands)
    assert any("fetch_whisper.py" in command[-1] for command in commands)


def test_missing_fetch_script_is_reported(project: Path) -> None:
    (project / "scripts" / "fetch_models.py").unlink()
    reporter = preinstall.Reporter()
    preinstall.fetch_speaker_models(project, reporter)
    assert reporter.failures


def test_main_runs_env_and_dirs_only(project: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preinstall, "run", lambda command, reporter, cwd=None: 0)
    monkeypatch.setattr(preinstall, "detect_runtime", lambda: ("", ""))
    code = preinstall.main(
        ["--root", str(project), "--skip", "client,models,whisper"]
    )
    assert code == 0
    assert (project / ".env").is_file()
    assert (project / "data").is_dir()


def test_unknown_skip_step_is_rejected(project: Path) -> None:
    with pytest.raises(SystemExit):
        preinstall.main(["--root", str(project), "--skip", "quatsch"])


def test_detect_runtime_without_container(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preinstall.shutil, "which", lambda name: None)
    assert preinstall.detect_runtime() == ("", "")


def test_venv_python_paths(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(preinstall.os, "name", "nt")
    assert preinstall.venv_python(tmp_path, ".venv-client").name == "python.exe"
    monkeypatch.setattr(preinstall.os, "name", "posix")
    assert preinstall.venv_python(tmp_path, ".venv-client").parent.name == "bin"


def test_linux_wrapper_installs_system_packages() -> None:
    wrapper = REPO_ROOT / "scripts" / "pre-install.sh"
    assert wrapper.is_file()
    raw = wrapper.read_bytes()
    assert raw.startswith(b"#!/usr/bin/env bash")
    assert b"\r\n" not in raw  # CRLF bricht bash ("syntax error near $'\\r'")
    assert not raw.startswith(b"\xef\xbb\xbf")  # BOM zerstört den Shebang
    text = raw.decode("utf-8")
    for needle in ("python3-venv", "python3-tk", "ffmpeg", "docker", "preinstall.py"):
        assert needle in text, needle


def test_windows_wrapper_uses_winget_and_core() -> None:
    wrapper = REPO_ROOT / "scripts" / "pre-install.ps1"
    assert wrapper.is_file()
    raw = wrapper.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")  # PowerShell 5.1 liest sonst ANSI
    text = raw.decode("utf-8-sig")
    for needle in ("winget", "Python.Python.3.12", "Docker.DockerDesktop", "preinstall.py"):
        assert needle in text, needle


# -- venv-Erzeugung (Debian-Falle: venv ja, ensurepip nein) -------------------
def test_create_venv_reports_ensurepip_problem(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stderr = (
        "Error: Command '['python3', '-Im', 'ensurepip']' returned non-zero exit status 1.\n"
        "The virtual environment was not created successfully because ensurepip is not "
        "available. On Debian/Ubuntu systems, you need to install the python3-venv package."
    )
    monkeypatch.setattr(
        preinstall.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr=stderr),
    )
    monkeypatch.setattr(preinstall, "venv_hint", lambda: "sudo apt install python3-venv")
    reporter = preinstall.Reporter()
    assert preinstall.create_venv(project, ".venv-client", reporter) is None
    assert reporter.failures, "Fehlschlag muss gemeldet werden"
    message = reporter.failures[0]
    assert ".venv-client konnte nicht angelegt werden" in message
    assert "ensurepip" in message  # Originalmeldung wird gezeigt


def test_create_venv_cleans_up_broken_directory(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = project / ".venv-client" / "lib"
    broken.mkdir(parents=True)
    monkeypatch.setattr(
        preinstall.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr="kaputt"),
    )
    reporter = preinstall.Reporter()
    assert preinstall.create_venv(project, ".venv-client", reporter) is None
    assert not broken.exists(), "abgebrochene Umgebung muss aufgeräumt werden"


def test_ensure_client_stops_without_environment(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preinstall, "create_venv", lambda root, name, reporter, **kwargs: None)
    monkeypatch.setattr(
        preinstall, "venv_python_for", lambda reporter, override="": Path(sys.executable)
    )
    commands: list[list[str]] = []
    monkeypatch.setattr(
        preinstall, "run", lambda command, reporter, cwd=None: commands.append(command) or 0
    )
    reporter = preinstall.Reporter()
    preinstall.ensure_client(project, reporter)
    assert commands == [], "ohne Umgebung darf pip nicht laufen"


def test_check_reports_broken_venv(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        preinstall,
        "probe_python",
        lambda exe: {"version": "3.12", "venv": "ok", "ensurepip": "ok", "tkinter": "ok"},
    )
    monkeypatch.setattr(preinstall, "venv_python_for", lambda reporter, override="": None)
    monkeypatch.setattr(preinstall, "detect_runtime", lambda: ("", ""))
    monkeypatch.setattr(preinstall.shutil, "which", lambda name: None)
    reporter = preinstall.Reporter()
    assert preinstall.report_environment(project, reporter) is False


def test_find_venv_python_skips_too_new(monkeypatch: pytest.MonkeyPatch) -> None:
    """Python 3.14 (kein venv möglich) → das Skript nimmt 3.12."""
    monkeypatch.setattr(
        preinstall, "candidate_pythons", lambda: ["/usr/bin/python3.14", "/usr/bin/python3.12"]
    )
    monkeypatch.setattr(
        preinstall,
        "python_version",
        lambda exe: (3, 14) if "3.14" in exe else (3, 12),
    )
    monkeypatch.setattr(
        preinstall,
        "can_create_venv",
        lambda exe: (False, "venv nicht möglich") if "3.14" in exe else (True, ""),
    )
    monkeypatch.setattr(preinstall, "has_ensurepip", lambda exe: True)
    reporter = preinstall.Reporter()
    assert preinstall.find_venv_python(reporter) == Path("/usr/bin/python3.12")
    assert not reporter.failures


def test_find_venv_python_accepts_without_pip(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Der Kernfall: venv geht nur ohne pip → Interpreter wird akzeptiert."""
    monkeypatch.setattr(preinstall, "candidate_pythons", lambda: ["/usr/bin/python3.14"])
    monkeypatch.setattr(preinstall, "python_version", lambda exe: (3, 14))
    monkeypatch.setattr(preinstall, "can_create_venv", lambda exe: (True, ""))
    monkeypatch.setattr(preinstall, "has_ensurepip", lambda exe: False)
    reporter = preinstall.Reporter()
    assert preinstall.find_venv_python(reporter) == Path("/usr/bin/python3.14")
    assert not reporter.failures
    assert "get-pip" in capsys.readouterr().out


def test_find_venv_python_falls_back_to_newer(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Wenn nur 3.14 funktioniert, wird gewarnt statt abzubrechen."""
    monkeypatch.setattr(preinstall, "candidate_pythons", lambda: ["/usr/bin/python3.14"])
    monkeypatch.setattr(preinstall, "python_version", lambda exe: (3, 14))
    monkeypatch.setattr(preinstall, "can_create_venv", lambda exe: (True, ""))
    monkeypatch.setattr(preinstall, "has_ensurepip", lambda exe: True)
    reporter = preinstall.Reporter()
    assert preinstall.find_venv_python(reporter) == Path("/usr/bin/python3.14")
    assert "neuer als" in capsys.readouterr().out


def test_find_venv_python_reports_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(preinstall, "candidate_pythons", lambda: ["/usr/bin/python3.12"])
    monkeypatch.setattr(preinstall, "python_version", lambda exe: (3, 12))
    monkeypatch.setattr(preinstall, "can_create_venv", lambda exe: (False, "venv nicht möglich"))
    monkeypatch.setattr(preinstall, "has_ensurepip", lambda exe: False)
    monkeypatch.setattr(preinstall, "venv_hint", lambda: "sudo apt install python3.12-venv")
    reporter = preinstall.Reporter()
    assert preinstall.find_venv_python(reporter) is None
    assert any("Kein Python" in item for item in reporter.failures)
    out = capsys.readouterr().out
    assert "venv nicht möglich" in out and "python3.12-venv" in out


# -- pip-Fehler verständlich melden ------------------------------------------
def test_pip_hint_matches_common_causes() -> None:
    assert "build-essential" in preinstall.pip_hint("error: command 'gcc' failed")
    assert "Proxy" in preinstall.pip_hint("HTTPSConnectionPool: Connection refused")
    assert "DNS" in preinstall.pip_hint("Temporary failure in name resolution")
    assert "Python 3.12" in preinstall.pip_hint("ERROR: No matching distribution found for numpy")
    assert "python3-venv" in preinstall.pip_hint(
        "/home/smemo/.venv-client/bin/python: No module named pip"
    )
    assert "Protokoll" in preinstall.pip_hint("irgendein anderer Fehler")


def test_create_venv_repairs_missing_pip(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Vorhandene Umgebung ohne pip (Debian-Altlast) → ensurepip zieht pip nach."""
    python = project / ".venv-client" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    monkeypatch.setattr(preinstall, "venv_python", lambda root, name: python)
    state = {"pip": False}
    monkeypatch.setattr(preinstall, "pip_available", lambda path: state["pip"])

    def fake_run_pip(command, reporter, *, root, log_name):
        assert "ensurepip" in command
        state["pip"] = True
        return 0, ""

    monkeypatch.setattr(preinstall, "run_pip", fake_run_pip)
    reporter = preinstall.Reporter()
    assert preinstall.create_venv(project, ".venv-client", reporter) == python
    assert not reporter.failures


def test_create_venv_fails_without_ensurepip(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ohne ensurepip und ohne get-pip bleibt keine Umgebung – klare Meldung."""
    python = project / ".venv-client" / "bin" / "python"
    python.parent.mkdir(parents=True)
    python.write_text("", encoding="utf-8")
    monkeypatch.setattr(preinstall, "venv_python", lambda root, name: python)
    monkeypatch.setattr(preinstall, "pip_available", lambda path: False)
    monkeypatch.setattr(
        preinstall,
        "run_pip",
        lambda command, reporter, *, root, log_name: (1, "No module named ensurepip"),
    )
    monkeypatch.setattr(
        preinstall,
        "install_pip_without_ensurepip",
        lambda python, reporter, *, root, log_name: False,
    )
    monkeypatch.setattr(preinstall, "venv_hint", lambda: "sudo apt install python3-venv")

    def fake_run(*args, **kwargs):
        python.parent.mkdir(parents=True, exist_ok=True)
        python.write_text("", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(preinstall.subprocess, "run", fake_run)
    reporter = preinstall.Reporter()
    assert preinstall.create_venv(project, ".venv-client", reporter) is None
    assert any("ohne pip" in item for item in reporter.failures)


def test_create_venv_uses_without_pip_and_getpip(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ohne ensurepip: Umgebung ohne pip anlegen, pip per get-pip nachziehen."""
    python = project / ".venv-client" / "bin" / "python"
    seen: list[list[str]] = []

    def fake_run(command, **kwargs):
        seen.append(list(command))
        if "--without-pip" in command:
            python.parent.mkdir(parents=True, exist_ok=True)
            python.write_text("", encoding="utf-8")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(preinstall.subprocess, "run", fake_run)
    monkeypatch.setattr(preinstall, "venv_python", lambda root, name: python)
    monkeypatch.setattr(preinstall, "pip_available", lambda path: path.is_file())
    monkeypatch.setattr(
        preinstall,
        "install_pip_without_ensurepip",
        lambda python, reporter, *, root, log_name: True,
    )
    reporter = preinstall.Reporter()
    result = preinstall.create_venv(project, ".venv-client", reporter)
    assert result == python
    assert not reporter.failures
    assert any("--without-pip" in command for command in seen)


def test_getpip_reports_download_failure(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Ohne Netz scheitert get-pip sauber (Warnung, kein Absturz)."""
    import urllib.request

    def broken(*args, **kwargs):
        raise OSError("kein Netz")

    monkeypatch.setattr(urllib.request, "urlopen", broken)
    reporter = preinstall.Reporter()
    assert (
        preinstall.install_pip_without_ensurepip(
            Path("python"), reporter, root=project, log_name="x.log"
        )
        is False
    )


def test_failure_summary_does_not_loop(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Regression: „Ergebnis" darf die Fehlerliste nicht endlos ausgeben."""
    monkeypatch.setattr(preinstall, "run", lambda command, reporter, cwd=None: 0)
    monkeypatch.setattr(preinstall, "detect_runtime", lambda: ("", ""))
    (project / "client" / "pyproject.toml").unlink()  # erzwingt einen Fehler
    code = preinstall.main(
        ["--root", str(project), "--skip", "env,dirs,models,whisper"]
    )
    assert code == 1
    out = capsys.readouterr().out
    assert out.count("Client-Quelle fehlt") <= 4  # nicht dutzendfach


class _Stream:
    """Iterierbarer Ersatz für ``Popen.stdout`` (mit ``close``)."""

    def __init__(self, lines: list[str]) -> None:
        self._iterator = iter([f"{line}\n" for line in lines])

    def __iter__(self) -> "_Stream":
        return self

    def __next__(self) -> str:
        return next(self._iterator)

    def close(self) -> None:
        return


class _FakePopen:
    def __init__(self, lines: list[str], code: int = 0) -> None:
        self.stdout = _Stream(lines)
        self._code = code

    def wait(self) -> int:
        return self._code

    def terminate(self) -> None:
        return


def test_pip_cause_prefers_error_over_hint() -> None:
    """Die pip-eigene 'hint:'-Zeile ist keine Ursache."""
    output = (
        "ERROR: Could not install packages due to an OSError: "
        "HTTPSConnectionPool(host='pypi.org', port=443): Read timed out.\n"
        "hint: This is probably a temporary issue with the remote server or the "
        "network connection. If this error persists, check the network configuration."
    )
    cause = preinstall.pip_cause(output)
    assert cause.startswith("ERROR:")
    assert "hint:" not in cause.lower()
    assert preinstall.is_network_error(output) is True


def test_is_network_error_classification() -> None:
    assert preinstall.is_network_error("ReadTimeoutError ... read timed out")
    assert preinstall.is_network_error("Temporary failure in name resolution")
    assert not preinstall.is_network_error(
        "ERROR: No matching distribution found for numpy"
    )
    assert not preinstall.is_network_error("error: command 'gcc' failed")


def test_install_retries_on_network_error(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls = {"count": 0}
    sleeps: list[int] = []
    monkeypatch.setattr(preinstall.time, "sleep", lambda seconds: sleeps.append(seconds))

    def fake_run_pip(command, reporter, *, root, log_name):
        calls["count"] += 1
        if calls["count"] == 1:
            return 1, "ReadTimeoutError: HTTPSConnectionPool(host='pypi.org'): read timed out"
        return 0, ""

    monkeypatch.setattr(preinstall, "run_pip", fake_run_pip)
    ok, _ = preinstall.install_package(
        Path("py"), "client[mic,apps]", preinstall.Reporter(), root=project, log_name="x.log"
    )
    assert ok is True
    assert calls["count"] == 2
    assert sleeps == [preinstall.PIP_RETRY_DELAY]


def test_install_does_not_retry_permanent_error(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Fehlendes Wheel o. Ä. wird nicht endlos wiederholt."""
    calls = {"count": 0}
    monkeypatch.setattr(preinstall.time, "sleep", lambda seconds: None)

    def fake_run_pip(command, reporter, *, root, log_name):
        calls["count"] += 1
        return 1, "ERROR: No matching distribution found for numpy"

    monkeypatch.setattr(preinstall, "run_pip", fake_run_pip)
    ok, output = preinstall.install_package(
        Path("py"), "client[mic,apps]", preinstall.Reporter(), root=project, log_name="x.log"
    )
    assert ok is False
    assert calls["count"] == 2  # editierbar + normal, aber kein Netz-Retry
    assert "No matching distribution" in output


def test_client_install_uses_network_tolerance(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """pip bekommt --timeout/--retries (langsame Verbindung)."""
    seen: list[list[str]] = []
    monkeypatch.setattr(
        preinstall, "venv_python_for", lambda reporter, override="": Path(sys.executable)
    )
    monkeypatch.setattr(
        preinstall, "create_venv", lambda root, name, reporter, **kwargs: project / "py"
    )
    monkeypatch.setattr(preinstall, "pip_available", lambda python: True)

    def fake_run_pip(command, reporter, *, root, log_name):
        seen.append(list(command))
        return 0, ""

    monkeypatch.setattr(preinstall, "run_pip", fake_run_pip)
    preinstall.ensure_client(project, preinstall.Reporter())
    installs = [command for command in seen if "client[mic,apps]" in " ".join(command)]
    assert installs
    assert "--timeout" in installs[-1] and "--retries" in installs[-1]


def test_run_pip_streams_output_and_logs_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """pip-Ausgabe erscheint live; bei Fehlern landet alles im Protokoll."""
    fake = _FakePopen(["Collecting numpy", "ERROR: kaputt"], code=1)
    monkeypatch.setattr(preinstall.subprocess, "Popen", lambda *a, **k: fake)
    reporter = preinstall.Reporter()
    code, output = preinstall.run_pip(
        ["pip"], reporter, root=tmp_path, log_name="pip-client.log"
    )
    assert code == 1
    assert "Collecting numpy" in capsys.readouterr().out  # live sichtbar
    assert "ERROR: kaputt" in output
    assert (tmp_path / "pip-client.log").read_text(encoding="utf-8") == (
        "Collecting numpy\nERROR: kaputt"
    )


def test_run_pip_hides_progress_bars(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake = _FakePopen(
        [
            "Collecting numpy",
            "  45%|####      | 7.2/16.0 MB\r",
            "Successfully installed numpy-2.3.0",
        ]
    )
    monkeypatch.setattr(preinstall.subprocess, "Popen", lambda *a, **k: fake)
    reporter = preinstall.Reporter()
    assert preinstall.run_pip(
        ["pip"], reporter, root=tmp_path, log_name="x.log"
    )[0] == 0
    out = capsys.readouterr().out
    assert "Collecting numpy" in out and "Successfully installed" in out
    assert "45%" not in out  # Fortschrittsbalken unterdrückt


def test_get_pip_runs_bootstrap(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Erfolgsfall: Download → pip installieren, mit Fortschrittsmeldungen."""
    _patch_urlopen(monkeypatch, _FakeResponse(b"#!/usr/bin/env python\n# get-pip\n"))
    commands: list[list[str]] = []

    def fake_run_pip(command, reporter, *, root, log_name):
        commands.append(list(command))
        return 0, ""

    monkeypatch.setattr(preinstall, "run_pip", fake_run_pip)
    monkeypatch.setattr(preinstall, "pip_available", lambda path: True)
    reporter = preinstall.Reporter()
    ok = preinstall.install_pip_without_ensurepip(
        Path("python"), reporter, root=project, log_name="x.log"
    )
    assert ok is True
    out = capsys.readouterr().out
    assert "lade get-pip.py" in out and "installiere pip" in out
    assert any("get-pip.py" in command for command in commands[0])


def test_retire_directory_renames_instead_of_deleting(tmp_path: Path) -> None:
    """Kaputte Umgebung wird umbenannt, nicht gelöscht (safe)."""
    target = tmp_path / ".venv-client"
    (target / "lib").mkdir(parents=True)
    reporter = preinstall.Reporter()
    retired = preinstall.retire_directory(target, reporter)
    assert retired is not None
    assert retired.exists() and not target.exists()
    assert ".broken-" in retired.name


class _FakeResponse:
    """Minimaler Ersatz für ``urllib``-Antworten."""

    def __init__(self, data: bytes, url: str = preinstall.GET_PIP_URL) -> None:
        self._data = data
        self._url = url

    def geturl(self) -> str:
        return self._url

    def read(self, amount: int = -1) -> bytes:
        return self._data[:amount] if amount and amount > 0 else self._data

    def __enter__(self) -> "_FakeResponse":
        return self

    def __exit__(self, *exc_info: object) -> bool:
        return False


def _patch_urlopen(monkeypatch: pytest.MonkeyPatch, response: _FakeResponse) -> None:
    import urllib.request

    monkeypatch.setattr(urllib.request, "urlopen", lambda *a, **k: response)


def test_get_pip_can_be_disabled(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(preinstall, "ALLOW_GET_PIP", False)
    reporter = preinstall.Reporter()
    assert (
        preinstall.install_pip_without_ensurepip(
            Path("python"), reporter, root=project, log_name="x.log"
        )
        is False
    )
    assert "abgeschaltet" in capsys.readouterr().out


def test_get_pip_rejects_plain_http(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(preinstall, "GET_PIP_URL", "http://example.invalid/get-pip.py")
    reporter = preinstall.Reporter()
    assert (
        preinstall.install_pip_without_ensurepip(
            Path("python"), reporter, root=project, log_name="x.log"
        )
        is False
    )
    assert "unsichere Quelle" in capsys.readouterr().out


def test_get_pip_rejects_redirect_to_http(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch_urlopen(monkeypatch, _FakeResponse(b"get-pip", url="http://evil.invalid/x.py"))
    reporter = preinstall.Reporter()
    assert (
        preinstall.install_pip_without_ensurepip(
            Path("python"), reporter, root=project, log_name="x.log"
        )
        is False
    )
    assert "unverschlüsselte URL" in capsys.readouterr().out


def test_get_pip_rejects_oversized_download(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    data = b"get-pip" + b"x" * (preinstall.MAX_GET_PIP_BYTES + 10)
    _patch_urlopen(monkeypatch, _FakeResponse(data))
    reporter = preinstall.Reporter()
    assert (
        preinstall.install_pip_without_ensurepip(
            Path("python"), reporter, root=project, log_name="x.log"
        )
        is False
    )
    assert "unerwartet groß" in capsys.readouterr().out


def test_get_pip_rejects_wrong_content(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _patch_urlopen(monkeypatch, _FakeResponse(b"<html>nichts Brauchbares</html>"))
    reporter = preinstall.Reporter()
    assert (
        preinstall.install_pip_without_ensurepip(
            Path("python"), reporter, root=project, log_name="x.log"
        )
        is False
    )
    assert "unerwarteten Inhalt" in capsys.readouterr().out


def test_root_is_refused(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Als root würde alles root gehören – Skript verweigert das."""
    monkeypatch.setattr(preinstall, "running_as_root", lambda: True)
    assert preinstall.main([]) == 2
    assert "Nicht als root" in capsys.readouterr().out


def test_allow_root_flag_continues(
    monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(preinstall, "running_as_root", lambda: True)
    monkeypatch.setattr(preinstall, "detect_runtime", lambda: ("", ""))
    code = preinstall.main(["--allow-root", "--skip", "env,dirs,client,models,whisper"])
    assert code == 0


def set_access(monkeypatch: pytest.MonkeyPatch, kind: str, group: str = "docker"):
    """Docker-Zugriff für Tests fest vorgeben (gemeinsames Launcher-Modul)."""
    module = preinstall.docker_access_module()
    assert module is not None
    access = module.Access(kind, group)
    monkeypatch.setattr(
        module, "resolve", lambda probe, *, script=None, root=None: access
    )
    monkeypatch.setattr(preinstall, "_ACCESS", None)
    return module


def test_docker_daemon_state_ok(monkeypatch: pytest.MonkeyPatch) -> None:
    set_access(monkeypatch, "direct")
    assert preinstall.docker_daemon_state() == (True, "")


def test_docker_daemon_state_detects_permission_denied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Daemon läuft, Socket-Zugriff fehlt (Gruppe docker) – klare Meldung."""
    set_access(monkeypatch, "denied")
    ok, note = preinstall.docker_daemon_state()
    assert ok is False
    assert "usermod -aG docker" in note


def test_docker_daemon_state_uses_group_without_relogin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    set_access(monkeypatch, "sg")
    assert preinstall.docker_daemon_state() == (True, "")


def test_docker_daemon_state_without_runtime(monkeypatch: pytest.MonkeyPatch) -> None:
    set_access(monkeypatch, "none")
    assert preinstall.docker_daemon_state() == (False, "")


# -- zentrale Zugriffslogik: scripts/docker-access.sh -------------------------
def test_docker_access_script_is_complete() -> None:
    """Eine Datei für check/prefix/run/fix – von Shell und Python genutzt."""
    raw = (REPO_ROOT / "scripts" / "docker-access.sh").read_bytes()
    assert raw.startswith(b"#!/usr/bin/env bash")
    assert b"\r\n" not in raw  # CRLF bricht bash
    text = raw.decode("utf-8")
    for needle in (
        "cmd_check()",
        "cmd_prefix()",
        "cmd_run()",
        "cmd_fix()",
        "usermod -aG",
        "visudo",
        "SUDO_USER",
        "socket_group",
    ):
        assert needle in text, needle


def test_docker_access_script_targets_correct_user() -> None:
    """Bei ``sudo ./scripts/pre-install.sh`` ist $USER = root – SUDO_USER zählt."""
    text = (REPO_ROOT / "scripts" / "docker-access.sh").read_text(encoding="utf-8")
    assert 'for name in "${SUDO_USER:-}" "${USER:-}"' in text
    assert "if [[ -n \"$name\" && \"$name\" != \"root\" ]]" in text


def test_linux_wrapper_delegates_to_docker_access() -> None:
    """Die Gruppe wird NICHT mehr im Wrapper gesetzt (eine Stelle)."""
    text = (REPO_ROOT / "scripts" / "pre-install.sh").read_text(encoding="utf-8")
    assert "docker-access.sh" in text
    assert "usermod" not in text
    assert "--fix-access" in text


# -- Docker-Befehle über das gemeinsame Modul --------------------------------
def test_docker_command_is_plain_without_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    set_access(monkeypatch, "direct")
    assert preinstall.docker_command(["docker", "info"]) == ["docker", "info"]


def test_docker_command_uses_group_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    """``sg`` erwartet eine Shell-Zeile – Argumente werden korrekt gequotet."""
    set_access(monkeypatch, "sg")
    command = preinstall.docker_command(
        ["docker", "compose", "-f", "/tmp/a b.yml", "up"]
    )
    assert command[:3] == ["sg", "docker", "-c"]
    assert command[3] == "docker compose -f '/tmp/a b.yml' up"


def test_docker_command_uses_sudo_prefix(monkeypatch: pytest.MonkeyPatch) -> None:
    set_access(monkeypatch, "sudo")
    assert preinstall.docker_command(["docker", "compose", "up", "-d"]) == [
        "sudo",
        "-n",
        "docker",
        "compose",
        "up",
        "-d",
    ]


# -- Schritt "start": Backend gleich mitstarten ------------------------------
def test_start_step_is_part_of_the_installer() -> None:
    assert "start" in preinstall.STEPS


def test_start_backend_skipped_without_runtime(
    project: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    reporter = preinstall.Reporter()
    preinstall.start_backend(project, reporter, "")
    assert not reporter.failures
    assert "nicht gestartet" in capsys.readouterr().out


def test_start_backend_runs_compose_and_waits(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[list[str]] = []
    monkeypatch.setattr(preinstall, "_quiet", lambda command, **kwargs: (0, ""))  # Image existiert
    monkeypatch.setattr(preinstall, "docker_command", lambda args: list(args))
    monkeypatch.setattr(
        preinstall,
        "run",
        lambda command, reporter, cwd=None: commands.append(list(command)) or 0,
    )
    waited: list[bool] = []
    monkeypatch.setattr(
        preinstall,
        "wait_for_backend",
        lambda root, reporter, timeout=180.0: waited.append(True) or True,
    )
    reporter = preinstall.Reporter()
    preinstall.start_backend(project, reporter, "docker")
    assert commands == [["docker", "compose", "up", "-d"]]
    assert waited == [True]
    assert not reporter.failures


def test_start_backend_builds_on_first_run(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands: list[list[str]] = []
    monkeypatch.setattr(preinstall, "_quiet", lambda command, **kwargs: (1, ""))  # kein Image
    monkeypatch.setattr(preinstall, "docker_command", lambda args: list(args))
    monkeypatch.setattr(
        preinstall,
        "run",
        lambda command, reporter, cwd=None: commands.append(list(command)) or 0,
    )
    monkeypatch.setattr(
        preinstall, "wait_for_backend", lambda root, reporter, timeout=180.0: True
    )
    preinstall.start_backend(project, preinstall.Reporter(), "docker")
    assert commands == [["docker", "compose", "up", "-d", "--build"]]


def test_env_port_from_dotenv(project: Path) -> None:
    (project / ".env").write_text(
        "SMEMO_PORT=9099\nSMEMO_LOG_LEVEL=INFO\n", encoding="utf-8"
    )
    assert preinstall.env_port(project) == "9099"
    assert preinstall.env_port(project / "gibt-es-nicht") == "8080"


def test_ctrl_c_exits_cleanly(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Strg+C beendet ohne Traceback (Rückgabecode 130)."""

    def interrupted():
        raise KeyboardInterrupt

    monkeypatch.setattr(preinstall, "detect_runtime", interrupted)
    assert preinstall.main([]) == 130
    assert "Abgebrochen" in capsys.readouterr().out


def test_run_pip_writes_log_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Regression: Fehler landen im Protokoll (Ausgabe wird jetzt live gezeigt)."""
    fake = _FakePopen(["ERROR: kaputt"], code=1)
    monkeypatch.setattr(preinstall.subprocess, "Popen", lambda *a, **k: fake)
    reporter = preinstall.Reporter()
    code, output = preinstall.run_pip(
        ["pip"], reporter, root=tmp_path, log_name="pip-client.log"
    )
    assert code == 1 and "kaputt" in output
    assert (tmp_path / "pip-client.log").read_text(encoding="utf-8") == "ERROR: kaputt"


def test_client_install_failure_shows_hint(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_python = project / ".venv-client" / "bin" / "python"
    monkeypatch.setattr(preinstall, "create_venv", lambda root, name, reporter, **kwargs: fake_python)
    monkeypatch.setattr(preinstall, "pip_available", lambda python: True)
    monkeypatch.setattr(
        preinstall, "venv_python_for", lambda reporter, override="": Path(sys.executable)
    )
    calls = {"count": 0}

    def fake_run_pip(command, reporter, *, root, log_name):
        calls["count"] += 1
        if calls["count"] == 1:  # pip-Upgrade
            return 0, ""
        return 1, "error: command 'gcc' failed: No such file or directory"

    monkeypatch.setattr(preinstall, "run_pip", fake_run_pip)
    reporter = preinstall.Reporter()
    preinstall.ensure_client(project, reporter)
    assert reporter.failures
    # Ursache steht direkt in der [xx]-Zeile (nicht nur im Hinweis darunter)
    assert "gcc" in reporter.failures[0]
    assert "build-essential" in capsys.readouterr().out


def test_install_falls_back_to_regular_install(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Scheitert `-e` (editierbar), wird normal installiert."""
    python = project / ".venv-client" / "bin" / "python"
    seen: list[list[str]] = []

    def fake_run_pip(command, reporter, *, root, log_name):
        seen.append(list(command))
        editable = "-e" in command
        return (1, "ERROR: editable kaputt") if editable else (0, "")

    monkeypatch.setattr(preinstall, "run_pip", fake_run_pip)
    reporter = preinstall.Reporter()
    ok, _ = preinstall.install_package(
        python, str(project / "client"), reporter, root=project, log_name="x.log"
    )
    assert ok is True
    assert len(seen) == 2 and "-e" in seen[0] and "-e" not in seen[1]


def test_version_flag(capsys: pytest.CaptureFixture[str]) -> None:
    assert preinstall.main(["--version"]) == 0
    out = capsys.readouterr().out
    assert preinstall.PREINSTALL_VERSION in out
    assert "preinstall.py" in out


def test_linux_wrapper_verifies_venv_without_pip() -> None:
    """Der Shell-Teil darf nicht an fehlendem ensurepip scheitern."""
    text = (REPO_ROOT / "scripts" / "pre-install.sh").read_text(encoding="utf-8")
    assert "-m venv --without-pip" in text
    assert "has_ensurepip" in text
    assert "get-pip.py nachgezogen" in text


def test_linux_wrapper_builds_correct_venv_package() -> None:
    """``python3.${PY_MINOR}-venv`` – nicht ``python3.3.12-venv``."""
    text = (REPO_ROOT / "scripts" / "pre-install.sh").read_text(encoding="utf-8")
    assert 'VENV_PKG="python3.${PY_MINOR}-venv"' in text
    assert "python3.${PY_VERSION}-venv" not in text


def test_venv_package_name_matches_distro_scheme() -> None:
    """Kein ``python3.3.13-venv``: Paket heißt ``python3.<minor>-venv``."""
    name = preinstall.venv_package()
    assert name == f"python3.{sys.version_info.minor}-venv"
    assert "3.3." not in name


def test_venv_cause_names_ensurepip_not_last_line() -> None:
    """Debian endet mit 'Failing command' – die Ursache steht darüber."""
    debian = (
        "The virtual environment was not created successfully because ensurepip is not "
        "available.  On Debian/Ubuntu systems, you need to install the python3-venv "
        "package using the following command.\n\n"
        "    apt install python3.12-venv\n\n"
        "You may need to use sudo with that command.\n"
        "Failing command: /home/smemo/smemo/.venv-client/bin/python3"
    )
    cause = preinstall._venv_cause(debian)
    assert "ensurepip" in cause
    assert preinstall.venv_package() in cause
    assert "apt install" in cause
    assert "Failing command" not in cause


def test_venv_cause_other_errors() -> None:
    assert "Speicherplatz" in preinstall._venv_cause("OSError: [Errno 28] No space left on device")
    assert "Schreibrechte" in preinstall._venv_cause("Permission denied: '/x/y'")
    assert preinstall._venv_cause("") == "unbekannter Fehler"


def test_create_venv_failure_shows_cause_and_apt_command(
    project: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    debian = (
        "The virtual environment was not created successfully because ensurepip is not "
        "available.\n    apt install python3.12-venv\n"
        "Failing command: /home/smemo/smemo/.venv-client/bin/python3"
    )
    monkeypatch.setattr(
        preinstall.subprocess,
        "run",
        lambda *a, **k: SimpleNamespace(returncode=1, stdout="", stderr=debian),
    )
    monkeypatch.setattr(preinstall, "venv_hint", lambda: "sudo apt install python3-venv")
    reporter = preinstall.Reporter()
    assert preinstall.create_venv(project, ".venv-client", reporter) is None
    assert "ensurepip" in reporter.failures[0]
    assert "Failing command" not in reporter.failures[0]
    out = capsys.readouterr().out
    assert "apt install python3.12-venv" in out  # Originalausgabe wird gezeigt


def test_pip_index_args() -> None:
    assert preinstall.pip_index_args("") == []
    assert preinstall.pip_index_args("  ") == []
    assert preinstall.pip_index_args(" https://pypi.local/simple ") == [
        "--index-url",
        "https://pypi.local/simple",
    ]
