"""Tests für config.json (Schema, Laden, Speichern, Prüfen)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from launcher.settings import (  # noqa: E402
    DEFAULTS,
    FIELDS_BY_KEY,
    coerce,
    config_path,
    ensure_config,
    load_config,
    read_raw,
    read_value,
    save_config,
)


def test_defaults_cover_all_fields() -> None:
    assert DEFAULTS["whisper_model"] == "small"
    assert DEFAULTS["ollama_model"] == "llama3.1:8b"
    assert set(DEFAULTS) == set(FIELDS_BY_KEY)


def test_ensure_config_writes_defaults(tmp_path: Path) -> None:
    path, created = ensure_config(tmp_path)
    assert created is True
    assert path == config_path(tmp_path)
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["whisper_model"] == "small"

    _, created_again = ensure_config(tmp_path)
    assert created_again is False


def test_save_and_load_roundtrip(tmp_path: Path) -> None:
    values = dict(DEFAULTS)
    values["whisper_model"] = "medium"
    values["diarization_num_speakers"] = 3
    values["allow_remote_llm"] = True

    save_config(values, tmp_path)
    loaded = load_config(tmp_path)

    assert loaded["whisper_model"] == "medium"
    assert loaded["diarization_num_speakers"] == 3
    assert loaded["allow_remote_llm"] is True
    assert read_value(loaded, "whisper_device") == "cpu"


def test_invalid_value_is_rejected_on_save(tmp_path: Path) -> None:
    values = dict(DEFAULTS)
    values["whisper_beam_size"] = 99
    with pytest.raises(ValueError):
        save_config(values, tmp_path)


def test_coerce_types() -> None:
    assert coerce(FIELDS_BY_KEY["whisper_beam_size"], "3") == 3
    assert coerce(FIELDS_BY_KEY["ollama_temperature"], "0,7") == pytest.approx(0.7)
    assert coerce(FIELDS_BY_KEY["allow_remote_llm"], "ja") is True
    assert coerce(FIELDS_BY_KEY["allow_remote_llm"], "off") is False
    assert coerce(FIELDS_BY_KEY["whisper_language"], "") == ""
    with pytest.raises(ValueError):
        coerce(FIELDS_BY_KEY["whisper_model"], "riesig")
    with pytest.raises(ValueError):
        coerce(FIELDS_BY_KEY["whisper_beam_size"], "abc")


def test_broken_file_is_reported_and_defaults_used(tmp_path: Path) -> None:
    path = config_path(tmp_path)
    path.write_text("{ kaputt", encoding="utf-8")
    with pytest.raises(ValueError):
        read_raw(root=tmp_path)
    assert load_config(tmp_path)["whisper_model"] == "small"


def test_unknown_keys_are_ignored(tmp_path: Path) -> None:
    path = config_path(tmp_path)
    path.write_text(json.dumps({"whisper_model": "tiny", "unbekannt": 5}), encoding="utf-8")
    assert load_config(tmp_path)["whisper_model"] == "tiny"


def test_word_alignment_fields() -> None:
    assert DEFAULTS["speaker_word_alignment"] == "auto"
    assert DEFAULTS["speaker_word_alignment_max_minutes"] == 30
    assert DEFAULTS["language_multilingual_max_minutes"] == 180
    assert coerce(FIELDS_BY_KEY["speaker_word_alignment"], "always") == "always"
    assert coerce(FIELDS_BY_KEY["speaker_word_alignment_max_minutes"], "90") == 90
    assert coerce(FIELDS_BY_KEY["language_multilingual_max_minutes"], "120") == 120
    with pytest.raises(ValueError):
        coerce(FIELDS_BY_KEY["speaker_word_alignment"], "manchmal")
    with pytest.raises(ValueError):
        coerce(FIELDS_BY_KEY["speaker_word_alignment_max_minutes"], "0")
