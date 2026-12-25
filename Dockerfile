# ============================================================
# Lyrica API — Production Dockerfile (multi-stage, 512 MB tuned)
#
# Usage:
#   docker build -t lyrica .
#   docker run -d --name lyrica -p 7860:7860 --env-file .env lyrica
#
# Or with docker compose:
#   docker compose up -d
# ============================================================

# ── Stage 1: Builder (wheel-only, no compilers/git) ──────────
FROM python:3.11-slim AS builder

ENV PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build

COPY requirements.txt .
RUN pip install --no-cache-dir --prefer-binary --prefix=/install -r requirements.txt


# ── Stage 2: Production Runtime ──────────────────────────────
FROM python:3.11-slim AS runtime

LABEL maintainer="Lyrica <https://github.com/Wilooper/Lyrica>" \
      version="2.0.0b1" \
      description="Lyrica — Production-grade lyrics aggregation API"

ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONHASHSEED=random \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    # Reduce glibc malloc arena fragmentation under strict 512 MB limits
    MALLOC_ARENA_MAX=2 \
    # ── App defaults (Render overrides PORT dynamically) ──
    PORT=7860 \
    LYRICA_ENV=production \
    LOG_LEVEL=WARNING \
    LYRICA_DATA_DIR=/data \
    CACHE_TTL=604800 \
    PYTHONPATH=/app

WORKDIR /app

# Only install tini for PID 1 signal reaping (SIGTERM → graceful shutdown).
# HEALTHCHECK uses Python stdlib urllib (no curl needed).
# manylinux wheels for lxml/selectolax bundle their native libs statically.
RUN apt-get update && \
    apt-get install -y --no-install-recommends tini && \
    rm -rf /var/lib/apt/lists/*

# Create non-root user and writable runtime directories
RUN groupadd -r lyrica && \
    useradd -r -g lyrica -d /app -s /sbin/nologin lyrica && \
    mkdir -p /data /app/logs && \
    chown -R lyrica:lyrica /app /data

# Copy installed Python packages from builder
COPY --from=builder /install /usr/local

# Copy only runtime application files (keeps image minimal and avoids leaking dotfiles)
COPY --chown=lyrica:lyrica run.py ./
COPY --chown=lyrica:lyrica src/ ./src/
COPY --chown=lyrica:lyrica templates/ ./templates/
COPY --chown=lyrica:lyrica static/ ./static/

# Lightweight liveness probe via stdlib urllib (no curl dependency)
HEALTHCHECK --interval=30s --timeout=10s --start-period=15s --retries=3 \
    CMD python -c "import os, urllib.request; port = os.environ.get('PORT', '7860'); urllib.request.urlopen(f'http://127.0.0.1:{port}/health', timeout=5).read()" || exit 1

EXPOSE ${PORT}

USER lyrica

ENTRYPOINT ["tini", "--"]

CMD ["python", "run.py"]
