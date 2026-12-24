# Multi-Tier Caching

Lyrica uses a multi-tier, identity-normalized caching system (`src/cache.py`, `CACHE_VERSION = "v8"`) designed to minimize upstream provider calls, prevent cache stampedes, and stay strictly within container memory limits.

---

## Key Separation: Identity vs. View Keys

Lyrica separates stored records into two distinct key spaces:

1. **Raw Keys (identity-only)**: Keyed strictly by canonicalized song identity (normalized artist + title) and `CACHE_VERSION`. One raw record stores the richest observed lyrics payload regardless of whether the first caller asked for `plain`, `line`, `word`, or `lite=true`.
2. **View Keys (render-only)**: Keyed by canonical identity plus render parameters (`tier`, `lite`, `fields`, `translate`, `romanize`, `lang`, etc.). Read-time checks enforce `duration` tolerance and `allow_lower=false` so a cached lower-tier view (e.g., `line`) never satisfies a strict higher-tier request (`word`/`syllable`).

> **Why `allow_lower` is checked at read time**: On a view HIT in `src/api/lyrics.py`, if `not allow_lower_tier and tier_rank(hit_tier) < tier_rank(tier)`, Lyrica returns `404 {"err": "tier_unavailable", "tier": hit_tier}` instead of fragmenting the view cache with duplicate keys.

---

## Storage Tiers

```mermaid
flowchart LR
    Req["Lookup"] --> L1["L1: In-Memory Byte-Bounded LRU"]
    L1 -- MISS --> L2["L2: Redis (optional, REDIS_URL)"]
    L2 -- MISS --> L3["L3: Disk JSON ($LYRICA_DATA_DIR/cache_data)"]
    L3 -- MISS --> Fetch["Upstream Fetchers"]
    Fetch --> Write["Save L1 + L2 (CAS) + L3 (atomic + sweep)"]
```

| Tier | Backing Store | Bound / Eviction | Scope | Failure Mode |
|------|---------------|------------------|-------|--------------|
| **L1** | In-process `OrderedDict` LRU | Byte-bounded (`_L1_MAX_BYTES`, default from `resolve_profile().l1_max_mb`: 32 / 96 / 256 MB) | Single worker | Never fails |
| **L2** | Redis (`lyrica:lyrics:*`, optional) | TTL + Redis `volatile-lru` (recommended) | Shared across workers/nodes | Fail open; returns generic `"error": "unavailable"` in public stats |
| **L3** | Disk JSON (`$LYRICA_DATA_DIR/cache_data`) | Periodic sweep every `_SWEEP_EVERY_N_WRITES = 64` writes; caps `5000` files / `256 MiB` (`LYRICA_DISK_MAX_FILES`, `LYRICA_DISK_MAX_BYTES`) | Node-local across restarts (when disk is persistent) | Fail open; atomic temp-file `os.replace` |

### L1 TTL Defaults

- **Production (`LYRICA_ENV=production`)**: `min(CACHE_TTL, 43200)` (up to 12 hours).
- **Development**: `min(CACHE_TTL, 3600)` (up to 1 hour).
- `CACHE_TTL` defaults to `86400` seconds (24 hours) in `src/config.py` and `604800` (7 days) in `Dockerfile` / `docker-compose.yml`.

### Redis CAS (Compare-and-Swap) & Fail-Open Design

- When saving a raw record to Redis, Lyrica avoids overwriting a richer tier with a lower tier from a concurrent worker.
- If Redis is unreachable, misconfigured, or not installed (`redis` package is optional), all cache reads/writes log at debug level and fall back seamlessly to L1 + L3.
- In `cache_stats()`, Redis connection errors are redacted to `"error": "unavailable"` so internal hostnames or credentials never leak on public `/cache/stats` or `/v2/health`.

---

## Stale-While-Revalidate (SWR)

- Raw and view records support a soft TTL plus a grace window (`_GRACE_TTL`, default `7 * 86400` seconds via `LYRICA_CACHE_GRACE_TTL`).
- When a hit falls inside the grace window (`is_stale = True`), Lyrica returns the cached payload immediately to keep tail latency low and schedules a background refresh bounded by `_bg_refresh_sem`.
- On save (`src/lyrics_core.py`), stale existing records (`existing_pair[1] == True`) are treated as replaceable so freshly fetched lyrics are always persisted rather than discarded in favor of an expired record.

---

## Singleflight Stampede Coalescing (`src/core/singleflight.py`)

When multiple concurrent requests miss the cache for the exact same song identity:

1. The first caller registers an in-flight entry and executes the upstream fetch.
2. Subsequent callers await the same shared result instead of multiplying outbound provider traffic.
3. Timeout accounting (`_timeouts`) is updated under the internal lock.

---

## Negative Cache (`src/core/negative_cache.py`)

Confirmed "not found" tracks are cached for a short TTL (`LYRICA_NEGATIVE_TTL`, default `3600` seconds) to protect upstream quotas from repeated misses:

- **Strict write rule**: An absence entry is written **only** when at least one provider definitively answered "no such song" **and** zero providers errored. Timeouts, HTTP 429/5xx, or auth failures are **never** cached as absence.
- **Layered storage**: L1 in-memory dict (`_MAX_ENTRIES = 5000`) → L2 disk JSON (`$LYRICA_DATA_DIR/cache_data/negative_cache`, capped at `2000` files / `16 MiB`) → Redis (`lyrica:neg:*`, optional).

---

## Translation Cache (`src/translation_cache.py`)

Optional Groq LLM translations and romanizations are cached separately (normalized text hash + target language + mode) across an in-memory LRU (`_TRANS_MEM_CACHE`, entry-capped at `1000`), disk JSON (`$LYRICA_DATA_DIR/cache_data/translations`), and optional Redis so identical lyric lines are never re-billed to Groq.

---

## Tier Upgrade in Background

If a cached raw record has a lower tier (e.g., `line`) than what a caller prefers and `allow_lower=true`, Lyrica can serve the available record immediately and opportunistically schedule a background upgrade attempt to a richer tier (`word` or `syllable`).

---

## Related Docs

- [Architecture Overview](overview.md)
- [Fallback Hierarchy & Routing](fallback.md)
- [Environment Variables](../configuration/environment.md)
- [Administration API](../api/administration.md)
