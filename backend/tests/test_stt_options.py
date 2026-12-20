"""Tests für die STT-Vorgaben (Modell/Gerät/Berechnung/Qualität).

Deckt die Auflösung der ``auto``-Logik, die Engine-Anbindung (Modell-Cache,
VAD-Parameter, Kontext) sowie die Web-/API-Anbindung (Katalog, Upload,
Neuverarbeiten, parallele Spuren) ab – ohne echte Modelle.
"""

from __future__ import annotations

import sys
import types

import pytest

from conftest import make_pcm_chunk
from app.config import Settings
from app.engines.stt_faster_whisper import FasterWhisperSTT
from app.main import create_app
from app.stt import (
    STT_MODELS,
    parse_overrides,
    resolve_options,
)


def _settings(tmp_path, **overrides) -> Settings:
    base = dict(
        data_dir=tmp_path / "data",
        models_dir=tmp_path / "models",
        stt_engine="faster_whisper",
        whisper_language="de",
        whisper_download_root=tmp_path / "models" / "whisper",
    )
    base.update(overrides)
    return Settings(**base)


# --- Auflösung der Optionen -------------------------------------------------

def test_resolve_options_auto_defaults(tmp_path) -> None:
    settings = _settings(tmp_path, whisper_model="small")
    options = resolve_options(settings, None)
    assert options.model == "small"
    assert options.device == "cpu"
    assert options.compute_type == "int8"
    assert options.automatic is True
    assert options.beam_size == 1


def test_resolve_options_explicit_overrides(tmp_path) -> None:
    settings = _settings(tmp_path)
    options = resolve_options(
        settings,
        {"model": "medium", "device": "cpu", "compute_type": "int8", "beam_size": 4},
    )
    assert options.model == "medium"
    assert options.beam_size == 4
    assert options.automatic is False


def test_resolve_options_quality_presets(tmp_path) -> None:
    settings = _settings(tmp_path)
    accurate = resolve_options(settings, {"quality": "accurate"})
    assert accurate.beam_size == 5
    assert accurate.condition_on_previous_text is True
    fast = resolve_options(settings, {"quality": "fast"})
    assert fast.beam_size == 1
    assert fast.condition_on_previous_text is False


def test_parse_overrides_rejects_unknown_and_empty(tmp_path) -> None:
    assert parse_overrides("") == {}
    assert parse_overrides("kein json") == {}
    cleaned = parse_overrides('{"model": "tiny", "quatsch": 1, "beam_size": null}')
    assert cleaned == {"model": "tiny"}


# --- Engine-Anbindung -------------------------------------------------------

class _FakeSegment:
    def __init__(self, start: float, end: float, text: str, avg_logprob=None, no_speech_prob=None) -> None:
        self.start = start
        self.end = end
        self.text = text
        self.words = []
        self.avg_logprob = avg_logprob
        self.no_speech_prob = no_speech_prob


class _FakeModel:
    instances: list["_FakeModel"] = []

    def __init__(self, model, *, device, compute_type, cpu_threads, download_root) -> None:
        self.model = model
        self.device = device
        self.compute_type = compute_type
        self.calls: list[dict] = []
        _FakeModel.instances.append(self)

    def transcribe(self, audio, **kwargs):
        self.calls.append(kwargs)
        return iter([_FakeSegment(0.0, 1.0, "Hallo Welt")]), {"language": "de"}


@pytest.fixture()
def fake_faster_whisper(monkeypatch):
    _FakeModel.instances = []
    module = types.ModuleType("faster_whisper")
    module.WhisperModel = _FakeModel  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "faster_whisper", module)
    return _FakeModel


