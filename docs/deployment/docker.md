# Docker Deployment

Lyrica ships a hardened multi-stage `Dockerfile` (`python:3.11-slim`, non-root `lyrica` user, `tini` PID 1, built-in `/health` check) and two Compose files.

## Option 1: Minimal Single Container (No Redis)

Best for small self-hosted instances (256–512 MB RAM, 10–20 daily users):

```bash
docker compose -f docker-compose.minimal.yml up -d
```

What `docker-compose.minimal.yml` configures:
- Persistent Docker volume `lyrica-data` mounted at `/data` (`LYRICA_DATA_DIR=/data`)
- `read_only: true` root filesystem with `tmpfs: /tmp:size=64M`
- `security_opt: [no-new-privileges:true]`
- Health check polling `http://localhost:7860/health` every 30s

To run on a 512 MB host:

```bash
LYRICA_PROFILE=low docker compose -f docker-compose.minimal.yml up -d
```

## Option 2: Production Compose with Optional Redis L2

Without Redis (L1 + L3 disk + SQLite WAL):

```bash
docker compose up -d
```

With Redis L2 distributed cache (`--profile redis`):

```bash
REDIS_URL=redis://redis:6379/0 docker compose --profile redis up -d
```

### Redis Eviction Policy (`volatile-lru`)

`docker-compose.yml` configures Redis with:

```text
--maxmemory 256mb
--maxmemory-policy volatile-lru
--appendonly yes
--appendfsync everysec
```

> **Important:** Always use `volatile-lru` (not `allkeys-lru`). Keys without TTLs (provider state/config) must never be evicted prematurely under memory pressure.

## Standalone `docker build` / `docker run`

```bash
docker build -t lyrica .
docker run -d \
  --name lyrica \
  -p 7860:7860 \
  -e LYRICA_PROFILE=low \
  -e WEB_CONCURRENCY=1 \
  -v lyrica-data:/data \
  lyrica
```

### Image Security Details

- Multi-stage build keeps `build-essential`, `gcc`, and `git` out of the runtime image.
- Runs as non-root user `lyrica`.
- Uses `tini` as PID 1 for clean `SIGTERM` handling and graceful shutdown.
- `.dockerignore` excludes `.env*`, `.git`, tests, docs, `cache_data/`, `data/`, and `logs/` so local runtime state and secrets are never baked into the image.
- Note: `docker-compose.yml` keeps Redis on the internal `lyrica-net` bridge without published host ports and without `--requirepass`; add `--requirepass` if you expose Redis beyond the private Compose network.

## Useful Commands

```bash
docker compose logs -f lyrica
docker compose exec lyrica python -m src.cli doctor
docker compose down
```
