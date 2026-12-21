"""Einstellungen: RAG-Embedding- und SST-Modell im Web ändern.

Beide Modelle sind jetzt in den Einstellungen wählbar:
- RAG/Embedding-Modell (``rag_embedding_model``)
- Transkriptions-Modell (``whisper_model``, SST)
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import Settings
from app.main import create_app


def _settings(tmp_path: Path, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "data_dir": tmp_path / "data",
        "models_dir": tmp_path / "models",
        "stt_engine": "mock",
        "diarization_engine": "mock",
        "llm_backend": "mock",
        "multi_user": False,
        "log_file": "off",
    }
    values.update(overrides)
    return Settings(**values)


def test_settings_page_has_rag_and_stt_model_selectors(tmp_path: Path) -> None:
    """Die Auswahlfelder für RAG- und SST-Modell sind in der Seite verdrahtet."""
    settings = _settings(tmp_path)

    with TestClient(create_app(settings)) as client:
        page = client.get("/settings")

    assert page.status_code == 200
    assert 'id="rag-embedding-model"' in page.text
    assert 'id="rag-embedding-save"' in page.text
    assert 'id="stt-model-form"' in page.text
    assert 'id="stt-model"' in page.text


def test_patch_rag_embedding_model(tmp_path: Path) -> None:
    """Embedding-Modell lässt sich per PATCH ändern (sofort wirksam)."""
    settings = _settings(tmp_path)

    with TestClient(create_app(settings)) as client:
        response = client.patch(
            "/api/settings", json={"rag_embedding_model": "mxbai-embed-large"}
        )
        assert response.status_code == 200, response.text
        assert "rag_embedding_model" in response.json()["changed"]
        info = client.get("/api/system/info").json()
        assert info["config"]["rag_embedding_model"] == "mxbai-embed-large"


def test_patch_whisper_model(tmp_path: Path) -> None:
    """SST-Modell (Whisper) lässt sich per PATCH ändern."""
    settings = _settings(tmp_path)

    with TestClient(create_app(settings)) as client:
        response = client.patch("/api/settings", json={"whisper_model": "medium"})
        assert response.status_code == 200, response.text
        assert "whisper_model" in response.json()["changed"]
        info = client.get("/api/system/info").json()
        assert info["config"]["whisper_model"] == "medium"


def test_transcription_page_has_no_model_selector(tmp_path: Path) -> None:
    """Das Modell ist global – die Aufnahmeseite bietet keine Auswahl mehr an."""
    settings = _settings(tmp_path)

    with TestClient(create_app(settings)) as client:
        page = client.get("/")

    assert page.status_code == 200
    # Die erweiterte STT-Vorgabe bleibt, aber ohne Modellauswahl.
    assert 'id="stt-details"' in page.text
    assert 'id="stt-model"' not in page.text


def test_settings_page_has_stt_live_model_and_recommendation(tmp_path: Path) -> None:
    """Live-Vorschau-Modell und Hardware-Empfehlung sind in der Seite verdrahtet."""
    settings = _settings(tmp_path)

    with TestClient(create_app(settings)) as client:
        page = client.get("/settings")

    assert page.status_code == 200
    assert 'id="stt-live-model"' in page.text
    assert 'id="stt-recommendation"' in page.text


def test_patch_whisper_live_model(tmp_path: Path) -> None:
    """Live-Vorschau-Modell lässt sich per PATCH ändern (leer = Hauptmodell)."""
    settings = _settings(tmp_path)

    with TestClient(create_app(settings)) as client:
        response = client.patch(
            "/api/settings", json={"whisper_live_model": "tiny"}
        )
        assert response.status_code == 200, response.text
        assert "whisper_live_model" in response.json()["changed"]
        info = client.get("/api/system/info").json()
        assert info["config"]["whisper_live_model"] == "tiny"

        # Leerer Wert schaltet wieder auf das Hauptmodell zurück.
        cleared = client.patch("/api/settings", json={"whisper_live_model": ""})
        assert cleared.status_code == 200, cleared.text
        assert "whisper_live_model" in cleared.json()["changed"]
        info = client.get("/api/system/info").json()
        assert info["config"]["whisper_live_model"] == ""


def test_stt_catalog_exposes_recommendation(tmp_path: Path) -> None:
    """Der STT-Katalog nennt das hardware-basiert empfohlene Modell."""
    settings = _settings(tmp_path)

    with TestClient(create_app(settings)) as client:
        data = client.get("/api/stt/options").json()

    assert data["recommended_model"] in (
        "tiny",
        "base",
        "small",
        "medium",
        "large-v3",
    )
    assert data["configured_model"] == "small"
