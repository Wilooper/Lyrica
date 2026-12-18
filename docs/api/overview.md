# API Overview & Conventions

This document explains Lyrica's base URLs, authentication, rate limiting, response formats, and HTTP status codes.

---

## Base URLs

| Environment | Default URL | Notes |
|---|---|---|
| **Local Uvicorn** | `http://127.0.0.1:5002` | `uvicorn src.asgi:app --host 0.0.0.0 --port 5002` |
| **Docker / Compose** | `http://localhost:7860` | Configured in `Dockerfile` and `docker-compose.yml` |
| **Interactive Docs** | `/docs` and `/redoc` | Auto-generated OpenAPI 3.1 UI |

---

## Authentication

### Public Endpoints
All consumer-facing endpoints are public and require no API key:
- `GET /v2/lyrics` (and legacy aliases `GET /lyrics`, `GET /lyrics/`)
- `GET /v2/capabilities`
- `GET /v2/health`
- `GET /metadata`
- `GET /trending/`
- `GET /suggestion`
- `GET /analytics/*`
- `GET /api/jiosaavn/search` and `GET /api/jiosaavn/play`
- `GET /health`, `GET /health/ready`, `GET /cache/stats`

### Administrative Endpoints
Administrative endpoints (`/cache/clear`, `/admin/*`, `/v2/proxy/*`, `/config/status`, `/config/reload`) require the server's `ADMIN_KEY` environment variable.

Send the key in a request header (never in the URL query string):

1. **Bearer Token (Recommended)**:
   ```http
   Authorization: Bearer your_admin_key_here
   ```
2. **Legacy Header**:
   ```http
   X-ADMIN-KEY: your_admin_key_here
   ```

> [!WARNING]
> Passing `?key=...` in the URL query string is rejected (`403`) so admin secrets never appear in server access logs or browser history.
> Repeated failed admin attempts trigger a temporary per-client `429` lockout (`LYRICA_ADMIN_MAX_FAILURES`, default `5`).

---

## Response Formats

### v2 Lyrics Endpoints (`/v2/lyrics`, `/lyrics`, `/lyrics/`)
- Success responses use the compact v2 format (`{"v": 2, "tier": "...", ...}`) with `ETag` and `X-Cache: HIT|MISS` headers (supports `If-None-Match` → `304 Not Modified`).
- Error responses use a concise error key such as `{"err": "not_found"}` or `{"err": "bad_tier", "allowed": [...]}`.

### Standard Envelope Endpoints (`/metadata`, `/trending/`, `/admin/*`, etc.)
- **Success**:
  ```json
  {
    "status": "success",
    "data": { ... }
  }
  ```
- **Error**:
  ```json
  {
    "status": "error",
    "error": {
      "message": "Human-readable error description",
      "timestamp": "2026-12-15T14:00:00.000000+00:00"
    }
  }
  ```

---

## HTTP Status Codes

| Code | Meaning | Common Cause |
|:---:|---|---|
| `200` | OK | Request succeeded |
| `304` | Not Modified | `If-None-Match` matched the response `ETag` |
| `400` | Bad Request | Missing `artist`/`song`, invalid `tier`, `duration`, `fields`, or unsupported `lang` |
| `403` | Forbidden | Missing or invalid `ADMIN_KEY` |
| `404` | Not Found | Route does not exist, or no provider had matching lyrics |
| `405` | Method Not Allowed | Wrong HTTP verb (e.g. `GET` instead of `POST` on `/cache/clear`) |
| `429` | Too Many Requests | Rate limit exceeded, or admin brute-force lockout triggered |
| `500` | Internal Server Error | Unexpected server error |
| `502` | Bad Gateway | Upstream service (e.g. JioSaavn, MusicBrainz, or Groq) returned an error |
| `503` | Service Unavailable | Server concurrency cap reached (`busy`), AI keys missing, or all providers down |
| `504` | Gateway Timeout | Upstream provider or LLM call exceeded its timeout |

---

## Rate Limiting & Security Headers

- **Sliding-Window Rate Limiter** (`src/api/deps.py`): Defaults to `15` requests per `60` seconds per client (`LYRICA_RATELIMIT_LIMIT` / `LYRICA_RATELIMIT_WINDOW`).
- **Trusted Proxy Handling**: `X-Forwarded-For` is ignored unless the direct peer IP is listed in `TRUSTED_PROXIES`, preventing header-spoofing bypasses.
- **Response Headers**:
  - `X-RateLimit-Limit`, `X-RateLimit-Remaining`, `X-RateLimit-Reset`
  - `X-Request-ID`
  - `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Content-Security-Policy`
