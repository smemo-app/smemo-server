"""CLI-Setup (``setup.py``) schreibt dieselben Schlüssel wie der GUI-Assistent."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher.config import read_env  # noqa: E402
from launcher.env_schema import unknown_keys  # noqa: E402


def load_setup_module():
    """``setup.py`` als Modul laden (liegt im Projektordner, kein Paket)."""
    spec = importlib.util.spec_from_file_location("smemo_setup_cli", ROOT / "setup.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_local_setup_writes_shared_keys(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    module = load_setup_module()
    module.ROOT = tmp_path
    module.CERTS = tmp_path / "certs"
    # Vorlage in den Projektordner legen (setup.py kopiert sie beim ersten Lauf).
    (tmp_path / ".env.example").write_text(
        (ROOT / ".env.example").read_text(encoding="utf-8"), encoding="utf-8"
    )
    answers = iter(["", "", "1", "n"])  # Admin leer, Port 8080, nur lokal, kein HTTP
    monkeypatch.setattr("builtins.input", lambda *_args: next(answers))

    assert module.main() == 0

    env_path = tmp_path / ".env"
    values = read_env(env_path)
    assert values["SMEMO_PORT"] == "8080"
    assert values["SMEMO_LAN_BIND"] == "127.0.0.1"
    assert values["SMEMO_PUBLIC_HOST"] == ""
    assert values["SMEMO_PUBLIC_ORIGIN"] == ""
    assert unknown_keys(values) == []
    # Kommentare aus der .env.example bleiben erhalten (update_env statt Neuschreiben).
    text = env_path.read_text(encoding="utf-8")
    assert "# --- Netzwerk" in text
    capsys.readouterr()
