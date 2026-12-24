# Administration API

All admin endpoints authenticate with the server's `ADMIN_KEY` using either header:

```http
Authorization: Bearer <ADMIN_KEY>
```

```http
X-ADMIN-KEY: <ADMIN_KEY>
```

Query-string authentication (`?key=...`) is **never** accepted and returns `403`.

## Brute-Force Lockout

Failed authentication attempts are tracked per client IP (`_client_key(request)`):

| Env Var | Default | Description |
|---------|---------|-------------|
| `LYRICA_ADMIN_MAX_FAILURES` | `5` | Failures allowed inside the window |
| `LYRICA_ADMIN_FAILURE_WINDOW` | `300` | Tracking window in seconds |
| `LYRICA_ADMIN_LOCKOUT_SECONDS` | `300` | Lockout duration in seconds |

Once locked out, the client receives `429 Too Many Requests` with `Retry-After` even if a valid key is supplied until the lockout expires.

---

## Status, Diagnostics & Routing Index

### `GET /admin/status`

Serves the built-in HTML admin dashboard shell (hidden from OpenAPI, `200 OK` without auth). Its inline JavaScript/CSS is permitted by a route-specific CSP and prompts for `ADMIN_KEY` to fetch data from `/admin/status.json`.

### `GET /admin/status.json`

- **Auth**: Admin required (`403`)
- Returns version, uptime, Redis connectivity, active profile (`name`, `reason`, `workers`, `l1_max_mb`, `lookup_concurrency`), cache stats, routing index stats, provider health snapshot, and recent log entries.

### `GET /admin/doctor`

- **Auth**: Admin required (`403`)
- **Query**: `network` (`boolean`, default `false`) — when `true`, also probes live provider canaries.
- Runs self-diagnostic checks and returns `{ "ok": bool, "checks": [...] }`.

### `GET /admin/index/stats`

- **Auth**: Admin required (`403`)
- Returns SQLite/Redis provider routing index statistics (row counts, per-tier weighted latency averages, cache hits).

---

## Provider Controls

### `GET /admin/providers`

- **Auth**: Admin required (`403`)
- Returns combined `provider_details()` (ID, tiers, capability code, priority, status, enabled) and live `providers.snapshot()` health/load-balancer state.

### `POST /admin/providers/{name}/{action}`

- **Auth**: Admin required (`403`)
- **Path params**:
  - `name`: canonical provider name from `_SOURCE_BY_ID` (unknown → `404`)
  - `action`: `hold` | `release` | `enable` | `disable` (invalid → `400`)
- **Query param**: `seconds` (optional integer, used when `action=hold`)

```bash
curl -X POST "http://localhost:7860/admin/providers/lrclib/hold?seconds=120" \
  -H "Authorization: Bearer $ADMIN_KEY"
```

```json
{
  "status": "success",
  "provider": "lrclib",
  "action": "hold",
  "health": { "state": "held", "hold_until": "..." },
  "timestamp": "2026-12-24T17:45:00+00:00"
}
```

---

## Cache Management

### `GET /cache/stats`

- **Auth**: **Public** (rate-limited; `cache_dir` path omitted and Redis errors redacted to `"unavailable"`)
- Returns multi-tier cache statistics (L1 memory, L2 Redis, L3 disk counts).

### `POST /cache/clear`

- **Auth**: Admin required (`403`)
- Clears L1/L2/L3 lyrics cache, translation cache, metadata cache, and negative cache entries while preserving provider health/LB keys.

### Legacy Hidden Aliases

| Route | Auth | Notes |
|-------|------|-------|
| `GET /admin/cache/stats` | Admin required (`403`) | Hidden alias returning raw `cache_stats()` |
| `POST /admin/cache/clear` | Admin required (`403`) | Hidden alias returning `{"status": "cache cleared", "details": ...}` |

---

## Proxy Pool

> [!IMPORTANT]
> Proxy URLs (which may contain credentials) are accepted **only in the JSON request body**. The legacy `?proxy=` query-string fallback was removed to prevent credential exposure in access logs.

Request body limit for admin JSON endpoints is `16 KiB`.

### `GET /v2/proxy/list`

- **Auth**: Admin required (`403`)
- Returns `{ "status": "success", "pool_size": N, "proxies": [...] }` with credentials masked.

### `POST /v2/proxy/set`

- **Auth**: Admin required (`403`)
- **Body**: `{"proxy": "http://user:pass@proxy.example:8080"}` (missing/blank → `400`)

```bash
curl -X POST "http://localhost:7860/v2/proxy/set" \
  -H "Authorization: Bearer $ADMIN_KEY" \
  -H "Content-Type: application/json" \
  -d '{"proxy": "socks5h://proxy.example:1080"}'
```

### `DELETE /v2/proxy/remove` (hidden alias: `POST /v2/proxy/remove`)

- **Auth**: Admin required (`403`)
- **Body**: `{"proxy": "socks5h://proxy.example:1080"}` (missing/blank → `400`)
- Returns `status: "success"` if removed, or `"not_found"`.

### `POST /v2/proxy/clear`

- **Auth**: Admin required (`403`)
- Removes every proxy from the pool and returns `pool_size: 0`.

---

## User Configuration

### `GET /config/status`

- **Auth**: Admin required (`403`)
- Returns active `.lyrica.config` values (`cfg.to_dict()`).

### `POST /config/reload`

- **Auth**: Admin required (`403`)
- Hot-reloads `.lyrica.config` from disk and returns the updated values.
