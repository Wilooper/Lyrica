# Administration API

All admin endpoints authenticate with a **single method** — the server's `ADMIN_KEY` passed as a Bearer token:

```http
Authorization: Bearer <ADMIN_KEY>
```

- Legacy `X-ADMIN-KEY` headers and query-string `?key=...` tokens are **rejected** with `403`.
- Missing `Authorization` headers return `403` **without** incrementing brute-force lockout counters.
- Admin paths (`/admin`, `/reload`, `/proxy/`) allow `max(limit, 120)` requests per window so operators are not throttled by the lower dev rate limit.

## Brute-Force Lockout

Repeated **invalid** Bearer tokens are tracked per client IP:

| Env Var | Default | Description |
|---------|---------|-------------|
| `LYRICA_ADMIN_MAX_FAILURES` | `5` | Invalid tokens allowed inside the window |
| `LYRICA_ADMIN_FAILURE_WINDOW` | `300` | Tracking window in seconds |
| `LYRICA_ADMIN_LOCKOUT_SECONDS` | `300` | Lockout duration in seconds |

Once locked out, the client receives `429 Too Many Requests` with `Retry-After`.

---

## Consolidated Admin Overview

### `GET /admin`

Returns a single structured snapshot containing:
- `version`, `uptime_s`, `profile`
- `redis` (`status`, `connected`, `keys`, `lyrics_keys`)
- `cache` (L1, L2 Redis, L3 disk, negative cache stats)
- `singleflight`, `negative_cache`, `index`
- `providers` (`details` + live `health`)
- `proxies` (full pool details including credentials for authenticated operators)
- `config` (active `.lyrica.config`)
- `recent_logs`

---

## Diagnostics & Routing Index

### `GET /admin/doctor`

- **Query**: `network` (`boolean`, default `false`) — probes live provider canaries when `true`.
- Platform-aware checks (marks `package:uvloop` as `OK` / `N/A (not supported on Windows)` on `win32`).
- Checks disk writability, Redis connectivity & eviction policy, token-gated providers (`GENIUS_TOKEN`, `APPLE_MUSIC_DEVELOPER_TOKEN`), and proxy URL sanity.

### `GET /admin/index/stats`

Returns SQLite/Redis routing index statistics (row counts, positive/negative counts per provider).

### `GET /admin/client-ip`

Diagnostics for proxy-aware client IP resolution (admin Bearer token required). Returns the direct `peer`, the raw `header` (`X-Forwarded-For`, or `null`), and the `resolved_key` used for rate limiting/admin lockout. Ports are stripped and plain IPv6 is preserved.

---

## Cache Management

*(For public cache totals without internal breakdown, use unauthenticated `GET /cache`, which returns only `{"total_cached_requests": <int>}` and excludes internal `lyrica:prov:*`, `lyrica:lb:*`, and `lyrica:neg:*` Redis keys.)*

### `GET /admin/cache`

Returns full multi-tier cache stats (`backend`, `l1_entries`, `l1_bytes`, `l1_evictions`, `redis_l2: {connected, keys, lyrics_keys}`, `disk_l3_files`, `cache_dir`, `ttl_seconds`, `version`, `negative`).

### `DELETE /admin/cache`

Clears L1 memory, L2 Redis lyrics/translation/negative keys, L3 disk cache, and routing index while preserving provider health/LB state in Redis.

---

## Configuration Reload

### `POST /reload`

Hot-reloads `.lyrica.config` from disk (`.lyrica.config` is also loaded automatically at server startup) and returns the active config summary.

---

## Provider Controls

### `GET /admin/providers`

Returns `{ "status": "success", "providers": {...}, "health": {...}, "timestamp": "..." }`.

### `POST /admin/providers/{name}/{action}`

- `name`: canonical provider name (unknown → `404`)
- `action`: `hold` | `release` | `enable` | `disable` (invalid → `400`)
- `seconds`: optional integer query parameter for `hold`

```bash
curl -X POST "http://localhost:7860/admin/providers/kugou/hold?seconds=120" \
  -H "Authorization: Bearer $ADMIN_KEY"
```

Disabling a provider immediately updates `GET /health` `active_providers`, and pinning only disabled provider(s) with `pass=true` returns `503 {"err": "provider_disabled"}`.

---

## Proxy Pool

> [!IMPORTANT]
> Proxy URLs are accepted **only in the JSON request body** (`{"proxy": "http://user:pass@host:port"}`), never in query strings.

| Endpoint | Behavior |
|----------|----------|
| `GET /proxy/list` | Returns pool size and **masked** proxy entries (`http://****:****@host:port`) |
| `POST /proxy/set` | Validates scheme (`http`, `https`, `socks5`). Invalid URL → **`400`**; duplicate → `200 skipped`; new → `200 success` |
| `DELETE /proxy/remove` | Removes matching proxy URL from pool |
| `POST /proxy/clear` | Empties the proxy pool |
