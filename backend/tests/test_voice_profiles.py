"""Regressionen für bestätigte Stimmproben, Zuordnung und Namensvorschläge."""

import numpy as np
import pytest

from app import repository as repo
from app.engines.base import TranscriptSegment
from app.engines.mock import MockEmbedding
from app.pipeline.speaker_groups import ClusterDraft, merge_drafts
from app.pipeline.speakers import AssignedSegment, best_profile_match
from app.profiles import remember_voice


def test_confirmed_samples_are_normalized_and_weighted_and_bad_updates_are_ignored(client):
    ctx = client.app.state.context

    def save(vector, seconds):
        return remember_voice(
            ctx.db, ctx.storage, name="Alex", vector=np.array(vector), sample_seconds=seconds
        )

    first = save([10, 0], 6)
    second = save([0, 5], 2)
    assert second["id"] == first["id"]
    assert second["sample_seconds"] == 8
    expected = np.array([3, 1]) / np.sqrt(10)
    np.testing.assert_allclose(ctx.storage.load_npy(second["embedding_path"]), expected)

    for vector, seconds in [([np.nan, 0], 3), ([0, 0], 3), ([1, 2, 3], 3), ([1, 0], np.inf)]:
        assert save(vector, seconds) is None
    stored = repo.get_profile(ctx.db, first["id"])
    assert stored["sample_seconds"] == 8
    np.testing.assert_allclose(ctx.storage.load_npy(stored["embedding_path"]), expected)


def test_same_name_is_isolated_including_legacy_owner(client):
    ctx = client.app.state.context
    owners = ["alice", "bob", None]
    profiles = [
        remember_voice(ctx.db, ctx.storage, name="Alex", vector=voice, user_id=owner, sample_seconds=2)
        for owner, voice in zip(owners, np.eye(3), strict=True)
    ]
    assert len({p["id"] for p in profiles}) == 3
    for owner, profile in zip(owners, profiles, strict=True):
        assert [p["id"] for p in repo.list_profiles(ctx.db, user_id=owner)] == [profile["id"]]
        assert repo.find_profile_by_name(ctx.db, "alex", user_id=owner)["id"] == profile["id"]


def test_nonfinite_and_tied_scores_never_choose_a_name():
    voice = np.array([1, 0])
    bad = {"id": "x", "name": "X", "embedding": np.array([np.nan, 1])}
    known = {"id": "a", "name": "A", "embedding": voice}
    other = {"id": "b", "name": "B", "embedding": voice}
    assert best_profile_match(bad["embedding"], [known], 0.6) is None
    assert best_profile_match(voice, [bad, known], 0.6)["id"] == "a"
    for profiles in ([known, other], [other, known]):
        assert best_profile_match(voice, profiles, 0.6, include_suggestions=True) is None


@pytest.mark.parametrize("sample_ms, scores", [(3000, [0.63, 0.61]), (900, [1.0])])
def test_close_runner_up_even_below_threshold_or_short_audio_only_suggests(sample_ms, scores):
    profiles = [
        {"id": str(i), "name": str(i), "embedding": np.array([s, np.sqrt(1 - s**2)])}
        for i, s in enumerate(scores)
    ]
    args = (np.array([1, 0]), profiles, 0.62)
    assert best_profile_match(*args, sample_ms=sample_ms) is None
    hint = best_profile_match(*args, sample_ms=sample_ms, include_suggestions=True)
    assert hint["id"] == "0" and hint["suggestion"]


def test_intermediate_voice_does_not_join_incompatible_endpoints():
    drafts = []
    for i, angle in enumerate(np.deg2rad([0, 30, 65])):
        key = str(i)
        segments = [AssignedSegment(TranscriptSegment(i * 3, i * 3 + 3, "Text"), key)]
        vector = np.array([np.cos(angle), np.sin(angle)])
        drafts.append(ClusterDraft("track", "upload", key, segments, vector, voice_sample_ms=3000))
    groups = merge_drafts(drafts, threshold=0.72)
    assert sorted(sorted(d.key for d in group.drafts) for group in groups) == [["0", "1"], ["2"]]


class _SameVoice(MockEmbedding):
    def embed(self, samples, sample_rate):
        return np.array([1, 0], dtype=np.float32)


@pytest.fixture
def recording(client, wav_bytes, wait_for):
    client.app.state.context.engines.embedding = _SameVoice()

    def upload(seconds, speakers=0):
        response = client.post(
            "/api/sessions",
            files={"file": ("test.wav", wav_bytes(seconds), "audio/wav")},
            data={"speakers": speakers, "language": "de"},
        )
        assert response.status_code == 201, response.text
        detail = wait_for(client, response.json()["session"]["id"])
        assert detail["session"]["status"] == "completed", detail["session"].get("error")
        return detail

    return upload


def _assign(client, detail, **payload):
    session = detail["session"]["id"]
    cluster = detail["clusters"][0]["id"]
    result = client.patch(f"/api/sessions/{session}/speakers/{cluster}", json=payload)
    assert result.status_code == 200, result.text
    return result.json()["clusters"][0]


def test_followup_single_segment_and_confirmation_of_short_suggestion(client, recording):
    saved = _assign(client, recording(3), label="Alex", remember=True)
    profile_id = saved["profile_id"]
    assert profile_id

    followup = recording(3)
    assert len(followup["segments"]) == 1
    assert followup["segments"][0]["speaker_label"] == "Alex"
    assert followup["clusters"][0]["profile_id"] == profile_id

    brief = recording(1)
    cluster = brief["clusters"][0]
    assert cluster["profile_id"] is None and cluster["label"] != "Alex"
    assert cluster["suggested_profile_id"] == profile_id
    confirmed = _assign(client, brief, label="Alex", profile_id=profile_id)
    assert confirmed["profile_id"] == profile_id
    assert confirmed["suggested_profile_id"] is None
    assert repo.get_profile(client.app.state.context.db, profile_id)["sample_seconds"] == 3


def test_short_sample_can_be_named_but_not_learned(client, recording):
    cluster = _assign(client, recording(1), label="Alex", remember=True)
    assert cluster["label"] == "Alex" and cluster["profile_id"] is None
    assert client.get("/api/profiles").json()["profiles"] == []


def test_explicit_speaker_count_preserves_two_clusters_without_duplicate_names(client, recording):
    saved = _assign(client, recording(3), label="Alex", remember=True)
    clusters = recording(14, speakers=2)["clusters"]
    assert len(clusters) == 2
    assert all(c["profile_id"] is None for c in clusters)
    assert all(c["suggested_profile_id"] == saved["profile_id"] for c in clusters)
