# Environment Variables

Lyrica loads `.env` automatically at startup (`src/config.py`). Secrets and infrastructure settings belong in environment variables; user preferences belong in [`.lyrica.config`](user-config.md).

## Core Runtime

| Variable | Default | Description |
|----------|---------|-------------|
| `PORT` | `7860` | HTTP listen port used by `run.py` and `Dockerfile` |
| `LYRICA_ENV` | `""` (`production` in Docker) | Set to `production` to cap L1 TTL (`43200s`), suppress raw exception details, and tighten behavior |
| `LYRICA_PROFILE` | auto-detected | `low` \| `balanced` \| `high`. Auto-detects `low` when cgroup memory `<= 512 MB`, `balanced` for `< 2048 MB`, else `high` |
| `WEB_CONCURRENCY` | profile default | Worker count for `run.py` (`low=1`, `balanced=min(2, cpu)`, `high=min(4, cpu)`) |
| `LYRICA_DATA_DIR` | `./data` (`/data` in Docker) | Single persistent directory for `cache_data/`, `provider_index.sqlite`, `provider_state.json`, and `admin_key` |
| `CACHE_DIR` | `$LYRICA_DATA_DIR/cache_data` | Explicit override for the L3 disk cache directory |
| `LYRICA_DEBUG` | `false` | Enables Uvicorn `reload=true` and single worker in `run.py` |

## Profile-Backed Limits (Explicit Overrides)

| Variable | `low` | `balanced` | `high` | Description |
|----------|-------|------------|--------|-------------|
| `LYRICA_L1_MAX_MB` | `32` | `96` | `256` | Byte cap for the in-memory L1 LRU cache (`src/cache.py`) |
| `LYRICA_MAX_CONCURRENT_LOOKUPS` | `8` | `30` | `80` | Per-worker lookup semaphore; excess concurrent misses shed with `503 busy` |
| `LYRICA_HTTPX_KEEPALIVE` | `10` | `25` | `50` | Keepalive connection limit in the pooled `httpx.AsyncClient` |
| `LYRICA_FAST_MAX_PARALLEL` | `1` | `2` | `3` | Max parallel providers in hedged `fast=true` mode |
| `LYRICA_WARMUP` | `false` | `true` | `true` | Preload recent disk cache records into L1 at startup (5s time-boxed) |
| `LYRICA_PROVIDER_INDEX` | `true` | `true` | `true` | Enable SQLite WAL provider routing index (falls back to Redis if unavailable) |

## Caching & Routing Index

| Variable | Default | Description |
|----------|---------|-------------|
| `REDIS_URL` | `""` | Optional Redis URL (e.g. `redis://:pass@host:6379/0`) for L2 cache & shared provider state. Use `--maxmemory-policy volatile-lru` |
| `RATE_LIMIT_STORAGE_URI` | `REDIS_URL` or `memory://` | Storage URI for rate limiting (`memory://` per-worker or `redis://...`) |
| `CACHE_TTL` | `86400` (`604800` in Docker) | Soft TTL in seconds before stale-while-revalidate refresh |
| `LYRICA_CACHE_GRACE_TTL` | `604800` | Hard grace window (seconds) after soft TTL for serving stale entries while refreshing |
| `LYRICA_DISK_MAX_FILES` | `5000` | L3 disk lyrics cache file cap |
| `LYRICA_DISK_MAX_BYTES` | `268435456` (256 MiB) | L3 disk lyrics cache byte cap |
| `LYRICA_NEGATIVE_TTL` | `3600` | TTL (seconds) for confirmed `not_found` negative cache entries |
| `LYRICA_NEGATIVE_MAX` | `5000` | Max in-memory negative cache entries |
| `LYRICA_INDEX_TTL_DAYS` | `30` | Positive routing index entry lifetime (days; `<= 0` expires at next UTC month boundary) |
| `LYRICA_INDEX_NEGATIVE_TTL_DAYS` | `5` | Negative routing index entry lifetime (days) |
| `LYRICA_INDEX_MAX_ROWS` | `500000` | Row cap for `provider_index.sqlite` |

## Security & Networking

| Variable | Default | Description |
|----------|---------|-------------|
| `ADMIN_KEY` | auto-generated | Admin bearer/header key. If unset, generated atomically into `$LYRICA_DATA_DIR/admin_key` (`0o600`) |
| `TRUSTED_PROXIES` | `""` | Comma-separated proxy IPs/CIDRs trusted for `X-Forwarded-For` (rightmost untrusted hop) and `CF-IPCountry` |
| `TRUST_PROXY` | `0` | Legacy flag in deployment templates; prefer configuring `TRUSTED_PROXIES` explicitly |
| `LYRICA_DOCS` | `true` | Toggle `/docs`, `/redoc`, and `/openapi.json` |
| `LYRICA_CORS_ORIGINS` | `""` | Comma-separated allowed CORS origins (CORS disabled when empty) |
| `PROXY_URL` | `""` | Optional outbound proxy URL (community providers `better_lyrics`, `unison`, `lrclib`, `lrcmux` are exempt) |

## Logging & Metrics

| Variable | Default | Description |
|----------|---------|-------------|
| `LOG_LEVEL` | `INFO` (`WARNING` in `run.py`/Docker) | `WARNING`, `INFO`, or `DEBUG` |
| `LOG_FORMAT` | `text` | `text` or `json` |
| `LYRICA_METRICS` | `false` | Enable `GET /metrics` (Prometheus format) |
| `LYRICA_METRICS_PUBLIC` | `false` | Allow unauthenticated `GET /metrics` when `true` (default requires admin auth) |

## Provider Tokens & AI

| Variable | Default | Description |
|----------|---------|-------------|
| `GENIUS_TOKEN` | `""` | Optional Genius API token (public scraping fallback works without it) |
| `MUSIXMATCH_TOKEN` | `""` | Enables token-gated `musixmatch` fetcher |
| `APPLE_MUSIC_DEVELOPER_TOKEN` | `""` | Enables token-gated `apple_music` fetcher (alias: `DEVELOPER_TOKEN`) |
| `APPLE_MUSIC_USER_TOKEN` | `""` | Optional Apple Music user token (alias: `MUSIC_USER_TOKEN`) |
| `APPLE_STOREFRONT` | `us` | Default Apple Music storefront |
| `APPLE_LYRICS_LANGUAGE` | `en` | Preferred Apple Music lyrics language |
| `APPLE_LYRICS_SCRIPT` | `latin` | Preferred Apple Music lyrics script |
| `LRCLIB_API_URL` | `https://lrclib.net/api/get` | Override LRCLIB endpoint |
| `LRCMUX_API_URL` | `https://api.lrcmux.dev` | Override Lrcmux endpoint |
| `GROQ_API_KEY` | `""` | Single key or comma-separated pool for `?translate=true` / `?romanize=true` |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Default Groq model |
