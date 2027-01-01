# API Overview

Lyrica (`2.0.0b1`) exposes a native **FastAPI** HTTP/JSON REST API with a clean **one-endpoint-per-job** design served from `src/asgi.py`.

## Base URL

```text
http://localhost:7860
```

Interactive documentation is available when `LYRICA_DOCS=true` (default). When `LYRICA_ENV=production`, `/docs`, `/redoc`, and `/openapi.json` require `Authorization: Bearer <ADMIN_KEY>`.

| Path | Description |
|------|-------------|
| `/docs` | Swagger UI (OpenAPI 3.1) |
| `/redoc` | ReDoc interactive reference |
| `/openapi.json` | Machine-readable OpenAPI schema |

> [!NOTE]
> Compatibility aliases (`GET /lyrics/`, `GET /v2/lyrics`, `HEAD /health`) stay active at runtime with `include_in_schema=False` so `/openapi.json` stays clean and operation IDs remain unique.

## Authentication

Public endpoints (`GET /lyrics`, `GET /metadata`, `GET /trending/`, `GET /analytics/*`, `GET`/`HEAD /health`, `GET /cache`) require **no authentication**.

Admin endpoints use a **single authentication method** — the server's `ADMIN_KEY` passed via Bearer header:

```http
Authorization: Bearer <ADMIN_KEY>
```

- Query-string auth (`?key=...`) and legacy `X-ADMIN-KEY` headers are **rejected** with `403`.
- Missing `Authorization` headers return `403` **without** incrementing the brute-force lockout counter.
- Repeated **invalid** tokens trigger per-client lockout (`429 Too Many Requests` with `Retry-After`).

See [Administration](administration.md) for all protected routes.

## Rate Limiting

Routes use a fast in-process per-worker sliding-window limiter (`src/api/deps.py`):

| Env Var | Default | Description |
|---------|---------|-------------|
| `LYRICA_RATELIMIT_ENABLED` | `true` | Enable/disable rate limiting |
| `LYRICA_RATELIMIT_LIMIT` | `15` (`60` in `production`) | Requests allowed per window on public routes |
| `LYRICA_RATELIMIT_WINDOW` | `60` | Window size in seconds |
| `LYRICA_RATELIMIT_MAX_BUCKETS` | `10000` | Maximum tracked client buckets |
| `LYRICA_RATELIMIT_REDIS` | `false` | Opt-in distributed Redis rate limiting (use only with low-latency Redis) |
| `TRUSTED_PROXIES` | *(empty)* | Comma-separated CIDRs allowed to supply `X-Forwarded-For` when `TRUSTED_PROXY_HOPS=0` |
| `TRUSTED_PROXY_HOPS` | `0` | If > 0, take the Nth `X-Forwarded-For` entry from the right (fallback: peer address); host-independent for dynamic proxy IPs |

Admin paths (`/admin`, `/reload`, `/proxy/`) automatically use `max(limit, 120)` requests per window so operators are not throttled during incidents.

When `TRUSTED_PROXY_HOPS` is `0` and `TRUSTED_PROXIES` contains the peer IP, Lyrica walks `X-Forwarded-For` **right-to-left** and uses the rightmost untrusted valid IP. When `TRUSTED_PROXY_HOPS` is greater than `0`, the Nth entry from the right is used (or the peer if the header is shorter). Ports are stripped from IPv4 and bracketed IPv6 entries, plain IPv6 is preserved, and IPv6 keys are normalized to `/64`. Uvicorn's own proxy-header handling is disabled in `run.py`; direct `uvicorn` launches should use `--no-proxy-headers`.

Rate-limit headers returned on responses:

```http
X-RateLimit-Limit: 15
X-RateLimit-Remaining: 14
X-RateLimit-Reset: 1735000000
```

## Response Headers

### Request Tracing & Caching

| Header | Endpoints | Description |
|--------|-----------|-------------|
| `X-Request-ID` | All | Request correlation ID (sanitized if supplied, otherwise generated UUID4 hex) |
| `X-Cache` | `/lyrics` | `HIT`, `MISS`, or `STALE` (served while refreshing in background via SWR) |
| `X-Cache-Tier` | `/lyrics` | Sync tier stored/served (`plain`, `line`, `word`, `syllable`) |
| `ETag` | `/lyrics` | Strong quoted ETag supporting `If-None-Match` → `304 Not Modified` |
| `Cache-Control` | `/lyrics` | `public, max-age=3600` |
| `Retry-After` | `429`, `503` | Seconds to wait before retrying |

### Security Headers

Set on all responses by middleware in `src/asgi.py`:

| Header | Value |
|--------|-------|
| `X-Content-Type-Options` | `nosniff` |
| `X-Frame-Options` | `DENY` |
| `Referrer-Policy` | `no-referrer` |
| `Content-Security-Policy` | `default-src 'self'; frame-ancestors 'none'` (relaxed strictly for `/docs`, `/redoc`, and UI routes) |

## Error Envelopes

`/lyrics` uses compact error codes:

```json
{ "err": "not_found" }
```

Common `err` values: `missing_artist_or_song`, `invalid_input` (HTML/script tags or `../` / `..\` path traversal), `bad_tier`, `bad_fields`, `bad_language`, `bad_duration`, `bad_sequence`, `not_found`, `no_match`, `tier_unavailable`, `provider_disabled`, `ai_unavailable`, `ai_failed`, `upstream_unavailable`, `busy`, `timeout`, and `internal`.

Other endpoints (`/metadata`, `/trending/`, `/analytics/*`, admin routes) return structured envelopes:

```json
{
  "status": "error",
  "error": {
    "message": "Invalid country code: ZZ",
    "timestamp": "2026-12-30T17:45:00+00:00"
  }
}
```

## Consolidated & Removed Legacy Endpoints

| Removed Endpoint | Replacement |
|------------------|-------------|
| `/health/ready`, `/v2/health`, `/capabilities`, `/v2/capabilities` | `GET /health` (and `HEAD /health`) |
| `/cache/stats`, `/admin/cache/stats` | `GET /cache` (public total) or `GET /admin/cache` (admin details) |
| `/cache/clear`, `/admin/cache/clear` | `DELETE /admin/cache` |
| `/admin/status.json`, `/config/status` | `GET /admin` |
| `/config/reload` | `POST /reload` |
| `/v2/proxy/*` | `/proxy/list`, `/proxy/set`, `/proxy/remove`, `/proxy/clear` |
| `word` / `syllabus` query flags on `/lyrics` | Use `tier=word` / `tier=syllable` |
