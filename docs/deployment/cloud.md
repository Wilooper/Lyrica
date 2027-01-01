# Cloud Deployment

Lyrica runs anywhere that supports Docker or Python 3.11+ ASGI apps. Baseline local measurements for a single worker are ~`57 MB` RSS on import and ~`71 MB` RSS after a mock load benchmark (`700+ rps` L1 cache hits), easily serving 10–20 daily users (~250 req/hr peak).

## Render (`render.yaml` — UNTESTED TEMPLATE)

The repository includes `render.yaml` targeting a constrained **512 MB RAM** Docker Web Service:

- `plan: free`
- `healthCheckPath: /health`
- `PORT: "7860"`
- `LYRICA_PROFILE: low` (caps L1 cache at `32 MB`, lookup concurrency at `8`, keepalive at `10`, warmup `false`, `workers=1`)
- `WEB_CONCURRENCY: "1"` (explicitly keeps a single Uvicorn worker; `run.py` also derives defaults from `resolve_profile().workers`)
- `LYRICA_DATA_DIR: /data`
- `TRUST_PROXY: "1"` and `TRUSTED_PROXY_HOPS: "1"` (host-independent `X-Forwarded-For` resolution for one proxy hop, even when Render's proxy IP is dynamic; use `TRUSTED_PROXY_HOPS=0` + `TRUSTED_PROXIES` if you know proxy CIDRs)

### Render Persistent Disk Caveat

- **`plan: free` does NOT support persistent disks** on Render. `render.yaml` keeps the `disk:` block commented out so the free blueprint validates. On `plan: free`, `/data` is ephemeral (rebuilt on deploy/restart) and instances sleep after idle periods.
- To persist `provider_index.sqlite`, `cache_data/`, and `admin_key` across restarts, upgrade to `plan: starter` (or higher) and uncomment the `disk:` block in `render.yaml`, or attach an external Redis instance via `REDIS_URL`.
- Always set `ADMIN_KEY` as a secret environment variable in the Render dashboard so it stays stable across ephemeral restarts.

## Fly.io (`fly.toml` — UNTESTED TEMPLATE)

`fly.toml` builds from `Dockerfile`, runs on internal port `7860`, sets `LYRICA_PROFILE = "balanced"`, `LYRICA_DATA_DIR = "/data"`, `TRUST_PROXY = "1"`, `TRUSTED_PROXY_HOPS = "2"`, and mounts `lyrica_data` at `/data`. Use **2 hops** on Fly because Fly appends the app's own address as the last `X-Forwarded-For` entry, so the real client is second from the right. For 512 MB VMs, override `LYRICA_PROFILE = "low"` and `WEB_CONCURRENCY = "1"`.

## Railway (`railway.toml` — UNTESTED TEMPLATE)

`railway.toml` builds via `DOCKERFILE`, probes `/health` with a 30s timeout, and sets `restartPolicyType = "ON_FAILURE"`. Set `PORT=7860`, `LYRICA_PROFILE=low` (for 512 MB plans), `WEB_CONCURRENCY=1`, and `ADMIN_KEY` in Railway variables.

## Vercel (`vercel.json`)

`vercel.json` rewrites all routes to `/run.py`, which lazily exports `app` for ASGI compatibility.

> **Limitations:** Vercel serverless functions have an ephemeral filesystem (no persistent `/data` or SQLite WAL index) and cold-start overhead. Use Redis (`REDIS_URL`) if you need shared caching across invocations, and prefer Docker/Render/Fly/Railway for full Lyrica features.

## Recommended Cloud Checklist

1. Set `LYRICA_ENV=production`, `LYRICA_PROFILE=low` (on 512 MB RAM), and `WEB_CONCURRENCY=1`.
2. Set `ADMIN_KEY` explicitly in platform secrets.
3. Configure `TRUSTED_PROXY_HOPS` (e.g. `1` for a single edge proxy) or `TRUSTED_PROXIES` (CIDR/IP allowlist with hops `0`). If you launch Uvicorn directly instead of `python run.py`, add `--no-proxy-headers`.
4. Set `LOG_LEVEL=WARNING` (and `LOG_FORMAT=json` if using a log aggregator).
5. If using Redis, configure `--maxmemory-policy volatile-lru`.
6. Optionally set `LYRICA_DOCS=false` on public instances if you want to hide Swagger/OpenAPI.
