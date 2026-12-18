"""Aufnahme-Test: nativer Client (simulierte Quelle) -> Backend -> Pipeline.

Prüft den kompletten Live-Pfad ohne Audio-Hardware:
1. startet die API (Mock-Engines) auf einem freien Port
2. erzeugt eine WAV-Datei und speist sie als „Live-Quelle“ in den Client
3. Client streamt PCM-Chunks an `/api/capture/...`
4. prüft Session-Status, Segmente und Sprecher-Labels

    python scripts/verify_client_flow.py
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

import httpx

REPO = Path(__file__).resolve().parents[1]
BACKEND = REPO / "backend"
CLIENT = REPO / "client"


def make_wav(path: Path, seconds: float = 12.0) -> Path:
    import numpy as np

    sample_rate = 16_000
    timeline = np.arange(int(seconds * sample_rate), dtype=np.float32) / sample_rate
    samples = (0.2 * np.sin(2 * np.pi * 220 * timeline) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(samples.tobytes())
    return path


def wait_health(client: httpx.Client, timeout: float = 45.0) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            if client.get("/api/health").json().get("status") == "ok":
                return
        except Exception:  # noqa: BLE001 - Server startet noch
            pass
        time.sleep(0.5)
    raise RuntimeError("API nicht erreichbar.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smemo Client->Backend-Aufnahmetest")
    parser.add_argument("--port", type=int, default=8098)
    args = parser.parse_args(argv)

    base_url = f"http://127.0.0.1:{args.port}"
    server: subprocess.Popen | None = None
    with tempfile.TemporaryDirectory(prefix="smemo-client-flow-") as tmp:
        temp = Path(tmp)
        env = os.environ.copy()
        env.update(
            {
                "SMEMO_MOCK_PIPELINE": "true",
                "SMEMO_STT_ENGINE": "mock",
                "SMEMO_DIARIZATION_ENGINE": "mock",
                "SMEMO_LLM_BACKEND": "mock",
                "SMEMO_DATA_DIR": str(temp / "data"),
                "SMEMO_MODELS_DIR": str(temp / "models"),
                "SMEMO_LOG_LEVEL": "WARNING",
            }
        )
        try:
            server = subprocess.Popen(  # noqa: S603 - feste Argumentliste
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "app.main:create_app",
                    "--factory",
                    "--app-dir",
                    str(BACKEND),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(args.port),
                ],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.STDOUT,
            )
            with httpx.Client(base_url=base_url, timeout=120.0) as client:
                wait_health(client)
                print("[ok] API bereit")

                sys.path.insert(0, str(CLIENT))
                from smemo_client.api import SmemoApiClient
                from smemo_client.recorder import Recorder, RecordOptions

                wav = make_wav(temp / "simulated-input.wav")
                options = RecordOptions(
                    source="split",
                    title="Client-Flow-Test",
                    language="de",
                    chunk_seconds=2.0,
                    block_seconds=0.25,
                    simulate=wav,
                    out_dir=temp / "recordings",
                )
                api = SmemoApiClient(base_url)
                try:
                    summary = Recorder(options, api).run()
                finally:
                    api.close()

                if summary.get("errors"):
                    raise RuntimeError(f"Client meldete Fehler: {summary['errors']}")
                print(
                    f"[ok] Client: {[track['seconds'] for track in summary['tracks']]} s aufgenommen"
                )

                session_id = summary["session_id"]
                deadline = time.time() + 90
                detail: dict = {}
                while time.time() < deadline:
                    detail = client.get(f"/api/sessions/{session_id}").json()
                    if detail["session"]["status"] in {"completed", "failed"}:
                        break
                    time.sleep(0.4)
                session = detail["session"]
                if session["status"] != "completed":
                    raise RuntimeError(f"Pipeline: {session['status']} – {session['error']}")
                if len(detail["segments"]) < 2:
                    raise RuntimeError("Zu wenige Segmente nach Aufnahme.")
                labels = {segment["speaker_label"] for segment in detail["segments"]}
                if "Ich" not in labels:
                    raise RuntimeError(f"Mikrofon-Spur wurde nicht als 'Ich' gelabelt: {labels}")
                print(
                    f"[ok] Pipeline: {len(detail['segments'])} Segmente, "
                    f"Sprecher: {sorted(labels)}"
                )
        except Exception as exc:  # noqa: BLE001 - CLI
            print(f"[FEHLER] {exc}", file=sys.stderr)
            return 1
        finally:
            if server is not None:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()
    print("\nAufnahme-Test erfolgreich.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
