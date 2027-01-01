# Deployment Guide — Self-Hosting Lyrica in 512 MB RAM (`2.0.0b1`)

Lyrica `2.0.0b1` is tuned to run comfortably on a **single 512 MB RAM container** (measured locally: `~57 MB` baseline RSS, `~71 MB` post-benchmark RSS under 200 concurrent L1 requests).

---

## 1. The 512 MB RAM Budget Math

Why does `WEB_CONCURRENCY=1` + `LYRICA_PROFILE=low` matter so much?

| Component | `low` profile (`<= 512 MB`) | `balanced` profile (`< 2 GB`) |
|-----------|-----------------------------|-------------------------------|
| Workers (`WEB_CONCURRENCY`) | `1` | `min(2, cpus)` |
| Python + FastAPI + httpx baseline | ~57 MB | ~57 MB × workers |
| L1 byte-bounded LRU (`LYRICA_L1_MAX_MB`) | **32 MB** | 96 MB |
| Lookup concurrency (`LYRICA_MAX_CONCURRENT_LOOKUPS`) | **8** | 30 |
| `httpx` keepalive pool (`LYRICA_HTTPX_KEEPALIVE`) | **10** | 25 |
| Hedged `fast` parallel (`LYRICA_FAST_MAX_PARALLEL`) | **1** | 2 |
| Startup warmup (`LYRICA_WARMUP`) | `false` | `true` |

With **1 worker** and `LYRICA_PROFILE=low`:
```text
  ~60 MB  Python + FastAPI + 16–19 fetchers
+  32 MB  L1 cache cap (LYRICA_L1_MAX_MB)
+  ~40 MB  Headroom for JSON parsing, SQLite WAL, & TLS buffers
---------
 ~132 MB  Typical steady-state RSS  (plenty of safety margin inside 512 MB!)
```

Running **2 workers** doubles the baseline RSS, duplicates the L1 cache, and spawns extra SQLite writer threads — which is how 512 MB containers get OOM-killed.

> [!NOTE]
> `src/core/profiles.py:114` auto-selects `low` whenever cgroup memory is `<= 512 MB`, and `run.py` uses `resolve_profile().workers` as the default for `WEB_CONCURRENCY`. Setting `LYRICA_PROFILE=low` and `WEB_CONCURRENCY=1` explicitly in cloud dashboards makes it unmistakable.

---

## 2. Option A — Docker Minimal (No Redis, Easiest)

Best for personal / small-team self-hosting (10–500 req/hr). Uses L1 RAM + L3 disk JSON + SQLite WAL routing index on a Docker volume.

```bash
docker compose -f docker-compose.minimal.yml up -d --build
```

What `docker-compose.minimal.yml` configures for you:
- Exposes port `7860` (`${PORT:-7860}:7860`)
- Persistent volume `lyrica-data:/data` (`LYRICA_DATA_DIR=/data`)
- Hardened container: `read_only: true`, `tmpfs: /tmp:size=64M`, `security_opt: [no-new-privileges:true]`
- Health check hitting `GET http://localhost:7860/health`

To cap RAM to 512 MB, run with `LYRICA_PROFILE=low`:
```bash
LYRICA_PROFILE=low docker compose -f docker-compose.minimal.yml up -d --build
```

Check health:
```bash
curl -s http://localhost:7860/health/ready | python -m json.tool
```

---

## 3. Option B — Docker + Redis (`volatile-lru`)

Recommended when running **multiple workers**, sharing cache across restarts/replicas, or keeping disk ephemeral.

```bash
docker compose --profile redis up -d --build
```

### Why `volatile-lru` (and NOT `allkeys-lru`)?
In `docker-compose.yml`, Redis runs with `--maxmemory 256mb --maxmemory-policy volatile-lru`.
- **`volatile-lru`** only evicts keys that have a TTL (like cached lyrics `lyrica:lyrics:*`).
- **`allkeys-lru`** could silently evict **non-TTL** provider health/state keys (`lyrica:prov:*`), resetting circuit breakers and holds.

