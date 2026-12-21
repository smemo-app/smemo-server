"""KI-Nachbearbeitung der Sprecher (Namen/Rollen, Zusammenführen)."""

from __future__ import annotations

import json

import numpy as np


# --- Reine Parser-/Auflösungslogik ------------------------------------------

def test_parse_refinement_filters_and_clamps() -> None:
    from app.pipeline.postprocess import parse_refinement

    response = (
        "```json\n"
        '{"speakers": ['
        '{"key": "s1", "name": "Sophie", "role": "Kurs Teilnehmerin", "confidence": 95},'
        '{"key": "S9", "name": "Unbekannt", "confidence": 0.5},'
        '{"key": "S2", "name": "", "role": "", "confidence": 0.9}],'
        '"merges": [{"from": "S2", "to": "S1", "confidence": 0.8},'
        '{"from": "S1", "to": "S1", "confidence": 0.9}]}\n'
        "```"
    )
    result = parse_refinement(response, {"S1", "S2"})
    assert len(result.speakers) == 1
    assert result.speakers[0]["key"] == "S1"
    assert result.speakers[0]["name"] == "Sophie"
    assert result.speakers[0]["confidence"] == 0.95
    assert result.merges == [{"from": "S2", "to": "S1", "confidence": 0.8}]


def test_parse_refinement_missing_confidence_is_zero() -> None:
    from app.pipeline.postprocess import parse_refinement

    result = parse_refinement('{"speakers": [{"key": "S1", "name": "Anna"}]}', {"S1"})
    assert result.speakers[0]["name"] == "Anna"
    assert result.speakers[0]["confidence"] == 0.0


def test_parse_refinement_ignores_broken_json() -> None:
    from app.pipeline.postprocess import parse_refinement

    assert parse_refinement("kein JSON hier", {"S1"}).empty


def test_parse_refinement_reassignments() -> None:
    from app.pipeline.postprocess import parse_refinement

    response = json.dumps(
        {
            "reassign": [
                {"line": 2, "to": "S2", "confidence": 0.9},
                {"line": 99, "to": "S1", "confidence": 0.9},
                {"line": 1, "to": "S9", "confidence": 0.9},
            ]
        }
    )
    result = parse_refinement(response, {"S1", "S2"}, line_count=5)
    assert result.reassignments == [{"line": 2, "to": "S2", "confidence": 0.9}]


def test_analyze_speakers_llm_maps_line_to_segment(settings) -> None:
    import asyncio

    from app.pipeline.postprocess import analyze_speakers_llm

    router = _FakeRouter(json.dumps({"reassign": [{"line": 2, "to": "S2", "confidence": 0.9}]}))
    result = asyncio.run(
        analyze_speakers_llm(
            router,
            settings,
            rows=[
                {"id": 11, "speaker_key": "S1", "text": "Hallo"},
                {"id": 12, "speaker_key": "S1", "text": "Welt"},
            ],
            clusters=[{"cluster_key": "S1"}, {"cluster_key": "S2"}],
        )
    )
    assert result.reassignments == [{"segment_id": 12, "to": "S2", "confidence": 0.9}]


def test_resolve_postprocess_overrides(settings) -> None:
    from app.stt import parse_overrides, resolve_options

    overrides = parse_overrides(
        json.dumps(
            {
                "postprocess_speakers": True,
                "postprocess_model": "qwen2.5:7b",
                "postprocess_provider": "local",
                "postprocess_min_confidence": 55,
            }
        )
    )
    options = resolve_options(settings, overrides)
    assert options.postprocess_speakers is True
    assert options.postprocess_model == "qwen2.5:7b"
    assert options.postprocess_provider == "local"
    assert options.postprocess_min_confidence == 55


def test_persist_config_values(tmp_path, monkeypatch) -> None:
    from app.config import persist_config_values

    target = tmp_path / "config.json"
    target.write_text('{"whisper_model": "small"}', encoding="utf-8")
    monkeypatch.setenv("SMEMO_CONFIG_FILE", str(target))
    path = persist_config_values({"stt_postprocess_model": "qwen2.5:7b"})
    assert path == target
    data = json.loads(target.read_text(encoding="utf-8"))
    assert data["stt_postprocess_model"] == "qwen2.5:7b"
    assert data["whisper_model"] == "small"


