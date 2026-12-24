# Architecture Overview

Lyrica `2.0.0b1` is an async-native **FastAPI + Uvicorn** application (`src/asgi.py`, `run.py`) designed to deliver low-latency lyrics aggregation with strict memory bounds, stampede protection, and resilient multi-provider routing.

---

## High-Level System Map

```mermaid
flowchart TB
    Client["HTTP Client"] --> Uvicorn["Uvicorn ASGI (uvloop/httptools)"]
    Uvicorn --> MW["Middleware: X-Request-ID, CSP, Security Headers, CORS (opt)"]
    MW --> Routers["FastAPI Routers (src/api/*)"]
    Routers --> Lyrics["lyrics.py (/v2/lyrics, /lyrics)"]
    Routers --> Meta["meta.py (/health, /v2/health, /v2/capabilities, /metrics)"]
    Routers --> Admin["admin.py (/admin/*, /cache/*, /v2/proxy/*, /config/*)"]
    Routers --> Catalog["catalog.py (/metadata, /trending/, /analytics/*)"]
    Routers --> Misc["misc.py + home.py (/, /app, /static/*)"]

    Lyrics --> ViewCache["View Cache (L1 → L2 Redis → L3 Disk)"]
    Lyrics --> SF["Singleflight Coalescer (src/core/singleflight.py)"]
    SF --> RawCache["Raw Cache + Negative Cache"]
    SF --> Fetch["fetch_controller.py"]
    Fetch --> Idx["ProviderRoutingIndex (SQLite WAL / Redis)"]
    Fetch --> LB["providers.py (SWRR + Health State Machine)"]
    LB --> Sources["src/sources/* (pooled httpx.AsyncClient)"]
    Fetch --> Verifier["verifier.py (confidence & duration)"]
    Lyrics --> Groq["groq_processor.py (optional LLM translate/romanize)"]
```

---

## Entry Points & Lifespan

- **`run.py`**: Production entrypoint. Lazily exports `app` via module `__getattr__("app")` so multi-worker Uvicorn arbiters do not instantiate `src.asgi:app` in the parent process. Selects `uvloop` / `httptools` when installed and derives default worker count from `resolve_profile().workers` (honoring `WEB_CONCURRENCY`).
- **`src/asgi.py`**: Defines `create_app()` and module-level `app`. Mounts the 6 native FastAPI routers (`meta`, `lyrics`, `misc`, `admin`, `catalog`, `home`), validation/HTTP exception handlers, request-ID & security-header middleware, and optional `CORSMiddleware` (`LYRICA_CORS_ORIGINS`).
- **Lifespan (`_lifespan`)**:
  1. Resolves the runtime profile (`src/core/profiles.py`) and logs profile bounds, event-loop implementation, and `orjson` status.
  2. When `warmup` is enabled (and not disabled via `LYRICA_WARMUP=false`), launches a time-boxed (5s) background task (`_startup_warmup()`) that scans recent `.json` files via `asyncio.to_thread` and preloads up to 25% of the L1 byte budget.
  3. On shutdown, cancels/awaits `_warmup_task` if still running and closes `get_provider_index()`.

---

## Hardware-Aware Runtime Profiles (`src/core/profiles.py`)

`resolve_profile()` inspects `LYRICA_PROFILE` or cgroup memory limits (`mem_mb <= 512` → `low`, `< 2048` → `balanced`, else `high`):

| Profile | `workers` | `l1_max_mb` | `lookup_concurrency` | `httpx_keepalive` | `fast_max_parallel` | `warmup` |
|---------|-----------|-------------|----------------------|-------------------|---------------------|----------|
| `low` | `1` | `32` | `8` | `10` | `1` | `False` |
| `balanced` | `min(2, cpu)` | `96` | `30` | `25` | `2` | `True` |
| `high` | `min(4, cpu)` | `256` | `80` | `50` | `3` | `True` |

Profile defaults feed directly into `run.py` (`workers`), `src/cache.py` (`_L1_MAX_BYTES`), `src/api/lyrics.py` (`_MAX_CONCURRENT_LOOKUPS`), and `src/sources/base_fetcher.py` (`httpx.Limits.max_keepalive_connections`), while allowing explicit environment-variable overrides.

