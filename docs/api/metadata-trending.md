# Metadata, Trending, Analytics & System Endpoints

## Metadata

### `GET /metadata` (alias: `GET /metadata/`)

Fetches song metadata only (cover art, duration, genre, etc.) without lyrics.

- **Auth**: None (rate-limited)
- **Tags**: `Metadata`

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `artist` | `string` | **required** | Artist name (max `_MAX_TEXT_LEN` chars) |
| `song` | `string` | **required** | Song title (max `_MAX_TEXT_LEN` chars) |

```bash
curl "http://localhost:7860/metadata?artist=The+Beatles&song=Imagine"
```

Errors:
- `400`: Missing/blank or oversized `artist`/`song`
- `500`: Metadata fetch failure
- `504`: Metadata fetch timed out

---

## Trending

### `GET /trending/`

Returns trending songs for one or more supported country codes.

- **Auth**: None (rate-limited)
- **Tags**: `Catalog`

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `country` | `string` | `US` | Single country code from `Country` enum |
| `countries` | `string` | *(none)* | Comma-separated country codes (overrides `country`; deduplicated) |
| `limit` | `string` | `20` | Integer `1–100` (out-of-range clamped; non-integer falls back to `20`) |

```bash
curl "http://localhost:7860/trending/?country=US&limit=10"
```

Errors:
- `400`: Invalid `country` code (returns `valid_countries`)
- `500`: Upstream trending fetch failure

---

## Analytics

All analytics endpoints are rate-limited and require no auth. Numeric parameters (`limit`, `days`) are declared as strings so junk values gracefully fall back to defaults instead of returning `422`.

### `GET /analytics/top-queries/`

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `limit` | `string` | `20` | Integer `1–100` (clamped) |
| `country` | `string` | *(global)* | Optional `Country` code filter |
| `days` | `string` | *(all time)* | Optional lookback window in days (`1–3650`) |

### `GET /analytics/trending-by-country/`

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `limit` | `string` | `10` | Integer `1–100` (clamped) |

### `GET /analytics/trending-vs-queries/`

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `country` | `string` | `US` | `Country` code (`400` if invalid) |
| `limit` | `string` | `10` | Integer `1–100` (clamped) |

### `GET /analytics/trending-intersection/`

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `country` | `string` | `US` | `Country` code (`400` if invalid) |
| `limit` | `string` | `10` | Integer `1–100` (clamped) |

---

## Health Probes & Metrics

### `GET /health`

Lightweight async liveness probe (zero network I/O; never blocked by threadpool saturation). Not rate-limited.

```json
{
  "status": "healthy",
  "version": "2.0.0b1",
  "service": "Lyrica",
  "mode": "development",
  "uptime_seconds": 124.5,
  "timestamp": "2026-12-24T17:45:00+00:00"
}
```

### `GET /health/ready`

Async readiness probe that pings optional Redis in a threadpool and **never fails** when Redis is unavailable. Not rate-limited.

```json
{
  "status": "ready",
  "version": "2.0.0b1",
  "service": "Lyrica",
  "redis": "unavailable",
  "timestamp": "2026-12-24T17:45:00+00:00"
}
```

### `GET /metrics`

Prometheus exposition format (`text/plain; version=0.0.4; charset=utf-8`). Hidden from OpenAPI schema.

- Disabled by default (`404 {"error": "metrics disabled"}`). Set `LYRICA_METRICS=true` to enable.
- Requires admin auth (`403`) unless `LYRICA_METRICS_PUBLIC=true`.
- Exports `lyrica_l1_bytes`, `lyrica_l1_entries`, `lyrica_l1_evictions_total`, `lyrica_index_rows`, and per-provider `state`, `weight`, `headroom`, `strikes`, `p50_ms`, `p95_ms`.

---

## Web App & Static Assets

| Route | Auth | Description |
|-------|------|-------------|
| `GET /` | None | Landing page (HTML) |
| `GET /app` | None | Web application (`templates/index.html`, rate-limited, hidden from OpenAPI) |
| `GET /favicon.ico` | None | Empty `204 No Content` |
| `GET /static/{filename:path}` | None | Static assets served safely from `static/` with `realpath` + `commonpath` traversal protection |

---

## Deprecated Stubs (`410 Gone`)

| Route | Status | Message |
|-------|--------|---------|
| `GET /api/jiosaavn/search` | `410 Gone` | `"JioSaavn endpoints were removed because Lyrica is a lyrics-only API"` |
| `GET /api/jiosaavn/play` | `410 Gone` | Same as above |