class _FakeRouter:
    def __init__(self, response: str = "", url: str = "") -> None:
        self.response = response
        self._url = url

    def info(self, provider=None):
        import types

        return types.SimpleNamespace(url=self._url, default_model="fake")

    def default_model(self, provider=None) -> str:
        return "fake"

    async def chat(self, messages, *, provider=None, model=None, **kwargs) -> str:
        return self.response


def test_analyze_speakers_llm(settings) -> None:
    import asyncio

    from app.pipeline.postprocess import analyze_speakers_llm

    router = _FakeRouter(
        json.dumps(
            {
                "speakers": [
                    {"key": "S1", "name": "Sophie", "role": "Kurs Teilnehmerin", "confidence": 0.9}
                ]
            }
        )
    )
    result = asyncio.run(
        analyze_speakers_llm(
            router,
            settings,
            rows=[{"speaker_key": "S1", "text": "Hallo"}, {"speaker_key": "S2", "text": "Hi"}],
            clusters=[{"cluster_key": "S1"}, {"cluster_key": "S2"}],
        )
    )
    assert result.speakers[0]["name"] == "Sophie"


def test_analyze_speakers_llm_blocks_remote(settings) -> None:
    import asyncio

    from app.pipeline.postprocess import analyze_speakers_llm

    router = _FakeRouter('{"speakers": []}', url="https://remote.example/api")
    result = asyncio.run(
        analyze_speakers_llm(
            router,
            settings,
            rows=[{"speaker_key": "S1", "text": "Hallo"}],
            clusters=[{"cluster_key": "S1"}],
        )
    )
    assert result.empty
    assert result.notice, "Blockier-Grund sollte für die UI gesetzt sein"


def test_settings_patch_enables_speaker_postprocess_at_runtime(
    client, wav_bytes, wait_for
) -> None:
    """Global per PATCH aktiviert -> wirkt sofort in der Pipeline (ohne Neustart)."""
    client.app.state.context.engines.embedding = _DistinctEmbedding()
    _install_llm(
        client,
        {
            "speakers": [
                {"key": "S1", "name": "Sophie", "role": "Kursleitung", "confidence": 0.95}
            ],
            "merges": [],
        },
    )
    response = client.patch(
        "/api/settings",
        json={"stt_postprocess_speakers": True, "stt_postprocess_min_confidence": 80},
    )
    assert response.status_code == 200, response.text
    # Der laufende Runner muss die Änderung sehen (kein Neustart nötig).
    assert client.app.state.context.runner.settings.stt_postprocess_speakers is True

    # Upload OHNE session-eigene stt_options -> globale Einstellung greift.
    upload = client.post(
        "/api/sessions",
        files={"file": ("meeting.wav", wav_bytes(16.0), "audio/wav")},
        data={"title": "Runtime-Settings", "language": "de"},
    )
    assert upload.status_code == 201, upload.text
    session_id = upload.json()["session"]["id"]
    final = wait_for(client, session_id)
    assert final["session"]["status"] == "completed", final["session"].get("error")
    clusters = {item["cluster_key"]: item for item in final["clusters"]}
    assert clusters["S1"]["label"] == "Sophie"


# --- End-to-End über die Pipeline -------------------------------------------

class _DistinctEmbedding:
    """Jede Stimme bekommt ein klar unterscheidbares Embedding (Cluster bleiben getrennt)."""

    name = "test-distinct"

    def __init__(self) -> None:
        self.calls = 0

    def status(self):
        from app.engines.base import EngineStatus

        return EngineStatus(self.name, True, "distinct", "embedding")

    def embed(self, samples: np.ndarray, sample_rate: int):
        self.calls += 1
        vector = np.zeros(8, dtype=np.float32)
        vector[self.calls % 8] = 1.0
        return vector


class _FakeLLMClient:
    base_url = ""
    default_model = "fake"

    def __init__(self, payload: dict) -> None:
        self.payload = payload

    async def chat(self, messages, *, model=None, temperature=None, num_ctx=None) -> str:
        return json.dumps(self.payload)

    async def list_models(self) -> list[str]:
        return []

    async def health(self):
        from app.llm import LLMStatus

        return LLMStatus("mock", True, "fake")

    async def aclose(self) -> None:
        return None


def _install_llm(client, payload: dict) -> None:
    context = client.app.state.context
    context.llm.clients["mock"] = _FakeLLMClient(payload)


