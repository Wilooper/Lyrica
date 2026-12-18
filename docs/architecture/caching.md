# Multi-Tier Caching Architecture

Lyrica uses a **two-key, three-tier** caching architecture (`src/cache.py`) designed to minimize external network calls, eliminate cache stampedes, and keep disk usage bounded.

---

## 1. Two-Key Design: Raw vs. View (`CACHE_VERSION = "v8"`)

A common mistake in API design is hashing every query flag into a single cache key. If one client asks for `tier=word` and the next asks for `tier=plain` for the same song, a single-key cache would fetch the song from upstream providers twice.

Lyrica separates **what the song is** from **how it is formatted**:

```mermaid
graph TD
    Req["Incoming Request"] --> ViewKey["1. Build View Key<br/>(song + tier + lite + fields + lang)"]
    ViewKey --> ViewLookup{"View Cache Hit?"}
    ViewLookup -- Yes --> FastReturn["Return pre-serialized JSON bytes (~0.2 ms)"]
    ViewLookup -- No --> RawKey["2. Build Raw Key<br/>(canonical artist + song + sequence + pass + duration bucket)"]
    RawKey --> RawLookup{"Raw Cache Hit<br/>with tier >= requested?"}
    RawLookup -- Yes --> Derive["Derive lower tier in memory (derive_view)"]
    Derive --> SaveView["Save View Cache + Return"]
    RawLookup -- No --> SF["3. Singleflight + Negative Cache"]
    SF --> Fetch["Fetch from Providers -> Verify Confidence"]
    Fetch --> SaveRaw["Save Raw Cache (richest tier)"]
    SaveRaw --> Derive
```

1. **Raw Key (`make_lyrics_cache_key`)**:
   - Keyed by **song identity only** (`normalize_identity(artist, song)` + `CACHE_VERSION`), keeping recording variants (`(Live)`, `(Acoustic)`) separate.
   - `sequence`, `pass`, and `duration` are evaluated as **read-time filters** rather than fragmenting the key (a duration mismatch writes only to a secondary `raw_dur` key).
   - Stores the **richest sync tier** ever fetched (`syllable > word > line > plain`), plus `tier_rank`, `source`, `confidence`, `duration_ms`, `fetched_at`, and `upgraded_from`.
   - **Atomic CAS & overwrite**: A richer result atomically replaces the poorer entry across L1, L2 Redis (`WATCH`/`MULTI`), and L3 disk, deleting any superseded lower-tier file. Lower tiers are derived on demand via `derive_view()` in `src/core/tiers.py`.
   - When `allow_lower=true` and a lower tier is cached, Lyrica serves the lower tier immediately and triggers a background singleflight upgrade.
2. **View Key (`make_view_cache_key`)**:
   - Includes only render-affecting flags (`tier`, `lite`, validated `fields`, `translate`, `romanize`, `language`) — `sequence` and `duration` are excluded.
   - `fields` is restricted to `VALID_LEAN_FIELDS` (`400 bad_fields` otherwise) so arbitrary query strings cannot fragment the cache.
   - Responses expose `ETag`, `X-Cache`, `X-Cache-Tier`, and `Cache-Control: public, max-age=3600`.

---

## 2. The 3 Storage Tiers

| Tier | Backend | Lookup Order | Purpose |
|---|---|:---:|---|
| **L1** | In-process bounded `OrderedDict` LRU (`_MemoryLRUCache`) | 1st | Microsecond hits for hot songs (`2000` items dev / `5000` prod) |
| **L3** | Local disk JSON files (`cache_data/`) | 2nd | Persistent local fallback; faster than a network hop to Redis |
| **L2** | Redis (`REDIS_URL` via `redis-py` + `hiredis`) | 3rd | Shared across multiple worker processes / containers |

> [!NOTE]
> When an entry is found in L3 Disk or L2 Redis, it is **promoted** into L1 Memory (upgrade-only, never downgrading a richer tier).

---

## 3. Bounded Disk Storage & Periodic Sweeps

Without eviction, unique `not_found` lookups or view variants would grow disk usage indefinitely. Lyrica enforces file-count and byte-size caps on all three disk directories via `maybe_sweep_disk_dir()` in `src/cache.py`:

| Directory | Env Var Caps (Defaults) |
|---|---|
| Main lyrics & view cache (`CACHE_DIR`) | `LYRICA_DISK_MAX_FILES=5000`, `LYRICA_DISK_MAX_BYTES=256 MiB` |
| Negative cache (`cache_data/negative_cache/`) | `LYRICA_NEGATIVE_DISK_MAX_FILES=2000`, `LYRICA_NEGATIVE_DISK_MAX_BYTES=16 MiB` |
| Translation cache (`cache_data/translations/`) | `LYRICA_TRANS_DISK_MAX_FILES=2000`, `LYRICA_TRANS_DISK_MAX_BYTES=64 MiB` |

Every 64 writes, `maybe_sweep_disk_dir` scans `.json` file stats in the directory and, if either cap is exceeded, evicts the oldest-modified files first.

---

## 4. Singleflight & Negative Caching

- **Singleflight (`src/core/singleflight.py`)**: If 100 concurrent requests miss the cache for the same `raw_key`, only **1 leader** calls upstream providers while the other **99 followers** wait on a `threading.Event` and then read the populated cache.
- **Negative Cache (`src/core/negative_cache.py`)**: Confirmed `not_found` responses are cached for `LYRICA_NEGATIVE_TTL` seconds (default `3600`s) across L1 memory, disk, and Redis. Transient provider errors or timeouts are **never** negative-cached so a temporary outage does not hide a song.
- **Translation Cache (`src/translation_cache.py`)**: Caches Groq translation/romanization outputs separately under `lyrica:trans:<hash>` keyed by `(artist, song, source, language, translate, romanize, has_timestamps)`.