If you connect an external Redis instance (e.g., Upstash / Render Redis / ElastiCache), `python -m src.cli doctor` will check its eviction policy and warn you if it sees `allkeys-lru`.

---

## 4. Option C — Render (`render.yaml`)

Lyrica ships with `render.yaml` (`UNTESTED TEMPLATE`):

### Free Plan (`plan: free` — 512 MB RAM, Ephemeral Disk)
- Render does **not** allow persistent disks on `plan: free`.
- `render.yaml` uses:
  - `runtime: docker`
  - `plan: free`
  - `healthCheckPath: /health`
  - `PORT=7860`
  - `LYRICA_PROFILE=low`
  - `WEB_CONCURRENCY=1`
  - `LYRICA_DATA_DIR=/data`
  - `TRUST_PROXY=1`
  - `TRUSTED_PROXY_HOPS=1` (host-independent resolution behind Render's single proxy hop)
- Trade-off: on every redeploy/restart, L3 disk cache and `provider_index.sqlite` reset. (Optionally attach an external `REDIS_URL` to keep cache warm across deploys.)

### Starter Plan (`plan: starter` — Persistent Disk)
To keep cache and provider index across deploys on Render:
1. Change `plan: free` → `plan: starter` in `render.yaml`.
2. Uncomment the `disk:` block:
   ```yaml
   disk:
     name: lyrica-data
     mountPath: /data
     sizeGB: 1
   ```
3. Set `ADMIN_KEY` as a secret env var in the Render dashboard so it stays stable across deploys.

---

## 5. Production Environment Checklist

Set these secrets/flags via your platform's secret manager (never commit `.env`):

| Variable | Recommended Value | Why |
|----------|-------------------|-----|
| `LYRICA_ENV` | `production` | Enables production L1 TTL cap & hides raw exception details |
| `LYRICA_PROFILE` | `low` (512 MB) / `balanced` (1–2 GB) | Tunes L1 bytes, concurrency, httpx pool |
| `WEB_CONCURRENCY` | `1` (on 512 MB) | Avoids duplicate worker RSS |
| `ADMIN_KEY` | Strong random secret | Protects `/admin/*`, `/cache/clear`, `/v2/proxy/*`, `/config/*` |
| `TRUSTED_PROXIES` | Your reverse proxy CIDR(s) | Safe `X-Forwarded-For` & `CF-IPCountry` handling when `TRUSTED_PROXY_HOPS=0` |
| `TRUSTED_PROXY_HOPS` | `1` behind one proxy, else `0` | Trust the Nth `X-Forwarded-For` entry from the right (host-independent; proxy ports stripped) |
| `LYRICA_DATA_DIR` | `/data` | Keeps cache, SQLite index, and `admin_key` in one mount |
| `REDIS_URL` | Optional `rediss://...` | Shared L2 cache & atomic Lua token bucket/SWRR |
| `GROQ_API_KEY` | Optional `gsk_...` (comma-separated) | Enables `translate=true` / `romanize=true` |
| `LYRICA_METRICS` | `true` (optional) | Enables Prometheus `GET /metrics` (admin-gated by default) |

---

## 6. Post-Deploy Verification

```bash
# 1. Liveness & readiness
curl -s https://your-host/health | python -m json.tool
curl -s https://your-host/health/ready | python -m json.tool

# 2. Capabilities (check which providers & AI loaded)
curl -s https://your-host/v2/capabilities | python -m json.tool

# 3. Admin self-diagnostic (offline check)
curl -s -H "Authorization: Bearer $ADMIN_KEY" "https://your-host/admin/doctor" | python -m json.tool

# 3b. Verify proxy-aware client IP resolution
curl -s -H "Authorization: Bearer $ADMIN_KEY" "https://your-host/admin/client-ip" | python -m json.tool

# 4. Web status dashboard
# Open https://your-host/admin/status in your browser
```

Next: [USER_GUIDE.md](USER_GUIDE.md) · [SETUP_GUIDE.md](SETUP_GUIDE.md) · [WORD_SYNC_GUIDE.md](WORD_SYNC_GUIDE.md) · [TRANSLATION_GUIDE.md](TRANSLATION_GUIDE.md)