def _upload(client, wav_bytes, stt_options: dict, speakers: int = 0) -> str:
    data = {
        "title": "KI-Nachbearbeitung",
        "language": "de",
        "stt_options": json.dumps(stt_options),
    }
    if speakers:
        data["speakers"] = str(speakers)
    response = client.post(
        "/api/sessions",
        files={"file": ("meeting.wav", wav_bytes(16.0), "audio/wav")},
        data=data,
    )
    assert response.status_code == 201, response.text
    return response.json()["session"]["id"]


def test_speaker_postprocess_applies_confident_and_suggests_rest(
    client, wav_bytes, wait_for
) -> None:
    client.app.state.context.engines.embedding = _DistinctEmbedding()
    _install_llm(
        client,
        {
            "speakers": [
                {"key": "S1", "name": "Sophie", "role": "Kurs Teilnehmerin", "confidence": 0.95},
                {"key": "S2", "name": "Tom", "role": "Kursleitung", "confidence": 0.4},
            ],
            "merges": [],
        },
    )
    session_id = _upload(
        client,
        wav_bytes,
        {"postprocess_speakers": True, "postprocess_min_confidence": 80},
    )
    final = wait_for(client, session_id)
    assert final["session"]["status"] == "completed", final["session"].get("error")

    clusters = {item["cluster_key"]: item for item in final["clusters"]}
    # Sicher genug -> automatisch übernommen.
    assert clusters["S1"]["label"] == "Sophie"
    assert clusters["S1"]["role"] == "Kurs Teilnehmerin"
    # Unter der Schwelle -> nur Vorschlag.
    assert clusters["S2"]["suggested_label"] == "Tom"
    assert clusters["S2"]["suggestion_confidence"] == 40
    assert clusters["S2"]["label"] != "Tom"


def test_speaker_postprocess_merge_suggestion_and_apply(client, wav_bytes, wait_for) -> None:
    client.app.state.context.engines.embedding = _DistinctEmbedding()
    _install_llm(
        client,
        {"speakers": [], "merges": [{"from": "S2", "to": "S1", "confidence": 0.3}]},
    )
    session_id = _upload(
        client,
        wav_bytes,
        {"postprocess_speakers": True, "postprocess_min_confidence": 80},
    )
    final = wait_for(client, session_id)
    assert final["session"]["status"] == "completed", final["session"].get("error")
    assert len(final["merge_suggestions"]) == 1
    suggestion = final["merge_suggestions"][0]
    assert suggestion["source_key"] == "S2"
    assert suggestion["target_key"] == "S1"
    # Vorschlag verwerfen -> verschwindet aus der Session.
    dismiss = client.delete(
        f"/api/sessions/{session_id}/speaker-merge-suggestions/{suggestion['id']}"
    )
    assert dismiss.status_code == 204, dismiss.text
    assert client.get(f"/api/sessions/{session_id}").json()["merge_suggestions"] == []


def test_speaker_postprocess_merge_is_applied_when_confident(
    client, wav_bytes, wait_for
) -> None:
    client.app.state.context.engines.embedding = _DistinctEmbedding()
    _install_llm(
        client,
        {"speakers": [], "merges": [{"from": "S2", "to": "S1", "confidence": 0.95}]},
    )
    session_id = _upload(
        client,
        wav_bytes,
        {"postprocess_speakers": True, "postprocess_min_confidence": 80},
    )
    final = wait_for(client, session_id)
    assert final["session"]["status"] == "completed", final["session"].get("error")
    assert final["merge_suggestions"] == []
    keys = {item["cluster_key"] for item in final["clusters"]}
    assert keys == {"S1"}
    assert {segment["speaker_key"] for segment in final["segments"]} == {"S1"}


def test_speaker_postprocess_merge_needs_higher_threshold(
    client, wav_bytes, wait_for
) -> None:
    """Zwischen allgemeiner und Merge-Schwelle wird nur vorgeschlagen, nicht gemergt."""
    client.app.state.context.engines.embedding = _DistinctEmbedding()
    # 0.85 liegt über ``postprocess_min_confidence`` (80), aber unter der
    # Merge-Schwelle (92) -> kein automatisches Zusammenführen.
    _install_llm(
        client,
        {"speakers": [], "merges": [{"from": "S2", "to": "S1", "confidence": 0.85}]},
    )
    session_id = _upload(
        client,
        wav_bytes,
        {"postprocess_speakers": True, "postprocess_min_confidence": 80},
    )
    final = wait_for(client, session_id)
    assert final["session"]["status"] == "completed", final["session"].get("error")
    assert {item["cluster_key"] for item in final["clusters"]} == {"S1", "S2"}
    assert len(final["merge_suggestions"]) == 1
    assert final["merge_suggestions"][0]["confidence"] == 85


