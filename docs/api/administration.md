# Administrative & System APIs

This guide covers health probes, cache inspection/clearing, proxy pool management, and runtime configuration endpoints.

---

## 1. Health & Readiness Probes

### Liveness (`GET /health`)
An `async` endpoint with zero network I/O and zero threadpool dependency, so liveness probes stay fast even under heavy lookup traffic.

```http
GET /health
```

```json
{
  "status": "healthy",
  "version": "2.0.0b1",
  "service": "Lyrica",
  "mode": "production",
  "uptime_seconds": 120.4,
  "timestamp": "2026-12-15T14:00:00+00:00"
}
```

### Readiness (`GET /health/ready`)
Asynchronously checks optional Redis connectivity. Because Redis is optional, `/health/ready` still returns `200` when Redis is unavailable.

```json
{
  "status": "ready",
  "version": "2.0.0b1",
  "service": "Lyrica",
  "redis": "connected",
  "timestamp": "2026-12-15T14:00:00+00:00"
}
```

---

## 2. Cache Management

### Public Cache Statistics (`GET /cache/stats`)
Returns L1 memory counts, L2 Redis status, L3 disk file count, and negative-cache stats. Filesystem paths (`cache_dir`) are redacted.

### Clear All Caches (`POST /cache/clear`)
**Admin-only.** Purges L1 memory, L2 Redis (`lyrica:*` via `SCAN`), L3 disk files, negative cache, translation cache, and metadata cache.

```bash
curl -X POST "http://127.0.0.1:5002/cache/clear" \
     -H "Authorization: Bearer your_admin_key"
```

---

## 3. Proxy Pool Administration (`/v2/proxy/*`)

All `/v2/proxy/*` endpoints require admin authentication (`Authorization: Bearer ...` or `X-ADMIN-KEY`).

| Method | Route | Purpose |
|---|---|---|
| `GET` | `/v2/proxy/list` | List active proxies (credentials masked as `****:****`) |
| `POST` | `/v2/proxy/set` | Add a proxy URL (`{"proxy": "http://..."}`) |
| `DELETE` | `/v2/proxy/remove` | Remove a proxy URL (`{"proxy": "http://..."}`) |
| `POST` | `/v2/proxy/clear` | Remove all proxies from the pool |

---

## 4. Runtime Configuration (`/config/*`)

Both endpoints require admin authentication. Proxy URLs are masked and filesystem paths (`config_path`, `cache.dir`) are redacted in the response.

| Method | Route | Purpose |
|---|---|---|
| `GET` | `/config/status` | Inspect active `.lyrica.config` values (masked/redacted) |
| `POST` | `/config/reload` | Reload `.lyrica.config` from disk without restarting |

> [!NOTE]
> Failed admin authentication attempts are tracked per client IP. After `LYRICA_ADMIN_MAX_FAILURES` (default `5`) invalid attempts within `LYRICA_ADMIN_FAILURE_WINDOW` (default `300s`), the client receives `429 Too Many Requests` for `LYRICA_ADMIN_LOCKOUT_SECONDS` (default `300s`).
