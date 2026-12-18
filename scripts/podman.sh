#!/usr/bin/env bash
# Rootless Linux installation; runtime data and secrets stay in the checkout.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
root="$PWD"
action="${1:-start}"
api_image="localhost/smemo-api:local"
ollama_image="docker.io/ollama/ollama:latest"

ensure_env() {
  python3 - <<'PY'
from pathlib import Path
p = Path('.env')
if not p.exists():
    p.write_text(Path('.env.example').read_text())
    p.chmod(0o600)
PY
}

case "$action" in
  build)
    podman build --format docker -t "$api_image" -f backend/Dockerfile backend
    ;;
  start)
    ensure_env
    mkdir -p data models/whisper
    podman network exists smemo-local || podman network create smemo-local >/dev/null
    podman volume exists smemo-ollama-models || podman volume create smemo-ollama-models >/dev/null
    podman image exists "$api_image" || "$0" build
    if ! podman container exists smemo-ollama; then
      podman run -d --name smemo-ollama --network smemo-local --network-alias ollama \
        --restart unless-stopped --cpus 8 --security-opt no-new-privileges \
        -p 127.0.0.1:11434:11434 -v smemo-ollama-models:/root/.ollama \
        -e OLLAMA_HOST=0.0.0.0:11434 -e OLLAMA_NUM_PARALLEL=1 \
        -e OLLAMA_MAX_LOADED_MODELS=1 "$ollama_image" >/dev/null
    else
      podman start smemo-ollama >/dev/null
    fi
    if ! podman container exists smemo-api; then
      podman run -d --name smemo-api --network smemo-local --restart unless-stopped \
        --userns keep-id:uid=10001,gid=10001 --cpus 8 --security-opt no-new-privileges \
        --read-only --tmpfs /tmp:rw,size=1g,mode=1777 --env-file .env \
        -e SMEMO_HOST=0.0.0.0 -e SMEMO_PORT=8080 -e SMEMO_CONFIG_FILE=/app/config.json \
        -e SMEMO_OLLAMA_URL=http://ollama:11434 -e SMEMO_DATA_DIR=/data \
        -e SMEMO_MODELS_DIR=/models -e SMEMO_DIARIZATION_MODEL_DIR=/models/sherpa \
        -e SMEMO_WHISPER_DOWNLOAD_ROOT=/models/whisper -e SMEMO_WHISPER_CPU_THREADS=8 \
        -e SMEMO_WHISPER_MODEL=/models/whisper/small \
        -e HF_HOME=/models/hf -e HF_HUB_DISABLE_TELEMETRY=1 -e HF_HUB_OFFLINE=1 \
        -p 127.0.0.1:8080:8080 -v "$root/data:/data:Z" \
        -v "$root/models:/models:Z" -v "$root/config.json:/app/config.json:ro,Z" \
        "$api_image" >/dev/null
    else
      podman start smemo-api >/dev/null
    fi
    python3 - <<'PY'
import time, urllib.request
for attempt in range(60):
    try:
        with urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=2) as r:
            if r.status == 200:
                print('Smemo bereit: http://127.0.0.1:8080')
                break
    except OSError:
        time.sleep(1)
else:
    raise SystemExit('Backend startet nicht. Diagnose: ./scripts/podman.sh logs')
PY
    ;;
  stop) podman stop --ignore smemo-api smemo-ollama ;;
  restart) podman restart smemo-ollama smemo-api ;;
  status) podman ps -a --filter name=smemo --format 'table {{.Names}}\t{{.Status}}\t{{.Ports}}' ;;
  logs) podman logs --tail 80 smemo-api ;;
  models)
    python3 scripts/fetch_models.py
    python3 scripts/fetch_whisper.py
    podman exec smemo-ollama ollama pull llama3.1:8b
    ;;
  open)
    "$0" start
    xdg-open http://127.0.0.1:8080 >/dev/null 2>&1
    ;;
  *) echo 'Aufruf: ./scripts/podman.sh {start|stop|restart|status|logs|models|build|open}' >&2; exit 2 ;;
esac