def test_engine_passes_options_to_transcribe(tmp_path, wav_bytes, fake_faster_whisper) -> None:
    settings = _settings(tmp_path)
    engine = FasterWhisperSTT(settings)
    wav = tmp_path / "a.wav"
    wav.write_bytes(wav_bytes(2.0))

    options = resolve_options(
        settings,
        {"beam_size": 5, "condition_on_previous_text": True, "vad_min_silence_ms": 300},
    )
    engine.transcribe(wav, options=options)

    assert len(fake_faster_whisper.instances) == 1
    call = fake_faster_whisper.instances[0].calls[0]
    assert call["beam_size"] == 5
    assert call["condition_on_previous_text"] is True
    assert call["vad_filter"] is True
    assert call["vad_parameters"]["min_silence_duration_ms"] == 300


def test_engine_caches_model_per_configuration(tmp_path, wav_bytes, fake_faster_whisper) -> None:
    settings = _settings(tmp_path)
    engine = FasterWhisperSTT(settings)
    wav = tmp_path / "a.wav"
    wav.write_bytes(wav_bytes(1.0))

    engine.transcribe(wav, options=resolve_options(settings, {"model": "small"}))
    engine.transcribe(wav, options=resolve_options(settings, {"model": "small"}))
    # Gleiche Konfiguration -> nur ein Modell.
    assert len(fake_faster_whisper.instances) == 1
    # Anderes Modell -> zweites Modell.
    engine.transcribe(wav, options=resolve_options(settings, {"model": "medium"}))
    assert len(fake_faster_whisper.instances) == 2


# --- API / Web --------------------------------------------------------------

def test_stt_options_catalog(client) -> None:
    data = client.get("/api/stt/options").json()
    assert data["models"] == list(STT_MODELS)
    assert "cpu" in data["devices"]
    assert "cuda" in data["devices"]
    assert isinstance(data["cuda_available"], bool)
    assert isinstance(data["cuda_usable"], bool)
    assert isinstance(data["cuda_compute_types"], list)
    assert data["default"]["model"]
    assert data["default_label"]


def test_upload_stores_stt_options(client, wav_bytes, wait_for) -> None:
    response = client.post(
        "/api/sessions",
        files={"file": ("test.wav", wav_bytes(4.0), "audio/wav")},
        data={
            "title": "STT-Test",
            "language": "de",
            "stt_options": '{"model": "tiny", "device": "cpu"}',
        },
    )
    assert response.status_code == 201, response.text
    session_id = response.json()["session"]["id"]
    final = wait_for(client, session_id)
    assert final["session"]["status"] == "completed"
    assert final["stt"]["configured"]["model"] == "tiny"
    # Zuletzt genutzt wird beim Abschluss festgehalten.
    assert final["stt"]["processed"]["model"] == "tiny"


def test_reprocess_with_stt_options(client, wav_bytes, wait_for) -> None:
    response = client.post(
        "/api/sessions",
        files={"file": ("test.wav", wav_bytes(4.0), "audio/wav")},
        data={"title": "Reprocess", "language": "de"},
    )
    session_id = response.json()["session"]["id"]
    wait_for(client, session_id)

    changed = client.post(
        f"/api/sessions/{session_id}/reprocess",
        json={"stt": {"model": "base", "beam_size": 3}},
    )
    assert changed.status_code == 202, changed.text
    final = wait_for(client, session_id)
    assert final["session"]["status"] == "completed"
    assert final["stt"]["configured"]["model"] == "base"
    assert final["stt"]["processed"]["model"] == "base"


def test_parallel_tracks_capture(settings, client, wait_for) -> None:
    settings.whisper_parallel_tracks = True
    created = client.post(
        "/api/capture/sessions",
        json={"title": "Parallel", "source": "split", "live": False, "language": "de"},
    ).json()
    session_id = created["session_id"]
    tracks = {track["role"]: track["id"] for track in created["tracks"]}
    for role in ("microphone", "system"):
        client.post(
            f"/api/capture/sessions/{session_id}/chunks",
            params={"track": tracks[role], "seq": 0},
            content=make_pcm_chunk(3.0),
            headers={"Content-Type": "application/octet-stream"},
        )
    assert client.post(f"/api/capture/sessions/{session_id}/finish").status_code == 202
    final = wait_for(client, session_id)
    assert final["session"]["status"] == "completed", final["session"].get("error")
    assert final["stt"]["effective"]["parallel_tracks"] is True


