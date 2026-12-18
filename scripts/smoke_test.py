"""End-to-End-Smoke-Test: Health, Upload, Export, Capture (ohne Audio-Hardware).

    python scripts/smoke_test.py --start-server      # startet die API selbst (Mock-Engines)
    python scripts/smoke_test.py                     # testet laufende Instanz auf :8080
    python scripts/smoke_test.py --api http://127.0.0.1:8080

Exit-Code 0 = alle Checks grün, 1 = Fehler.
"""

from __future__ import annotations

import argparse
import math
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


def make_wav(path: Path, seconds: float = 14.0, freq: float = 220.0, rate: int = 16_000) -> Path:
    import numpy as np

    timeline = np.arange(int(seconds * rate), dtype=np.float32) / rate
    samples = (0.2 * np.sin(2 * math.pi * freq * timeline) * 32767).astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(rate)
        handle.writeframes(samples.tobytes())
    return path


def make_pcm(seconds: float = 4.0, freq: float = 300.0, rate: int = 16_000) -> bytes:
    import numpy as np

    timeline = np.arange(int(seconds * rate), dtype=np.float32) / rate
    return (0.2 * np.sin(2 * math.pi * freq * timeline) * 32767).astype("<i2").tobytes()


def wait_health(client: httpx.Client, timeout: float = 45.0) -> dict:
    deadline = time.time() + timeout
    last_error = "unbekannt"
    while time.time() < deadline:
        try:
            response = client.get("/api/health")
            if response.status_code == 200 and response.json().get("status") == "ok":
                return response.json()
            last_error = f"HTTP {response.status_code}"
        except httpx.HTTPError as exc:
            last_error = str(exc)
        time.sleep(0.5)
    raise RuntimeError(f"API nicht erreichbar: {last_error}")


def wait_session(client: httpx.Client, session_id: str, timeout: float = 90.0) -> dict:
    deadline = time.time() + timeout
    detail: dict = {}
    while time.time() < deadline:
        response = client.get(f"/api/sessions/{session_id}")
        response.raise_for_status()
        detail = response.json()
        if detail["session"]["status"] in {"completed", "failed"}:
            return detail
        time.sleep(0.4)
    raise RuntimeError(f"Session {session_id} wurde nicht fertig: {detail}")


def run_checks(client: httpx.Client, temp: Path) -> None:
    health = wait_health(client)
    print(f"[ok] Health: status={health['status']}")

    wav = make_wav(temp / "smoke-14s.wav")
    with wav.open("rb") as handle:
        response = client.post(
            "/api/sessions",
            files={"file": (wav.name, handle, "audio/wav")},
            data={"title": "Smoke Upload", "language": "de"},
        )
    response.raise_for_status()
    session_id = response.json()["session"]["id"]
    print(f"[ok] Upload: session={session_id}")

    detail = wait_session(client, session_id)
    if detail["session"]["status"] != "completed":
        raise RuntimeError(
            f"Pipeline-Status {detail['session']['status']}: {detail['session']['error']}"
        )
    if not detail["segments"]:
        raise RuntimeError("Keine Transkript-Segmente erzeugt.")
    print(
        f"[ok] Pipeline: {len(detail['segments'])} Segmente, "
        f"{detail['session']['duration_ms']} ms, {len(detail['clusters'])} Sprecher"
    )

    markdown = client.get(f"/api/sessions/{session_id}/export?format=markdown")
    markdown.raise_for_status()
    if "## Transkript" not in markdown.text:
        raise RuntimeError("Markdown-Export unvollständig.")
    print(f"[ok] Export: Markdown, {len(markdown.text)} Zeichen")

    audio = client.get(f"/api/sessions/{session_id}/audio")
    audio.raise_for_status()
    if audio.content[:4] != b"RIFF":
        raise RuntimeError("Audio-Endpunkt liefert kein WAV.")
    print(f"[ok] Audio: {len(audio.content)} Bytes WAV")

    # Capture-Protokoll wie beim nativen Client
    created = client.post(
        "/api/capture/sessions",
        json={"title": "Smoke Capture", "source": "mic", "live": False, "language": "de"},
    )
    created.raise_for_status()
    capture = created.json()
    track_id = capture["tracks"][0]["id"]
    chunk_response = client.post(
        f"/api/capture/sessions/{capture['session_id']}/chunks",
        params={"track": track_id, "seq": 0},
        content=make_pcm(),
        headers={"Content-Type": "application/octet-stream"},
    )
    chunk_response.raise_for_status()
    payload = chunk_response.json()
    print(f"[ok] Chunk: {payload['received_bytes']} Bytes, {payload['duration_ms']} ms")

    finish = client.post(f"/api/capture/sessions/{capture['session_id']}/finish")
    finish.raise_for_status()
    capture_detail = wait_session(client, capture["session_id"])
    if capture_detail["session"]["status"] != "completed":
        raise RuntimeError(f"Capture fehlgeschlagen: {capture_detail['session']['error']}")
    print(f"[ok] Capture: {len(capture_detail['segments'])} Segmente")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Smemo Smoke-Test")
    parser.add_argument("--api", default="http://127.0.0.1:8080")
    parser.add_argument(
        "--start-server", action="store_true", help="API selbst starten (Port 8099)"
    )
    parser.add_argument("--port", type=int, default=8099)
    parser.add_argument("--keep-server", action="store_true", help="Server nach dem Test laufen lassen")
    args = parser.parse_args(argv)

    server: subprocess.Popen | None = None
    base_url = args.api
    with tempfile.TemporaryDirectory(prefix="smemo-smoke-") as tmp:
        temp = Path(tmp)
        try:
            if args.start_server:
                base_url = f"http://127.0.0.1:{args.port}"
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
                print(f"[..] Server gestartet (PID {server.pid}) auf {base_url}")

            with httpx.Client(base_url=base_url, timeout=120.0) as client:
                run_checks(client, temp)
        except Exception as exc:  # noqa: BLE001 - CLI
            print(f"[FEHLER] {exc}", file=sys.stderr)
            return 1
        finally:
            if server is not None and not args.keep_server:
                server.terminate()
                try:
                    server.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    server.kill()
    print("\nSmoke-Test erfolgreich.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

