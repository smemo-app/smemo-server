# syntax=docker/dockerfile:1
FROM python:3.12-slim AS base
# GPU-Support: mit SMEMO_CUDA=1 werden cuBLAS/cuDNN für CTranslate2 installiert.
ARG SMEMO_CUDA=0

# SMEMO_CUDA_BUILD hält fest, womit das Image gebaut wurde (Diagnose/Rebuild).
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    SMEMO_CUDA_BUILD=${SMEMO_CUDA}

# ffmpeg für Format-Dekodierung (mp3/m4a/ogg/webm), libgomp für ctranslate2
RUN apt-get update \
 && apt-get install -y --no-install-recommends ffmpeg libgomp1 \
 && rm -rf /var/lib/apt/lists/*

# Nicht-root Benutzer (UID/GID fix, damit Host-Volumes kontrollierbar bleiben)
RUN groupadd --gid 10001 smemo \
 && useradd --uid 10001 --gid 10001 --create-home --shell /usr/sbin/nologin smemo

WORKDIR /app

COPY requirements.txt ./requirements.txt
RUN pip install --no-cache-dir -r requirements.txt \
 && if [ "$SMEMO_CUDA" = "1" ]; then \
      pip install --no-cache-dir "nvidia-cublas-cu12>=12.1,<13" "nvidia-cudnn-cu12>=9,<10"; \
    fi

# Gemeinsame Bibliotheks-Pfade der NVIDIA-Wheels (nur bei CUDA-Installation gefüllt).
ENV LD_LIBRARY_PATH=/usr/local/lib/python3.12/site-packages/nvidia/cublas/lib:/usr/local/lib/python3.12/site-packages/nvidia/cudnn/lib

COPY app ./app
COPY config.json ./config.json

ENV SMEMO_HOST=0.0.0.0 \
    SMEMO_PORT=8080 \
    SMEMO_DATA_DIR=/data \
    SMEMO_MODELS_DIR=/models \
    SMEMO_CONFIG_FILE=/app/config.json \
    SMEMO_WHISPER_DOWNLOAD_ROOT=/models/whisper \
    HF_HOME=/models/hf \
    XDG_CACHE_HOME=/tmp/cache \
    TMPDIR=/tmp

RUN mkdir -p /data /models /tmp/cache && chown -R smemo:smemo /data /models /tmp/cache

USER smemo

EXPOSE 8080

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python -c "import urllib.request;urllib.request.urlopen('http://127.0.0.1:8080/api/health', timeout=4)"

CMD ["uvicorn", "app.main:create_app", "--factory", "--host", "0.0.0.0", "--port", "8080", "--no-server-header", "--proxy-headers", "--forwarded-allow-ips", "*"]
