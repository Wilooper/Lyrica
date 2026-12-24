# Self-Hosting Guide

Lyrica is designed to be simple to self-host on a single small container (512 MB RAM is comfortable for 10–20 daily users / ~250 req/hr peaks) or scale out with Redis.

## 1. Initialize with the CLI Wizard

```bash
python -m src.cli init
```

The wizard writes `.env` (mode `0o600` when supported) and `.lyrica.config` without echoing `ADMIN_KEY` to stdout.

Validate your configuration at any time:

```bash
python -m src.cli check
python -m src.cli doctor
```

## 2. Choose Your Deployment Footprint

| Footprint | RAM | Command | Persistence |
|-----------|-----|---------|-------------|
| Minimal single container (no Redis) | 256–512 MB | `docker compose -f docker-compose.minimal.yml up -d` | Docker volume `/data` |
| Production Compose + Redis L2 | 512 MB–1 GB | `docker compose --profile redis up -d` | `/data` + `redis-data` volumes |
| Local Python (`LYRICA_PROFILE=low`) | ~57–71 MB baseline RSS | `LYRICA_PROFILE=low WEB_CONCURRENCY=1 python run.py` | `./data` |

See [Docker Deployment](../deployment/docker.md) and [Cloud Deployment](../deployment/cloud.md) for full templates and caveats.

## 3. Data Directory (`LYRICA_DATA_DIR`)

All persistent local state lives under a single directory (`./data` locally, `/data` in Docker):

- `cache_data/` — L3 disk JSON lyrics cache (and `negative_cache/`, `translations/`)
- `provider_index.sqlite` — SQLite WAL provider routing index (routing pointers/stats only, never lyrics)
- `provider_state.json` — persisted provider health/hold state
- `admin_key` — auto-generated `ADMIN_KEY` (mode `0o600`, created atomically with `O_CREAT | O_EXCL`)

## 4. Backup & Restore

Export state and configuration into a checksum-verified archive:

```bash
python -m src.cli export lyrica-backup.tar.gz
```

Restore from an archive (validates `manifest.json` structure and exact SHA-256 checksum coverage for every extracted member):

```bash
python -m src.cli import lyrica-backup.tar.gz
```

## 5. Cache Schema Migration

After upgrading Lyrica across a `CACHE_VERSION` bump (currently `v8`):

```bash
python -m src.cli migrate-cache
```

## 6. Monitoring & Admin Access

Retrieve your auto-generated admin key from `$LYRICA_DATA_DIR/admin_key` (or set `ADMIN_KEY` in `.env`), then authenticate via header (never `?key=` in URLs):

```bash
curl -H "Authorization: Bearer $ADMIN_KEY" http://localhost:7860/admin/status.json
curl -H "X-ADMIN-KEY: $ADMIN_KEY" http://localhost:7860/admin/doctor
```

Optional Prometheus metrics (`LYRICA_METRICS=true`):

```bash
curl -H "Authorization: Bearer $ADMIN_KEY" http://localhost:7860/metrics
```
