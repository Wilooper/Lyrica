# API Overview

Lyrica (`2.0.0b1`) exposes a native **FastAPI** HTTP/JSON REST API. All endpoints are served from a single ASGI app (`src/asgi.py`).

## Base URL

```text
http://localhost:7860
```

Interactive documentation is available when `LYRICA_DOCS` is enabled (default `true`):

| Path | Description |
|------|-------------|
| `/docs` | Swagger UI (OpenAPI 3.1) |
| `/redoc` | ReDoc interactive reference |
| `/openapi.json` | Machine-readable OpenAPI schema |

> [!NOTE]
> Hidden aliases (such as `/lyrics`, `/lyrics/`, `/metadata/`, `/admin/cache/*`, `/admin/status`, `/metrics`, `/app`, `/static/*`, and `/api/jiosaavn/*`) remain active at runtime but are omitted from `/openapi.json` (`include_in_schema=False`) to keep the interactive docs focused.

## Authentication

Public endpoints (lyrics, metadata, trending, analytics, health, capabilities, public cache stats) require **no authentication**.

Admin endpoints require the server's `ADMIN_KEY` passed via HTTP header (never in query strings — `?key=` is always rejected):

```http
Authorization: Bearer <ADMIN_KEY>
```

The legacy header is also accepted:

```http
X-ADMIN-KEY: <ADMIN_KEY>
```

Failed admin authentication triggers per-client brute-force lockout (default: `5` failures within `300s` locks out the client for `300s` with `429 Too Many Requests` and `Retry-After`). See [Administration](administration.md) for details.

## Rate Limiting

Most routes share an in-process per-worker sliding-window rate limiter (`src/api/deps.py`):

| Env Var | Default | Description |
|---------|---------|-------------|
| `LYRICA_RATELIMIT_ENABLED` | `true` | Enable/disable rate limiting |
| `LYRICA_RATELIMIT_LIMIT` | `15` | Requests allowed per window |
| `LYRICA_RATELIMIT_WINDOW` | `60` | Window size in seconds |
| `LYRICA_RATELIMIT_MAX_BUCKETS` | `10000` | Maximum tracked client buckets |
| `TRUSTED_PROXIES` | *(empty)* | Comma-separated CIDRs allowed to supply `X-Forwarded-For` |

When the peer IP is in `TRUSTED_PROXIES`, Lyrica walks `X-Forwarded-For` **right-to-left** and uses the rightmost untrusted valid IP (preventing leftmost-IP spoofing). IPv6 addresses are normalized to `/64`.

Rate-limit headers returned on responses:

```http
X-RateLimit-Limit: 15
X-RateLimit-Remaining: 14
X-RateLimit-Reset: 1735000000
```

When exceeded, the API returns `429 Too Many Requests` with `Retry-After` and:

```json
{
  "detail": {
    "message": "Rate limit exceeded. Please wait 42 seconds before retrying."
  }
}
```

## Response Headers

### Request Tracing & Caching

| Header | Endpoints | Description |
|--------|-----------|-------------|
| `X-Request-ID` | All | Request correlation ID (sanitized if supplied by client, otherwise generated UUID4 hex) |
| `X-Cache` | `/v2/lyrics` | `HIT`, `MISS`, or `STALE` (served while refreshing in background via SWR) |
| `X-Cache-Tier` | `/v2/lyrics` | Sync tier stored/served (`plain`, `line`, `word`, `syllable`) |
| `ETag` | `/v2/lyrics` | SHA-256 strong ETag (first 32 hex chars, quoted) supporting `If-None-Match` → `304 Not Modified` |
| `Cache-Control` | `/v2/lyrics` | `public, max-age=3600` |
| `Retry-After` | `429`, `503` | Seconds to wait before retrying |

### Security Headers

Set on all responses by middleware in `src/asgi.py`:

| Header | Value |
|--------|-------|
| `X-Content-Type-Options` | `nosniff` |
| `X-Frame-Options` | `DENY` |
| `Referrer-Policy` | `no-referrer` |
| `Content-Security-Policy` | `default-src 'self'; frame-ancestors 'none'` (relaxed strictly for `/admin/status`, `/app`, `/docs`, `/redoc`) |

## Error Envelopes

`/v2/lyrics` uses compact error codes:

```json
{ "err": "not_found" }
```

Common `err` values include `missing_artist_or_song`, `bad_tier`, `bad_fields`, `bad_language`, `bad_duration`, `not_found`, `no_match`, `tier_unavailable`, `ai_unavailable`, `ai_failed`, `upstream_unavailable`, `busy`, `timeout`, and `internal`.

Other endpoints (`/metadata`, `/trending/`, `/analytics/*`, admin routes) return structured envelopes:

```json
{
  "status": "error",
  "error": {
    "message": "Invalid country code: ZZ",
    "timestamp": "2026-12-24T17:45:00+00:00"
  }
}
```

## Removed & Deprecated Endpoints

| Endpoint | Status | Notes |
|----------|--------|-------|
| `/suggestion` | **Removed** | Returns `404 Not Found` |
| `GET /api/jiosaavn/search` | **`410 Gone`** | Stub kept for one release (`"JioSaavn endpoints were removed because Lyrica is a lyrics-only API"`) |
| `GET /api/jiosaavn/play` | **`410 Gone`** | Same stub as above |

## Endpoint Index

- **[Lyrics API](lyrics.md)** — `GET /v2/lyrics` (aliases: `/lyrics`, `/lyrics/`)
- **[V2 Lean Schema & Meta](v2.md)** — Lean payload format, `derive_view()`, `GET /v2/capabilities`, `GET /v2/health`
- **[Metadata, Trending & System](metadata-trending.md)** — `GET /metadata`, `GET /trending/`, `GET /analytics/*`, `GET /health`, `GET /health/ready`, `GET /metrics`, `GET /app`, `GET /static/*`
- **[Administration](administration.md)** — `/admin/*`, `/cache/*`, `/v2/proxy/*`, `/config/*`
