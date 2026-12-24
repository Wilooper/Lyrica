# Fallback Hierarchy & Provider Routing

Lyrica orchestrates **19 registered providers** (`src/fetch_controller.py`, `src/core/providers.py`) using sync-tier phases, Smooth Weighted Round-Robin (SWRR) load balancing, a per-provider health state machine, and a SQLite WAL routing index.

---

## Sync Tiers & Phase Chain

Lyrica orders sync fidelity as:

```
plain  <  line  <  word  <  syllable
```

Capability tables (`_WORD_CAPABLE`, `_SYLLABLE_CAPABLE`, `_PLAIN_ONLY`) are **derived dynamically** from each fetcher's declared `tiers` attribute in `src/sources/` rather than hardcoded lists.

### Default Phase Escalation

When `pass_param=false` (default):

| Requested Tier | Phase Chain |
|----------------|-------------|
| `syllable` | `syllable`-capable providers → `word`-capable providers → all eligible (`line`) |
| `word` | `word`-capable providers → all eligible (`line`) |
| `line` | All eligible providers (`line`) |
| `plain` | `_PLAIN_ONLY` providers first (saves richer provider quota) → remaining eligible |

`_build_sync_phases()` intersects every phase with the active `source_names` filter so an explicit `&sequence=` or `apple_music` exclusion (`timestamps=false`) is always respected.

When `pass_param=true`, the caller's `sequence` executes in a single phase with no tier fallback.

---

## SWRR Load Balancing (`src/core/providers.py`)

Within each phase, `providers.rank()` orders candidate providers using **Smooth Weighted Round-Robin (SWRR)** combined with dynamic multipliers:

- **Configured base weights**: Optional per-provider overrides from `.lyrica.config` `[providers]`.
- **Script & region multipliers**: Prioritizes regional catalogs when non-Latin scripts are detected (`src/core/script_detect.py`), e.g., Korean (`melon`, `vibe`, `genie`), Chinese (`kugou`, `qqmusic`, `kuwo`, `netease`), Japanese (`petitlyrics`).
- **Routing index priors** (`src/core/provider_index.py`): Offloaded via `asyncio.to_thread(idx.get_priors)` inside `fetch_controller.py`. Uses observed hit rates, best observed tier, and weighted average latency from `$LYRICA_DATA_DIR/provider_index.sqlite` (or Redis `lyrica:idx:*`).
- **Redis-shared SWRR state**: When Redis is configured, `swrr_next_redis()` synchronizes round-robin counters across workers/containers (`lyrica:lb:*`).

---

## Health State Machine

Every provider call passes through `try_acquire()` → `slot()` → `record_outcome()` inside `src/core/providers.py` so a slow, rate-limited, or broken upstream cannot stall the rest of the API.

```mermaid
stateDiagram-v2
    [*] --> healthy
    healthy --> degraded: intermittent errors / high latency
    degraded --> healthy: consecutive successes
    degraded --> suspect: error threshold crossed
    suspect --> healthy: recovery check passes
    suspect --> held: persistent failure / 429 / 401
    held --> probing: hold timer expires (ownership-checked probe lock)
    probing --> healthy: canary probe succeeds
    probing --> held: canary probe fails (backoff)
    healthy --> disabled: admin / LYRICA_DISABLED_PROVIDERS
    degraded --> disabled: admin / LYRICA_DISABLED_PROVIDERS
    suspect --> disabled: admin / LYRICA_DISABLED_PROVIDERS
    held --> disabled: admin / LYRICA_DISABLED_PROVIDERS
    disabled --> healthy: admin enable
```

| State | Behavior |
|-------|----------|
| `healthy` | Normal SWRR eligibility and full configured RPM quota |
| `degraded` | Still eligible, reduced effective priority |
| `suspect` | Temporarily skipped (`try_acquire` returns `False, "suspect"`) until cooldown expires |
| `held` | Circuit open (`try_acquire` returns `False, "held"`) until hold duration elapses, then transitions to `probing` |
| `probing` | Only canary probe requests (`allow_probing=True`) are admitted; guarded by an ownership-checked Redis/local probe lock |
| `disabled` | Hard-disabled via `LYRICA_DISABLED_PROVIDERS` or `POST /admin/providers/{name}/disable` |

### Rate Limiting & Bulkhead

- **Token Bucket**: Defaults to 15 RPM per provider (`apple_music`: 20 RPM) with a `0.85` safety factor, overridable via `LYRICA_PROVIDER_<NAME>_RPM` or `.lyrica.config`. In multi-node deployments, `redis_try_acquire_bucket()` executes an atomic Lua script (`_TOKEN_BUCKET_LUA`) using `KEYS`/`ARGV`.
- **Concurrency Bulkhead**: Limits concurrent in-flight requests per provider (`LYRICA_PROVIDER_CONCURRENCY`, default `8`).
- **Persistence**: Health and cooldown state persist across restarts via Redis (`lyrica:prov:*`) and `$LYRICA_DATA_DIR/provider_state.json`. All storage errors fail open.

---

## Typed `ProviderError` Contract

Fetchers (`src/sources/base_fetcher.py`) must distinguish **clean absence** from **provider failure**:

- Return **`None`** *only* when the song genuinely does not exist (e.g., HTTP 404 when `not_found_is_404=True`, or empty search results).
- Raise a **`ProviderError` subclass** on any transport or upstream failure:
  - `ProviderTimeout`
  - `ProviderConnectError`
  - `ProviderRateLimited` (carries parsed `Retry-After`)
  - `ProviderAuthError` (HTTP 401/403)
  - `ProviderHTTPError` (other non-200 status codes)
  - `ProviderBadResponse` (invalid JSON/XML/KRC/TTML payload)

On `fetch_by_id` fallback in `src/fetch_controller.py`, `ProviderRateLimited` and `ProviderAuthError` are re-raised rather than masked as stale index entries so extra provider quota is never burned.

---

## Hedged Fast Mode (`fast=true`)

When callers pass `?fast=true`, `fetch_controller.py` dispatches up to `fast_max_parallel` candidates concurrently (profile default: `1` on `low`, `2` on `balanced`, `3` on `high`), returning the first verified hit and cancelling slower in-flight attempts.

---

## Related Docs

- [Architecture Overview](overview.md)
- [Multi-Tier Caching](caching.md)
- [Providers Overview](../providers/overview.md)
- [Administration API](../api/administration.md)
