"""End-to-End-Pipeline: Upload -> STT -> Diarization -> Segmente -> Export."""

from __future__ import annotations

import numpy as np

from app.engines.base import EngineStatus


class _DistinctEmbedding:
    """Test-Engine: jede Stimme bekommt ein klar unterscheidbares Embedding."""

    name = "test-distinct"

    def __init__(self) -> None:
        self.calls = 0

    def status(self) -> EngineStatus:
        return EngineStatus(self.name, True, "Test-Embedding (distinkt)", "embedding")

    def embed(self, samples: np.ndarray, sample_rate: int) -> np.ndarray | None:
        self.calls += 1
        vector = np.zeros(8, dtype=np.float32)
        vector[self.calls % 8] = 1.0
        return vector


class _SameVoiceEmbedding:
    """Test-Engine: alle Abschnitte klingen gleich -> Cluster müssen verschmelzen."""

    name = "test-same"

    def status(self) -> EngineStatus:
        return EngineStatus(self.name, True, "Test-Embedding (gleich)", "embedding")

    def embed(self, samples: np.ndarray, sample_rate: int) -> np.ndarray | None:
        return np.array([1.0, 0.0, 0.0, 0.0], dtype=np.float32)


def _use_embedding(client, engine) -> None:
    client.app.state.context.engines.embedding = engine