# --- Zweiter Durchgang (refine) ---------------------------------------------

class _RefineModel:
    """Erst unsicher (schlechter Text), beim zweiten Durchgang sicher."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def transcribe(self, audio, **kwargs):
        self.calls.append(kwargs)
        if len(self.calls) == 1:
            return iter([_FakeSegment(0.0, 1.0, "schlecht", avg_logprob=-2.0)]), {"language": "de"}
        return iter([_FakeSegment(0.0, 1.0, "verbessert", avg_logprob=-0.1)]), {"language": "de"}


def test_refine_replaces_uncertain_segment(tmp_path, wav_bytes) -> None:
    settings = _settings(tmp_path)
    engine = FasterWhisperSTT(settings)
    model = _RefineModel()
    engine._model = model
    wav = tmp_path / "a.wav"
    wav.write_bytes(wav_bytes(2.0))

    options = resolve_options(settings, {"refine": True, "beam_size": 1})
    segments = engine.transcribe(wav, options=options)

    assert segments[0].text == "verbessert"
    assert len(model.calls) == 2  # Hauptlauf + Verfeinerung


def test_refine_off_keeps_first_pass(tmp_path, wav_bytes) -> None:
    settings = _settings(tmp_path)
    engine = FasterWhisperSTT(settings)
    model = _RefineModel()
    engine._model = model
    wav = tmp_path / "a.wav"
    wav.write_bytes(wav_bytes(2.0))

    segments = engine.transcribe(wav, options=resolve_options(settings, {"refine": False}))
    assert segments[0].text == "schlecht"
    assert len(model.calls) == 1


# --- KI-Nachbearbeitung ------------------------------------------------------

class _FakeRouter:
    """Minimaler LLM-Router-Ersatz: hängt '!' an jede Zeile an."""

    def info(self, provider=None):
        import types as _types

        return _types.SimpleNamespace(url="")

    def default_model(self, provider=None):
        return "test-model"

    async def chat(self, messages, *, model=None, **kwargs):
        import re as _re

        user = next((m.content for m in messages if m.role == "user"), "")
        out = []
        for line in user.splitlines():
            match = _re.match(r"^\s*(\d+)\|\s?(.*)$", line)
            if match:
                out.append(f"{match.group(1)}| {match.group(2)}!")
        return "\n".join(out)


def test_postprocess_corrects_segments(tmp_path) -> None:
    import asyncio

    from app.engines.base import TranscriptSegment
    from app.pipeline.postprocess import postprocess_segments

    settings = _settings(tmp_path)
    segments = [TranscriptSegment(0.0, 1.0, "hallo welt"), TranscriptSegment(1.0, 2.0, "test")]
    changed = asyncio.run(postprocess_segments(_FakeRouter(), settings, segments))
    assert changed == 2
    assert segments[0].text == "hallo welt!"
    assert segments[1].text == "test!"


def test_postprocess_ignores_bad_response(tmp_path) -> None:
    import asyncio

    from app.engines.base import TranscriptSegment
    from app.pipeline.postprocess import postprocess_segments

    class _BadRouter(_FakeRouter):
        async def chat(self, messages, *, model=None, **kwargs):
            return "keine gültige Antwort"

    settings = _settings(tmp_path)
    segments = [TranscriptSegment(0.0, 1.0, "hallo")]
    changed = asyncio.run(postprocess_segments(_BadRouter(), settings, segments))
    assert changed == 0
    assert segments[0].text == "hallo"


# --- Live-Vorschau: eigenes Modell ------------------------------------------

def test_live_preview_uses_own_model(tmp_path) -> None:
    from app.engines import Engines
    from app.engines.mock import MockDiarization, MockEmbedding, MockSTT
    from app.pipeline.live import LiveTranscriber

    settings = _settings(tmp_path, whisper_live_model="tiny")
    engines = Engines(stt=MockSTT(), diarization=MockDiarization(), embedding=MockEmbedding())
    live = LiveTranscriber(settings, None, None, engines)
    try:
        assert live._stt_options.model == "tiny"
        assert live._stt_options.beam_size == 1  # schneller Modus für die Vorschau
    finally:
        live.shutdown()


def test_upload_with_refine_and_postprocess_options(client, wav_bytes, wait_for) -> None:
    response = client.post(
        "/api/sessions",
        files={"file": ("opt.wav", wav_bytes(4.0), "audio/wav")},
        data={
            "title": "Optionen",
            "language": "de",
            "stt_options": '{"refine": true, "postprocess": true}',
        },
    )
    assert response.status_code == 201, response.text
    session_id = response.json()["session"]["id"]
    final = wait_for(client, session_id)
    assert final["session"]["status"] == "completed", final["session"].get("error")
    assert final["stt"]["configured"]["refine"] is True
    assert final["stt"]["configured"]["postprocess"] is True


# --- Erweiterte STT-Vorgabe nur für Admins (Mehrbenutzer-Betrieb) -----------

def test_stt_overrides_are_admin_only_in_multi_user(
    tmp_path, monkeypatch, wav_bytes, wait_for
) -> None:
    from fastapi.testclient import TestClient

    admin_password = "AdminPasswort123"
    user_password = "BenutzerPasswort123"
    monkeypatch.setenv("SMEMO_ADMIN_INITIAL_PASSWORD", admin_password)
    settings = Settings(
        data_dir=tmp_path / "data",
        models_dir=tmp_path / "models",
        stt_engine="mock",
        diarization_engine="mock",
        llm_backend="mock",
        multi_user=True,
        max_upload_mb=8,
        max_chunk_mb=4,
    )
    with TestClient(create_app(settings)) as client:
        client.post(
            "/api/auth/login", json={"username": "admin", "password": admin_password}
        )
        admin_csrf = {"X-CSRF-Token": client.cookies.get("smemo_csrf") or ""}
        client.post(
            "/api/users",
            json={"username": "anna", "password": user_password, "role": "user"},
            headers=admin_csrf,
        )

        # Admin: Katalog abrufbar, erzwungene Vorgabe wird gespeichert.
        assert client.get("/api/stt/options").status_code == 200
        admin_upload = client.post(
            "/api/sessions",
            files={"file": ("admin.wav", wav_bytes(3.0), "audio/wav")},
            data={"title": "Admin", "language": "de", "stt_options": '{"model": "tiny"}'},
            headers=admin_csrf,
        )
        assert admin_upload.status_code == 201, admin_upload.text
        admin_final = wait_for(client, admin_upload.json()["session"]["id"])
        assert admin_final["stt"]["configured"]["model"] == "tiny"

        # Normales Konto: kein Katalog, Vorgabe wird ignoriert (immer auto).
        client.post("/api/auth/logout")
        client.post(
            "/api/auth/login", json={"username": "anna", "password": user_password}
        )
        assert client.get("/api/stt/options").status_code == 403
        user_csrf = {"X-CSRF-Token": client.cookies.get("smemo_csrf") or ""}
        user_upload = client.post(
            "/api/sessions",
            files={"file": ("user.wav", wav_bytes(3.0), "audio/wav")},
            data={
                "title": "User",
                "language": "de",
                "stt_options": '{"model": "large-v3", "device": "cuda"}',
            },
            headers=user_csrf,
        )
        assert user_upload.status_code == 201, user_upload.text
        user_final = wait_for(client, user_upload.json()["session"]["id"])
        assert user_final["stt"]["configured"] == {}
