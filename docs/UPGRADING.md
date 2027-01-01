# Upgrading to Lyrica `2.0.0b1`

This guide summarizes breaking changes and migration steps when upgrading from older Lyrica releases (`1.x` / early `2.0` alphas).

## Key Breaking Changes

1. **FastAPI + Uvicorn (no Flask/Gunicorn)**
   - Run with `python run.py` or `uvicorn src.asgi:app --host 0.0.0.0 --port 7860 --no-proxy-headers` (Uvicorn proxy-header rewriting must stay disabled so `src/api/deps.py` resolves client IPs consistently).
   - Default port is `7860` (`PORT`).
2. **Cache schema `CACHE_VERSION = "v8"`**
   - Identity-only raw keys and render-only view keys.
   - Run `python -m src.cli migrate-cache` after upgrading if you keep an existing disk cache.
3. **Single data directory (`LYRICA_DATA_DIR`)**
   - Defaults to `./data` locally and `/data` in Docker.
   - Stores `cache_data/`, `provider_index.sqlite`, `provider_state.json`, and auto-generated `admin_key`.
4. **Stricter security defaults**
   - `?key=` query auth is **removed**. Use `Authorization: Bearer <ADMIN_KEY>` or `X-ADMIN-KEY: <ADMIN_KEY>`.
   - `/v2/proxy/set` and `/v2/proxy/remove` accept JSON bodies **only** (query param `?proxy=` removed).
   - `ADMIN_KEY` is no longer printed in plaintext to stdout on auto-generation or `cli init`.
   - `cache_stats()` no longer exposes raw Redis exception strings on public endpoints.
   - `TRUSTED_PROXIES` governs `X-Forwarded-For` (rightmost untrusted hop) and `CF-IPCountry` when `TRUSTED_PROXY_HOPS=0`; set `TRUSTED_PROXY_HOPS=N` to trust the Nth entry from the right for host-independent proxy setups. `GET /admin/client-ip` reports the resolved peer/header/key.
5. **Hardware-aware runtime profiles (`LYRICA_PROFILE`)**
   - `run.py` now derives default `WEB_CONCURRENCY` from `resolve_profile().workers` (and lazily exports `app` for `run:app` / Vercel).
   - Cgroup memory `<= 512 MB` now auto-selects `low` (instead of `balanced`).
   - Profile defaults are enforced on L1 byte cap (`LYRICA_L1_MAX_MB`), lookup semaphore (`LYRICA_MAX_CONCURRENT_LOOKUPS`), `httpx` keepalive (`LYRICA_HTTPX_KEEPALIVE`), and `fast_max_parallel`.
6. **Removed / retired endpoints**
   - `/suggestion` removed.
   - `/api/jiosaavn/*` return `410 Gone`.
   - No Supabase / Postgres dependency exists in `2.0.0b1`.
7. **Lyrics response format and removed query flags**
   - `/lyrics/` (and `/lyrics`) returns the **v2 format**, not the v1 JSON format; it matches `/v2/lyrics`. Update clients that parse the v1 response shape.
   - `word=true` and `syllabus=true` are now ignored. Use `tier=word` / `tier=syllable` instead.

## Upgrade Checklist

1. Pull the new code or Docker image and install updated dependencies (`pip install -r requirements.txt`).
2. Update `.env` using `.env.example` (set `LYRICA_DATA_DIR`, `LYRICA_PROFILE`, `ADMIN_KEY`, and `TRUSTED_PROXIES` as needed).
3. Update `.lyrica.config` to `config_version = 2` (compare with `.lyrica.config.example`).
4. If using Redis, ensure `--maxmemory-policy volatile-lru`.
5. On Render `plan: free`, set `WEB_CONCURRENCY=1`, `LYRICA_PROFILE=low`, and do not attach a `disk:` block.
6. Run diagnostics and cache migration:

```bash
python -m src.cli check
python -m src.cli doctor
python -m src.cli migrate-cache
```

7. Restart the service and verify `/health` and `/v2/health`.
