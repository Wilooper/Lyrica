# Getting Started

Get **Lyrica `2.0.0b1`** running locally or in production in minutes. Lyrica is an async **Python 3.11+ / FastAPI** lyrics aggregator that runs with zero external infrastructure (no Redis, database, or API keys required to start).

## Choose Your Path

| Guide | Best For | Time |
|-------|----------|------|
| [Installation](installation.md) | Installing Python dependencies or verifying optional packages (`selectolax`, `redis`, `lxml`) | ~2 min |
| [Quickstart](quickstart.md) | Starting the server with `python run.py` and fetching your first `/v2/lyrics` response | ~2 min |
| [Self-Hosting](selfhost.md) | Single-container Docker, CLI wizard (`python -m src.cli init`), backups, and diagnostics | ~5 min |

## What You Get Out of the Box

- **16 free providers active immediately** (no API keys required), plus optional `melon` (requires `selectolax`) and token-gated `musixmatch` and `apple_music` — 19 canonical providers total in `_SOURCE_BY_ID`.
- **Multi-tier caching** (`L1 Memory LRU` → optional `L2 Redis` → `L3 Disk JSON`) with `CACHE_VERSION = "v8"`, stale-while-revalidate, singleflight coalescing, and negative caching.
- **SQLite WAL provider routing index** (`$LYRICA_DATA_DIR/provider_index.sqlite`) that remembers which providers have a song.
- **Hardware-aware runtime profiles** (`low`, `balanced`, `high`) — auto-detected from cgroup memory / CPU count or forced via `LYRICA_PROFILE`.
- **Auto-generated `ADMIN_KEY`** stored atomically in `$LYRICA_DATA_DIR/admin_key` (mode `0o600`) when unset.

## Next Steps

- Configure runtime options in [Environment Variables](../configuration/environment.md) and [User Configuration](../configuration/user-config.md).
- Deploy to Docker or cloud platforms in [Docker Deployment](../deployment/docker.md) and [Cloud Deployment](../deployment/cloud.md).
- Hit a snag? Run `python -m src.cli doctor` or see the [FAQ](../troubleshooting/faq.md).
