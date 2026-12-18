"""Security-Tests: Upload-Validierung, Pfad-Härtung, Token, LLM-Guard."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException

from app.config import Settings
from app.llm.guard import is_local_llm_url
from app.security import (
    sanitize_display_name,
    sniff_audio_container,
    validate_upload_name,
)
from app.storage import is_valid_session_id


def _settings(tmp_path: Path) -> Settings:
    return Settings(data_dir=tmp_path / "data", models_dir=tmp_path / "models")


def test_sniff_detects_common_containers() -> None:
    assert sniff_audio_container(b"RIFF" + b"\x00" * 4 + b"WAVEfmt ") == "wav"
    assert sniff_audio_container(b"fLaC" + b"\x00" * 8) == "flac"
    assert sniff_audio_container(b"OggS" + b"\x00" * 8) == "ogg"
    assert sniff_audio_container(b"\x00\x00\x00\x20ftypM4A ") == "mp4"
    assert sniff_audio_container(b"ID3\x04" + b"\x00" * 8) == "mp3"
    assert sniff_audio_container(b"\x1aE\xdf\xa3" + b"\x00" * 8) == "webm"
    assert sniff_audio_container(b"<html><body>nope</body></html>") is None


def test_validate_upload_name_rejects_unknown_extension(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    with pytest.raises(HTTPException) as excinfo:
        validate_upload_name("payload.exe", settings)
    assert excinfo.value.status_code == 400


def test_validate_upload_name_accepts_audio(tmp_path: Path) -> None:
    settings = _settings(tmp_path)
    extension, display = validate_upload_name("../../Meeting Aufzeichnung.M4A", settings)
    assert extension == "m4a"
    assert display == "Meeting Aufzeichnung.M4A"


def test_sanitize_display_name_strips_paths_and_control_chars() -> None:
    assert sanitize_display_name("../../etc/passwd.wav") == "passwd.wav"
    assert sanitize_display_name("C:\\temp\\a\x00b.wav") == "ab.wav"
    assert sanitize_display_name("") == "audio"


def test_storage_rejects_path_traversal(tmp_path: Path) -> None:
    from app.storage import Storage

    storage = Storage(_settings(tmp_path))
    storage.root.mkdir(parents=True, exist_ok=True)
    with pytest.raises(ValueError):
        storage.resolve("../outside.wav")
    with pytest.raises(ValueError):
        storage.resolve("raw/../../outside.wav")


def test_session_id_validation() -> None:
    assert is_valid_session_id("a" * 32)
    assert not is_valid_session_id("../../etc")
    assert not is_valid_session_id("short")
    assert not is_valid_session_id("bad id with spaces")


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("http://127.0.0.1:11434", True),
        ("http://localhost:11434", True),
        ("http://ollama:11434", True),
        ("http://192.168.1.20:11434", True),
        ("http://10.0.0.5:11434", True),
        ("https://api.example.com", False),
        ("http://8.8.8.8:11434", False),
        ("ftp://127.0.0.1:11434", False),
    ],
)
def test_llm_url_guard(url: str, expected: bool) -> None:
    allowed, _reason = is_local_llm_url(url)
    assert allowed is expected


def test_llm_url_guard_allows_remote_with_opt_in() -> None:
    allowed, _reason = is_local_llm_url("https://api.example.com", allow_remote=True)
    assert allowed is True


def test_upload_rejects_wrong_extension(client, wav_bytes) -> None:
    response = client.post(
        "/api/sessions",
        files={"file": ("evil.exe", wav_bytes(1.0), "audio/wav")},
        data={"title": "Hack"},
    )
    assert response.status_code == 400


def test_upload_rejects_fake_audio_content(client) -> None:
    response = client.post(
        "/api/sessions",
        files={"file": ("fake.wav", b"<html>not audio</html>", "audio/wav")},
        data={"title": "Fake"},
    )
    assert response.status_code == 400


def test_token_required_for_api(protected_client, wav_bytes) -> None:
    assert protected_client.get("/api/sessions").status_code == 401
    assert protected_client.get("/api/sessions", headers={"X-API-Token": "test-token-123"}).status_code == 200
    # Healthcheck bleibt öffentlich
    assert protected_client.get("/api/health").status_code == 200
    # Falscher Token
    assert protected_client.get("/api/sessions", headers={"X-API-Token": "nope"}).status_code == 401


def test_login_sets_cookie(protected_client) -> None:
    response = protected_client.post("/api/auth/login", json={"token": "test-token-123"})
    assert response.status_code == 200
    assert protected_client.get("/api/sessions").status_code == 200


def test_permissions_policy_allows_microphone_for_self(client) -> None:
    """Browser-Aufnahme braucht Mikrofon-Zugriff für die eigene Seite.

    ``microphone=()`` würde getUserMedia ohne Nachfrage blockieren – die
    Berechtigungsabfrage des Browsers erschiene dann nie.
    """
    response = client.get("/")
    policy = response.headers.get("Permissions-Policy", "")
    assert "microphone=(self)" in policy
    assert "camera=()" in policy