def _upload(
    client,
    wav_bytes,
    seconds: float = 14.0,
    title: str = "Test-Meeting",
    embedding=None,
) -> dict:
    if embedding is not None:
        _use_embedding(client, embedding)
    response = client.post(
        "/api/sessions",
        files={"file": ("meeting.wav", wav_bytes(seconds), "audio/wav")},
        data={"title": title, "language": "de"},
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_upload_pipeline_completes(client, wav_bytes, wait_for) -> None:
    created = _upload(client, wav_bytes, embedding=_DistinctEmbedding())
    session_id = created["session"]["id"]
    assert int(created["session"]["progress"]) < 100
    final = wait_for(client, session_id)
    session = final["session"]

    assert session["status"] == "completed", session.get("error")
    assert session["duration_ms"] > 10_000
    assert session["diarization_used"] == 1
    assert session["progress"] == 100
    assert len(final["segments"]) >= 3
    labels = {segment["speaker_label"] for segment in final["segments"]}
    assert "Sprecher 1" in labels
    assert "Sprecher 2" in labels
    assert final["clusters"], "Cluster sollten für erkannte Sprecher entstehen"


def test_similar_voices_are_merged_to_one_speaker(client, wav_bytes, wait_for) -> None:
    """Gleiche Stimme in mehreren Clustern -> eine Person (neue Gruppierung)."""
    created = _upload(client, wav_bytes, embedding=_SameVoiceEmbedding())
    session_id = created["session"]["id"]
    final = wait_for(client, session_id)
    assert final["session"]["status"] == "completed", final["session"].get("error")
    labels = {segment["speaker_label"] for segment in final["segments"]}
    assert labels == {"Sprecher 1"}



def test_audio_and_export_endpoints(client, wav_bytes, wait_for) -> None:
    created = _upload(client, wav_bytes, seconds=8.0, title="Export-Test")
    session_id = created["session"]["id"]
    wait_for(client, session_id)

    audio = client.get(f"/api/sessions/{session_id}/audio")
    assert audio.status_code == 200
    assert audio.headers["content-type"].startswith("audio/wav")
    assert audio.content[:4] == b"RIFF"

    markdown = client.get(f"/api/sessions/{session_id}/export?format=markdown")
    assert markdown.status_code == 200
    assert "## Transkript" in markdown.text
    assert "Export-Test" in markdown.text

    srt = client.get(f"/api/sessions/{session_id}/export?format=srt")
    assert srt.status_code == 200
    assert "-->" in srt.text

    as_json = client.get(f"/api/sessions/{session_id}/export?format=json")
    payload = as_json.json()
    assert payload["session"]["id"] == session_id
    assert payload["segments"]

    text = client.get(f"/api/sessions/{session_id}/export?format=text")
    assert text.status_code == 200

    pdf = client.get(f"/api/sessions/{session_id}/export?format=pdf")
    assert pdf.status_code == 200
    assert pdf.headers["content-type"] == "application/pdf"
    assert pdf.content.startswith(b"%PDF-1.4")
    assert "attachment" in pdf.headers["content-disposition"]

    # Stufe 2: Die Audiodatei liegt verschlüsselt auf der Platte, wird aber
    # über den Endpunkt als gültige WAV ausgeliefert.
    ctx = client.app.state.context
    track = ctx.db.query_one("SELECT wav_path FROM tracks WHERE session_id = ?", (session_id,))
    assert track and track["wav_path"]
    assert ctx.storage.is_sealed(ctx.storage.resolve(track["wav_path"]))
    assert ctx.storage.plain_path(ctx.storage.resolve(track["wav_path"])).read_bytes()[:4] == b"RIFF"

    invalid = client.get(f"/api/sessions/{session_id}/export?format=docx")
    assert invalid.status_code == 400


def test_speaker_rename_updates_segments(client, wav_bytes, wait_for) -> None:
    created = _upload(client, wav_bytes, embedding=_DistinctEmbedding())
    session_id = created["session"]["id"]
    final = wait_for(client, session_id)
    cluster = final["clusters"][0]

    response = client.patch(
        f"/api/sessions/{session_id}/speakers/{cluster['id']}", json={"label": "Alex"}
    )
    assert response.status_code == 200, response.text
    updated = response.json()
    labels = {segment["speaker_label"] for segment in updated["segments"]}
    assert "Alex" in labels


def test_speaker_rename_can_remember_voice(client, wav_bytes, wait_for) -> None:
    created = _upload(client, wav_bytes, embedding=_DistinctEmbedding())
    session_id = created["session"]["id"]
    final = wait_for(client, session_id)
    cluster = final["clusters"][0]

    response = client.patch(
        f"/api/sessions/{session_id}/speakers/{cluster['id']}",
        json={"label": "Alex", "remember": True},
    )
    assert response.status_code == 200, response.text
    profile_ids = {item["profile_id"] for item in response.json()["clusters"] if item["profile_id"]}
    assert profile_ids, "Sprecher sollte mit einem Voice-Profil verknüpft sein"

    profiles = client.get("/api/profiles").json()["profiles"]
    assert any(profile["name"] == "Alex" for profile in profiles)


def test_segment_speaker_can_be_reassigned(client, wav_bytes, wait_for) -> None:
    created = _upload(client, wav_bytes, embedding=_DistinctEmbedding())
    session_id = created["session"]["id"]
    final = wait_for(client, session_id)
    segments = final["segments"]
    clusters = final["clusters"]
    target_cluster = clusters[1]
    segment = segments[0]

    response = client.patch(
        f"/api/sessions/{session_id}/segments/{segment['id']}",
        json={"cluster_id": target_cluster["id"]},
    )
    assert response.status_code == 200, response.text
    updated = next(
        item for item in response.json()["segments"] if item["id"] == segment["id"]
    )
    assert updated["speaker_key"] == target_cluster["cluster_key"]
    assert updated["speaker_label"] == target_cluster["label"]

    # Unbekannter Sprecher -> 404
    missing = client.patch(
        f"/api/sessions/{session_id}/segments/{segment['id']}",
        json={"cluster_id": "f" * 32},
    )
    assert missing.status_code == 404


def test_reassigned_segments_drop_the_empty_voice(client, wav_bytes, wait_for) -> None:
    """Nach dem vollständigen Umhängen bleibt keine verwaiste Stimme in der Liste."""
    created = _upload(client, wav_bytes, embedding=_DistinctEmbedding())
    session_id = created["session"]["id"]
    final = wait_for(client, session_id)
    source, target = final["clusters"][0], final["clusters"][1]
    source_key = source["cluster_key"]

    own = [segment for segment in final["segments"] if segment["speaker_key"] == source_key]
    assert own, "Testaufbau braucht Abschnitte der Quellstimme"
    for segment in own:
        response = client.patch(
            f"/api/sessions/{session_id}/segments/{segment['id']}",
            json={"cluster_id": target["id"]},
        )
        assert response.status_code == 200, response.text

    updated = response.json()
    keys = {item["cluster_key"] for item in updated["clusters"]}
    assert source_key not in keys
    assert target["cluster_key"] in keys
    assert all(segment["speaker_key"] == target["cluster_key"] for segment in updated["segments"])


def test_speakers_can_be_merged(client, wav_bytes, wait_for) -> None:
    created = _upload(client, wav_bytes, embedding=_DistinctEmbedding())
    session_id = created["session"]["id"]
    final = wait_for(client, session_id)
    source, target = final["clusters"][0], final["clusters"][1]

    response = client.post(
        f"/api/sessions/{session_id}/speakers/merge",
        json={"source_cluster_id": source["id"], "target_cluster_id": target["id"]},
    )
    assert response.status_code == 200, response.text
    updated = response.json()
    assert all(segment["speaker_key"] == target["cluster_key"] for segment in updated["segments"])
    assert source["label"] not in {segment["speaker_label"] for segment in updated["segments"]}
    assert {item["cluster_key"] for item in updated["clusters"]} == {target["cluster_key"]}

    same = client.post(
        f"/api/sessions/{session_id}/speakers/merge",
        json={"source_cluster_id": target["id"], "target_cluster_id": target["id"]},
    )
    assert same.status_code == 400


def test_reprocess_and_delete(client, wav_bytes, wait_for) -> None:
    created = _upload(client, wav_bytes, seconds=6.0)
    session_id = created["session"]["id"]
    wait_for(client, session_id)

    reprocess = client.post(f"/api/sessions/{session_id}/reprocess")
    assert reprocess.status_code == 202
    wait_for(client, session_id)

    delete = client.delete(f"/api/sessions/{session_id}")
    assert delete.status_code == 204
    assert client.get(f"/api/sessions/{session_id}").status_code == 404


def test_unknown_session_returns_404(client) -> None:
    assert client.get("/api/sessions/" + "a" * 32).status_code == 404
    assert client.get("/api/sessions/../../etc").status_code == 404


def test_health_and_pages(client) -> None:
    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    for path in ("/", "/settings", "/login"):
        response = client.get(path)
        assert response.status_code == 200, path
        assert "text/html" in response.headers["content-type"]

    # Security-Header werden gesetzt
    assert response.headers["x-content-type-options"] == "nosniff"
    assert "frame-ancestors 'none'" in response.headers["content-security-policy"]


def test_speaker_role_is_local_sealed_and_removable(client, wav_bytes, wait_for):
    sid = _upload(client, wav_bytes, embedding=_DistinctEmbedding())["session"]["id"]
    cluster = wait_for(client, sid)["clusters"][0]
    path = f"/api/sessions/{sid}/speakers/{cluster['id']}"
    assert cluster["role"] == ""
    assert client.patch(path, json={"label": "Anna", "role": "a" * 81}).status_code == 422
    assert client.patch(path, json={"label": "  "}).status_code == 422
    response = client.patch(path, json={
        "label": "Anna", "role": " Leitung ", "remember": True,
    })
    current = response.json()["clusters"][0]
    assert current["role"] == "Leitung" and current["label"] == "Anna"
    assert client.get("/api/profiles").json()["profiles"][0]["name"] == "Anna"
    raw = client.app.state.context.db.query_one(
        "SELECT role FROM speaker_clusters WHERE id = ?", (cluster["id"],)
    )["role"]
    assert raw.startswith("{") and "Leitung" not in raw

    renamed = client.patch(path, json={"label": "Ann"}).json()
    assert renamed["clusters"][0]["profile_id"] == current["profile_id"]
    assert any(s["speaker_label"] == "Ann · Leitung" for s in renamed["segments"])
    cleared = client.patch(path, json={"label": "Ann", "role": "", "profile_id": None}).json()
    assert cleared["clusters"][0]["role"] == ""
    assert cleared["clusters"][0]["profile_id"] is None
    assert any(s["speaker_label"] == "Ann" for s in cleared["segments"])


def test_segment_and_merge_adopt_target_role(client, wav_bytes, wait_for):
    sid = _upload(client, wav_bytes, embedding=_DistinctEmbedding())["session"]["id"]
    data = wait_for(client, sid)
    source, target = data["clusters"][:2]
    base = f"/api/sessions/{sid}"
    client.patch(base + "/speakers/" + target["id"], json={"label": "Ali", "role": "Gast"})
    segment = next(s for s in data["segments"] if s["speaker_key"] == source["cluster_key"])
    assigned = client.patch(
        base + "/segments/" + str(segment["id"]), json={"cluster_id": target["id"]}
    ).json()
    assert next(s for s in assigned["segments"] if s["id"] == segment["id"])["speaker_label"] == "Ali · Gast"
    merged = client.post(base + "/speakers/merge", json={
        "source_cluster_id": source["id"], "target_cluster_id": target["id"],
    }).json()
    assert {s["speaker_label"] for s in merged["segments"]} == {"Ali · Gast"}
    assert merged["clusters"][0]["role"] == "Gast"