---

## Request Lifecycle (`GET /v2/lyrics`)

1. **Middleware & Rate Limit**: Sanitizes/assigns `X-Request-ID`, applies `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and strict CSP. `rate_limit()` (`src/api/deps.py`) keys clients via rightmost untrusted hop in `X-Forwarded-For` when the peer is in `TRUSTED_PROXIES` (and collapses IPv6 to `/64`).
2. **Validation & Canonicalization**: Validates `artist`, `song`, `tier`, `fields`, `duration`, `lang`/`language` (against `SUPPORTED_LANGUAGES`), and optional `.lyrica.config` defaults.
3. **View Cache Lookup**: Computes a render-only view key. On HIT, checks duration tolerance and enforces `allow_lower=false` (`404 {"err": "tier_unavailable", "tier": hit_tier}` if cached tier is lower than requested). If `is_stale`, serves immediately and triggers a background SWR refresh.
4. **Concurrency Gate & Singleflight**: Acquires the per-loop lookup semaphore (`_MAX_CONCURRENT_LOOKUPS`) and coalesces identical concurrent misses via `src/core/singleflight.py` so only one upstream fetch runs per identity.
5. **Raw & Negative Cache**: Checks identity-only raw storage (`CACHE_VERSION = "v8"`) and the short-TTL negative cache (`src/core/negative_cache.py`). Only confirmed "not found" results (where at least one provider returned clean absence and zero providers errored) are negatively cached.
6. **Provider Routing & Verification**: `src/fetch_controller.py` consults `ProviderRoutingIndex` priors (via `asyncio.to_thread`), ranks eligible providers with SWRR (`providers.rank()`), calls fetchers through the shared pooled `httpx.AsyncClient`, and validates results with `src/core/verifier.py` (confidence score and `DURATION_TOLERANCE_MS`).
7. **Persist, Project & Return**: Stores the raw canonical record (ignoring stale existing entries), records routing metadata asynchronously in the batched SQLite WAL writer, derives the requested response view via `derive_view()`, optionally applies Groq translation/romanization (`src/groq_processor.py`), caches the rendered view, and returns JSON with `X-Cache`, `X-Cache-Tier`, and `ETag` (`304 Not Modified` supported).

---

## Core Subsystems

| Module | Responsibility |
|--------|----------------|
| `src/core/normalizer.py` | Canonical track identity & dynamic default source sequence |
| `src/core/tiers.py` | Sync tiers (`plain < line < word < syllable`), `detect_tier()`, `derive_view()` |
| `src/core/ttml.py` | Linear O(n) `HTMLParser`-based TTML parser (512 KiB size cap) |
| `src/core/verifier.py` | Confidence scoring, wrong-song rejection, `DURATION_TOLERANCE_MS` |
| `src/core/singleflight.py` | Async stampede coalescing with timeout tracking |
| `src/core/negative_cache.py` | Short-TTL absence cache (L1 dict + L2 disk/Redis) |
| `src/core/providers.py` | Token-bucket quota, bulkhead, health state machine, SWRR balancer, `redact()` |
| `src/core/provider_store.py` | Redis (`lyrica:prov:*`, `lyrica:lb:*`, Lua token bucket) & `provider_state.json` |
| `src/core/provider_index.py` | SQLite WAL routing index (`provider_index.sqlite`) + Redis fallback (`lyrica:idx:*`) |
| `src/core/proxy_policy.py` | Per-provider proxy resolution policy |
| `src/sources/base_fetcher.py` | `BaseFetcher`, per-loop pooled `httpx.AsyncClient`, typed `ProviderError` hierarchy |
| `src/cache.py` | Multi-tier L1/L2/L3 lyrics cache (`CACHE_VERSION = "v8"`) with Redis CAS & disk sweeps |

> For background on why this stack avoids external databases like Supabase/Postgres, see [DECISIONS.md](../../DECISIONS.md).
