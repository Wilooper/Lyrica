# Architecture Decisions (DECISIONS.md)

Verified architecture decision records (ADRs) for Lyrica (`2.0.0b1`). All decisions reflect the actual codebase state as of `2026-12-20`.

## ADR-001: Multi-Tier Local Cache + Optional Redis + SQLite WAL Index (No Supabase/Postgres)
- **Status**: Accepted
- **Context**: A low-traffic lyrics aggregator needs fast repeated reads without external database overhead or paid managed Postgres instances.
- **Decision**: Use a four-part persistence architecture (zero Supabase/Postgres/SQLAlchemy dependencies anywhere in `src/`, `requirements.txt`, or `pyproject.toml`):
  1. **L1 Memory LRU** (`src/cache.py`): byte-bounded in-process cache (`_L1_MAX_BYTES`, default derived from `resolve_profile().l1_max_mb`).
  2. **L2 Redis** (`src/cache.py`, optional via `REDIS_URL`): distributed cache (`lyrica:lyrics:*`). All failures fail open.
  3. **L3 Disk JSON** (`src/cache.py`): `$LYRICA_DATA_DIR/cache_data` with periodic sweep (`_SWEEP_EVERY_N_WRITES = 64`, capped at `5000` files / `256 MiB`).
  4. **Routing Index** (`src/core/provider_index.py`): SQLite WAL (`$LYRICA_DATA_DIR/provider_index.sqlite`) storing only routing pointers/stats (never lyrics), with Redis fallback (`lyrica:idx:*`) and batched writer thread.
- **Consequences**: Single-node self-hosting works with zero external services; Redis is purely opt-in for multi-node deployments.

## ADR-002: Single-Worker `LYRICA_PROFILE=low` on 512 MB Containers (Render Free)
- **Status**: Accepted
- **Context**: Render's free tier provides ~512 MB RAM and does not support persistent disks. Spawning 2 Uvicorn workers plus a parent arbiter importing `src.asgi:app` doubles RSS, L1 cache, HTTP pools, and SQLite writer threads.
- **Decision**:
  - `src/core/profiles.py:114`: classify `mem_mb <= 512` (inclusive) as `low` (`l1_max_mb=32`, `workers=1`, `lookup_concurrency=8`).
  - `run.py`: export `app` lazily via module `__getattr__("app")` so multi-worker arbiters do not instantiate the app in the parent process; default `workers` from `resolve_profile().workers`.
  - `render.yaml`: set `LYRICA_PROFILE: low`, `WEB_CONCURRENCY: "1"`, and remove active `disk:` under `plan: free` (commented out noting persistent disk requires `plan: starter`).
  - Wire `resolve_profile()` defaults into `src/cache.py` (`l1_max_mb`), `src/api/lyrics.py` (`lookup_concurrency`), and `src/sources/base_fetcher.py` (`httpx_keepalive`).
- **Consequences**: Baseline RSS ~56.8 MB (post-mock-benchmark ~70.8 MB) fits comfortably inside 512 MB. L3 disk cache and SQLite index are ephemeral on Render free tier across redeploys.

## ADR-003: JSON-Body-Only Credentials on `/v2/proxy/set` and `/v2/proxy/remove`
- **Status**: Accepted
- **Context**: Proxy URLs may embed credentials (`user:pass@host`). Accepting `?proxy=...` in query strings exposes credentials in reverse-proxy logs, browser history, and analytics.
- **Decision**: Remove the `?proxy=` query-parameter fallback in `src/api/admin.py` for `/v2/proxy/set` and `/v2/proxy/remove` so proxy URLs are accepted only via JSON request body. Add `*ADMIN_AUTH` metadata to the hidden `POST /v2/proxy/remove` alias.
- **Consequences**: Breaking change for callers passing `?proxy=` in query strings; `openapi.json` must be regenerated via `python scripts/dump_openapi.py`.

## ADR-004: Rightmost Untrusted Hop for `X-Forwarded-For` & Trusted-Proxy Gate for `CF-IPCountry`
- **Status**: Accepted
- **Context**: Taking index `[0]` of `X-Forwarded-For` lets clients spoof their IP when a proxy appends to the header, bypassing rate limits and admin brute-force lockout. Separately, `CF-IPCountry` was trusted via `TRUST_PROXY=1` without checking the connecting peer.
- **Decision**:
  - `src/api/deps.py`: when the direct peer is in `TRUSTED_PROXIES`, walk `X-Forwarded-For` right-to-left and select the rightmost untrusted valid IP (fallback to leftmost valid hop only if all hops are trusted).
  - `src/api/lyrics.py`: require both `TRUST_PROXY` and `_is_trusted_proxy(peer)` before trusting `CF-IPCountry`.
- **Consequences**: Eliminates client-side IP and country spoofing behind standard appending reverse proxies.

## ADR-005: Atomic Redis Token Bucket & Redacted Error/Secret Handling
- **Status**: Accepted
- **Context**: Distributed rate/quota state requires atomic refill/deduction without races, and public health/stats endpoints or logs must not leak internal Redis hostnames, credentials, or auto-generated admin keys.
- **Decision**:
  - `src/core/provider_store.py`: execute token-bucket refill + deduction atomically via Redis Lua script (`_TOKEN_BUCKET_LUA`) using `KEYS`/`ARGV`; persist fallback state to `$LYRICA_DATA_DIR/provider_state.json`.
  - `src/cache.py`: return generic `"error": "unavailable"` in `cache_stats()` for Redis failures (raw exception logged at debug level).
  - `src/config.py` / `src/cli.py`: never print plaintext generated `ADMIN_KEY` to stdout (report only the file path).
  - `src/core/providers.py`: broaden `_URL_AUTH_RE` to redact `http`, `https`, `socks5`, `socks5h`, `redis`, and `rediss` URL userinfo (including empty-username `:pass@` and token-only `tok@`).
- **Consequences**: Safer log drains and public diagnostics; multi-node Redis state remains race-free.

## ADR-006: Read-Time Enforcement of `allow_lower=false` on Cached Views
- **Status**: Accepted
- **Context**: View cache keys omitted `allow_lower`, allowing a cached `allow_lower=true` lower-tier hit (e.g. `line`) to satisfy a later `allow_lower=false` request for `word`.
- **Decision**: On view cache HIT in `src/api/lyrics.py`, return `404 {"err": "tier_unavailable", "tier": hit_tier}` when `not allow_lower_tier and tier_rank(hit_tier) < tier_rank(tier)`.
- **Consequences**: Prevents cache poisoning without fragmenting view cache keys.
