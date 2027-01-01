# Environment Variables

Lyrica loads `.env` automatically at startup (`src/config.py`). Secrets and infrastructure settings belong in environment variables; user preferences belong in [`.lyrica.config`](user-config.md).

## Core Runtime

| Variable | Default | Description |
|----------|---------|-------------|
| `PORT` | `7860` | HTTP listen port used by `run.py` and `Dockerfile` |
| `LYRICA_ENV` | `""` (`production` in Docker) | Set to `production` to gate `/docs`, `/redoc`, and `/openapi.json` behind `ADMIN_KEY`, raise public rate limit to `60/min`, cap L1 TTL, and suppress raw tracebacks |
| `LYRICA_PROFILE` | auto-detected | `low` \| `balanced` \| `high` (auto-detected from memory/CPU) |
| `WEB_CONCURRENCY` | profile default | Worker count for `run.py` (use single-worker `uvicorn` on Windows) |
| `LYRICA_DATA_DIR` | `./data` (`/data` in Docker) | Persistent directory for `cache_data/`, `provider_index.sqlite`, `provider_state.json`, and `admin_key` |
| `CACHE_DIR` | `$LYRICA_DATA_DIR/cache_data` | Explicit override for L3 disk cache directory |
| `LYRICA_DEBUG` | `false` | Enables reload & single worker in `run.py` |

## Profile-Backed Limits

| Variable | `low` | `balanced` | `high` | Description |
|----------|-------|------------|--------|-------------|
| `LYRICA_L1_MAX_MB` | `32` | `96` | `256` | In-memory L1 LRU byte cap |
| `LYRICA_MAX_CONCURRENT_LOOKUPS` | `8` | `30` | `80` | Per-worker lookup semaphore (`503 busy` when saturated) |
| `LYRICA_HTTPX_KEEPALIVE` | `10` | `25` | `50` | Keepalive limit in pooled `httpx.AsyncClient` |
| `LYRICA_FAST_MAX_PARALLEL` | `1` | `2` | `3` | Max parallel providers in hedged `fast=true` mode |
| `LYRICA_WARMUP` | `false` | `true` | `true` | Preload recent disk cache records into L1 at startup |
| `LYRICA_PROVIDER_INDEX` | `true` | `true` | `true` | Enable SQLite WAL provider routing index |

## Caching & Rate Limiting

| Variable | Default | Description |
|----------|---------|-------------|
| `REDIS_URL` | `""` | Optional Redis URL for L2 cache & shared provider state. **Use `rediss://` (TLS) for Upstash** — plain `redis://` is closed by the server |
| `LYRICA_RATELIMIT_ENABLED` | `true` | Enable/disable rate limiting |
| `LYRICA_RATELIMIT_LIMIT` | `15` (`60` in `production`) | Public requests allowed per window (admin paths use `max(limit, 120)`) |
| `LYRICA_RATELIMIT_WINDOW` | `60` | Sliding window size in seconds |
| `LYRICA_RATELIMIT_REDIS` | `false` | Opt-in distributed Redis rate limiting (recommended only with low-latency local/VPC Redis) |
| `CACHE_TTL` | `86400` (`604800` in Docker) | Soft TTL in seconds before SWR background refresh |
| `LYRICA_CACHE_GRACE_TTL` | `604800` | Hard grace window (seconds) after soft TTL |
| `LYRICA_DISK_MAX_FILES` | `5000` | L3 disk cache file cap |
| `LYRICA_DISK_MAX_BYTES` | `268435456` | L3 disk cache byte cap (256 MiB) |
| `LYRICA_NEGATIVE_TTL` | `3600` | TTL (seconds) for confirmed `not_found` entries |
| `LYRICA_NEGATIVE_MAX` | `5000` | Max in-memory negative cache entries |

## Security & Networking

| Variable | Default | Description |
|----------|---------|-------------|
| `ADMIN_KEY` | auto-generated | Admin `Authorization: Bearer` secret. If unset, generated atomically into `$LYRICA_DATA_DIR/admin_key` (`0o600`) |
| `LYRICA_ADMIN_MAX_FAILURES` | `5` | Invalid Bearer tokens allowed before lockout (missing headers do not count) |
| `LYRICA_ADMIN_FAILURE_WINDOW` | `300` | Failure tracking window in seconds |
| `LYRICA_ADMIN_LOCKOUT_SECONDS` | `300` | Lockout duration in seconds |
| `TRUSTED_PROXIES` | `""` | Comma-separated proxy IPs/CIDRs trusted for `X-Forwarded-For` and `CF-IPCountry` when `TRUSTED_PROXY_HOPS=0` |
| `TRUSTED_PROXY_HOPS` | `0` | If > 0, take the Nth `X-Forwarded-For` entry from the right (falls back to the peer when fewer entries exist). Host-independent for platforms with dynamic proxy IPs; overrides `TRUSTED_PROXIES` when > 0 |
| `LYRICA_DOCS` | `true` | Toggle `/docs`, `/redoc`, and `/openapi.json` (protected by `ADMIN_KEY` when `LYRICA_ENV=production`) |
| `LYRICA_CORS_ORIGINS` | `""` | Comma-separated allowed CORS origins (disabled when empty) |
| `PROXY_URL` | `""` | Optional outbound proxy URL (`http`, `https`, or `socks5`) |

### Proxy headers & client IPs

Lyrica resolves the rate-limit/admin-lockout client key in `src/api/deps.py` from the direct peer and `X-Forwarded-For`:

- **Known proxy ranges (`TRUSTED_PROXY_HOPS=0`)**: when the direct peer matches `TRUSTED_PROXIES`, Lyrica walks `X-Forwarded-For` right-to-left and picks the rightmost untrusted valid IP.
- **Fixed proxy hops (`TRUSTED_PROXY_HOPS=N`)**: take the Nth entry from the right regardless of the proxy's IP address. If the header has fewer entries, the direct peer is used.
- Ports are stripped (`1.2.3.4:5000` → `1.2.3.4`, `[2001:db8::1]:5000` → `2001:db8::1`); plain IPv6 addresses stay intact (and are normalized to `/64` for the rate-limit key).
- `X-Forwarded-For` from an untrusted peer is ignored and logs a one-time warning containing the peer only (never the header value).
- **Uvicorn:** `python run.py` disables Uvicorn's own proxy-header rewriting (`proxy_headers=False`) so it cannot alter the resolved client first. If you run `uvicorn src.asgi:app` directly, pass `--no-proxy-headers`.
- Diagnose resolution behind a proxy with `GET /admin/client-ip` (admin Bearer token required), which returns the peer, raw header, and resolved key.

## Provider Tokens & AI

| Variable | Default | Description |
|----------|---------|-------------|
| `GENIUS_TOKEN` | `""` | Token-gates `genius` (skipped at startup when unset) |
| `APPLE_MUSIC_DEVELOPER_TOKEN` | `""` | Token-gates `apple_music` (skipped at startup when unset; alias: `DEVELOPER_TOKEN`) |
| `APPLE_MUSIC_USER_TOKEN` | `""` | Optional Apple Music user token (alias: `MUSIC_USER_TOKEN`) |
| `APPLE_STOREFRONT` | `us` | Default Apple Music storefront |
| `LRCLIB_API_URL` | `https://lrclib.net/api/get` | Override LRCLIB endpoint |
| `LRCMUX_API_URL` | `https://api.lrcmux.dev` | Override Lrcmux endpoint |
| `GROQ_API_KEY` | `""` | Single key or comma-separated pool for `?translate=true` / `?romanize=true` |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Default Groq model |