def test_speaker_postprocess_merge_respects_speaker_count(
    client, wav_bytes, wait_for
) -> None:
    """Trotz sicherer Merge-Vorgabe wird nicht unter die Nutzer-Sprecherzahl gemergt."""
    client.app.state.context.engines.embedding = _DistinctEmbedding()
    _install_llm(
        client,
        {"speakers": [], "merges": [{"from": "S2", "to": "S1", "confidence": 0.99}]},
    )
    # Nutzer gibt 3 Personen vor -> Mock-Diarization liefert S1, S2, S3.
    session_id = _upload(
        client,
        wav_bytes,
        {"postprocess_speakers": True, "postprocess_min_confidence": 80},
        speakers=3,
    )
    final = wait_for(client, session_id)
    assert final["session"]["status"] == "completed", final["session"].get("error")
    keys = {item["cluster_key"] for item in final["clusters"]}
    # Kein Merge unter die vorgegebenen 3 Personen.
    assert keys == {"S1", "S2", "S3"}
    # Der sichere Merge wird als Vorschlag angeboten, aber nicht angewendet.
    assert len(final["merge_suggestions"]) == 1
    assert final["merge_suggestions"][0]["confidence"] == 99


class _ReassignAllLLMClient:
    base_url = ""
    default_model = "fake"

    def __init__(self, from_key: str = "S1", to_key: str = "S2", confidence: float = 0.95) -> None:
        self.from_key = from_key
        self.to_key = to_key
        self.confidence = confidence

    async def chat(self, messages, *, model=None, temperature=None, num_ctx=None) -> str:
        import re

        user = next((m.content for m in messages if m.role == "user"), "")
        pattern = r"^\[(\d+)\]\s+" + re.escape(self.from_key) + r":"
        entries = [
            {"line": int(match.group(1)), "to": self.to_key, "confidence": self.confidence}
            for match in re.finditer(pattern, user, re.M)
        ]
        return json.dumps({"reassign": entries})

    async def list_models(self) -> list[str]:
        return []

    async def health(self):
        from app.llm import LLMStatus

        return LLMStatus("mock", True, "fake")

    async def aclose(self) -> None:
        return None


def test_speaker_postprocess_reassigns_segments(client, wav_bytes, wait_for) -> None:
    client.app.state.context.engines.embedding = _DistinctEmbedding()
    client.app.state.context.llm.clients["mock"] = _ReassignAllLLMClient()
    session_id = _upload(
        client,
        wav_bytes,
        {"postprocess_speakers": True, "postprocess_min_confidence": 80},
    )
    final = wait_for(client, session_id)
    assert final["session"]["status"] == "completed", final["session"].get("error")
    assert {segment["speaker_key"] for segment in final["segments"]} == {"S2"}
    assert {item["cluster_key"] for item in final["clusters"]} == {"S2"}


def test_speaker_postprocess_reassign_suggestion(client, wav_bytes, wait_for) -> None:
    client.app.state.context.engines.embedding = _DistinctEmbedding()
    client.app.state.context.llm.clients["mock"] = _ReassignAllLLMClient(confidence=0.3)
    session_id = _upload(
        client,
        wav_bytes,
        {"postprocess_speakers": True, "postprocess_min_confidence": 80},
    )
    final = wait_for(client, session_id)
    assert final["session"]["status"] == "completed", final["session"].get("error")
    assert final["segment_suggestions"], "Es sollte mindestens ein Vorschlag entstehen"
    assert final["segment_suggestions"][0]["target_key"] == "S2"
    # Unter der Schwelle -> nichts automatisch umgeordnet (beide Stimmen bleiben).
    assert {segment["speaker_key"] for segment in final["segments"]} == {"S1", "S2"}


def test_settings_patch_postprocess_fields(client) -> None:
    response = client.patch(
        "/api/settings",
        json={
            "stt_postprocess_speakers": True,
            "stt_postprocess_model": "qwen2.5:7b",
            "stt_postprocess_provider": "local",
            "stt_postprocess_min_confidence": 65,
        },
    )
    assert response.status_code == 200, response.text
    changed = response.json()["changed"]
    assert "stt_postprocess_speakers" in changed
    assert "stt_postprocess_model" in changed
    info = client.get("/api/system/info").json()
    assert info["config"]["stt_postprocess_model"] == "qwen2.5:7b"
    assert info["config"]["stt_postprocess_min_confidence"] == 65
