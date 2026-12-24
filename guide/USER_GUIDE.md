# Lyrica User Guide — A Chapter-Wise Architecture & Learning Book (`2.0.0b1`)

Welcome! This guide is written as a **hands-on book** for students, beginners, and self-hosters who want to understand *not just how to run Lyrica*, but **why** it is built the way it is.

Every chapter covers:
1. **What** the concept is (in plain English)
2. **Why** Lyrica uses it / **what problem it solves**
3. **A diagram** showing how it works in `2.0.0b1`
4. **A hands-on exercise** using `curl` or Python

---

## Table of Contents

- [Chapter 0 — What Lyrica Is & First Setup](#chapter-0--what-lyrica-is--first-setup)
- [Chapter 1 — Life of a Request (FastAPI, Middleware & Validation)](#chapter-1--life-of-a-request-fastapi-middleware--validation)
- [Chapter 2 — Caching Deep Dive (L1/L2/L3, LRU, Singleflight & SWR)](#chapter-2--caching-deep-dive-l1l2l3-lru-singleflight--swr)
- [Chapter 3 — Async Python & the Event Loop](#chapter-3--async-python--the-event-loop)
- [Chapter 4 — Sync Tiers (`P`/`L`/`W`/`S`), Parsing & `derive_view()`](#chapter-4--sync-tiers-plws-parsing--derive_view)
- [Chapter 5 — Providers, SWRR Load Balancing & Health State Machine](#chapter-5--providers-swrr-load-balancing--health-state-machine)
- [Chapter 6 — Confidence Verification & Wrong-Song Rejection](#chapter-6--confidence-verification--wrong-song-rejection)
- [Chapter 7 — Security (Auth, Rate Limiting, CSP & Redaction)](#chapter-7--security-auth-rate-limiting-csp--redaction)
- [Chapter 8 — Quality Gates, Testing & Production Observability](#chapter-8--quality-gates-testing--production-observability)

Companion hands-on guides:
- [Setup Guide](SETUP_GUIDE.md) — zero-config to first API call with `src.cli`
- [Word Sync Guide](WORD_SYNC_GUIDE.md) — plain, line, word & syllable timestamps + karaoke highlighter
- [Translation Guide](TRANSLATION_GUIDE.md) — Groq LLM translation/romanization
- [Deployment Guide](DEPLOYMENT_GUIDE.md) — self-hosting in 512 MB RAM

---

## Chapter 0 — What Lyrica Is & First Setup

### What is Lyrica?
**Lyrica** (`2.0.0b1`) is an open-source **Python / FastAPI REST API** that fetches song lyrics from **19 registered providers** (LRCLIB, Unison, Lrcmux, Lrc.red, Genius, YouTube Music, NetEase, Megalobiz, Kugou, Melon, Better Lyrics, QQ Music, Kuwo, PetitLyrics, VIBE, Genie, lyrics.ovh, plus token-gated Musixmatch and Apple Music), verifies that the returned song actually matches what you asked for, caches it across multiple tiers, and optionally translates or romanizes it using Groq LLMs.

### Why does Lyrica exist?
No single lyrics website has every song, in every language, with word-level timestamps. Calling third-party APIs directly from a mobile or web app leads to:
- **Slow responses** (waiting on flaky upstream sites)
- **Rate limits and IP bans**
- **Wrong songs** (live covers, remixes, or unrelated tracks)
- **Huge, inconsistent JSON formats**

Lyrica sits in the middle as a fast, resilient aggregator that returns a **single compact JSON schema** (`/v2/lyrics`).

### Hands-on: Start Lyrica locally
```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python run.py
```
Now verify it is alive:
```bash
curl -s http://localhost:7860/health | python -m json.tool
curl -s http://localhost:7860/v2/capabilities | python -m json.tool
```
You should see `status: "healthy"` and `version: "2.0.0b1"`. See the [Setup Guide](SETUP_GUIDE.md) for the full `cli init` and `cli doctor` walkthrough.

---

## Chapter 1 — Life of a Request (FastAPI, Middleware & Validation)

### What happens when you call `GET /v2/lyrics`?
Before a single lyrics provider is contacted, your HTTP request passes through a pipeline of FastAPI middleware, dependency guards, and parameter validators.

```mermaid
flowchart LR
    C["Client HTTP GET"] --> M1["Request ID & Security Headers"]
    M1 --> RL["rate_limit() dependency"]
    RL --> V["Validate & sanitize params"]
    V --> VK["make_view_cache_key()"]
    VK -->|HIT / STALE| E["ETag / 304 Response"]
    VK -->|MISS| S["lookup_sem (profile bound)"]
    S --> RC["Raw Cache + Negative Cache + Singleflight"]
    RC --> FC["fetch_lyrics_controller()"]
    FC --> VR["verify_result()"]
    VR --> DV["derive_view() + to_lean()"]
    DV --> E
```

### Why validate and sanitize early?
1. **Prevent abuse & crashes**: `artist` and `song` are stripped of control characters and capped at `MAX_TEXT_LENGTH` (default `200`, `src/lyrics_core.py:39`).
2. **Keep cache keys clean**: `_clean_sequence()` drops junk or duplicate provider names (`src/api/lyrics.py:105-121`) so `sequence=bad1` and `sequence=bad2` cannot fragment the cache.
3. **Fail fast with clear HTTP codes**:
   - `400` — missing/oversized artist or song, bad `tier`, bad `fields`, bad `lang`, bad `duration`
   - `404` — `not_found`, `no_match`, or `tier_unavailable` (when `allow_lower=false`)
   - `429` — rate limit exceeded
   - `503` — server `busy` (lookup semaphore full), `ai_unavailable`, or `upstream_unavailable`
   - `504` — upstream or AI timeout

### Key files
- `src/asgi.py` — `create_app()`, middleware (`X-Request-ID`, security headers, optional CORS), lifespan startup warm-up and shutdown.
- `src/api/lyrics.py` — `GET /v2/lyrics` (and hidden aliases `/lyrics`, `/lyrics/`).
- `src/core/normalizer.py` — `normalize_identity()`, `parse_duration_ms()`.

### Hands-on: Watch validation and headers in action
```bash
# Bad tier -> 400
curl -i "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow&tier=invalid"

# Bad duration -> 400
curl -i "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow&duration=abc"

# Inspect X-Request-ID, X-RateLimit-*, X-Cache, X-Cache-Tier, and ETag
curl -i "http://localhost:7860/v2/lyrics?artist=The%20Beatles&song=Imagine"
```

---

## Chapter 2 — Caching Deep Dive (L1/L2/L3, LRU, Singleflight & SWR)

### What is caching?
Caching stores the result of expensive work (calling external lyrics websites) so future requests for the same song finish in **~1–3 milliseconds** instead of **1–5 seconds**.

### Why does Lyrica have *three* cache tiers?
Different storage layers trade **speed** for **persistence** and **sharing across workers**:

| Tier | Where it lives | Typical latency | Survives restart? | Shared across workers? |
|------|----------------|-----------------|-------------------|------------------------|
| **L1** | In-process RAM (`_MemoryLRUCache`, byte-bounded LRU) | ~1 ms | No | No |
| **L2** | Optional Redis (`lyrica:lyrics:*`, async client + CAS) | ~2–5 ms | Yes (if persisted) | Yes |
| **L3** | Disk JSON (`$LYRICA_DATA_DIR/cache_data/`, atomic writes) | ~3 ms | Yes (on persistent volume) | Same host |

*(Note: L1 is checked first, then L3 disk, then L2 Redis in `_load_record_async()` — `src/cache.py:605-645` — so a local disk hit avoids a network hop to Redis.)*

### Byte-bounded LRU (not just entry count!)
A plain dictionary of "1,000 songs" could use 2 MB of plain text or 150 MB of syllable-level JSON. Lyrica's `_MemoryLRUCache` (`src/cache.py:131-232`) tracks **exact byte size** and evicts the **Least Recently Used** entry when `_total_bytes > _max_bytes` (default from `resolve_profile().l1_max_mb`: `32 MB` on `low`, `96 MB` on `balanced`, `256 MB` on `high`).

### `CACHE_VERSION = "v8"` & Identity-Only Raw Keys
Every cache key includes `CACHE_VERSION` (`"v8"`, `src/cache.py:16`) so bumping the format automatically invalidates old entries without crashing on schema mismatches.

Lyrica splits caching into **two kinds of keys**:
1. **Raw key** (`make_lyrics_cache_key`, `src/cache.py:335-357`): keyed only by `normalize_identity(artist, song)` + `CACHE_VERSION`. One fetched song serves `plain`, `line`, `word`, and `syllable` clients!
2. **View key** (`make_view_cache_key`, `src/cache.py:375-414`): keyed by identity + render-affecting options (`tier`, `lite`, `fields`, `translate`, `romanize`, `language`).

Variant tags like `(Live)`, `(Acoustic)`, `(Remix)`, or `(Instrumental)` are **kept apart** (`src/core/normalizer.py:101-125`), while edition noise like `(Remastered)` or `(Official Video)` merges to the same canonical key!

### Singleflight (Stampede Protection)
**Problem**: Suppose 200 users ask for a brand-new hit song at the exact same second. Without protection, all 200 requests miss the cache and hammer the upstream providers simultaneously (**thundering herd / cache stampede**).

**Solution**: `singleflight.run_async(key)` (`src/core/singleflight.py:54-96`). The **first** request becomes the *leader* and fetches from providers; the other 199 *followers* wait on a shared `asyncio.Future` (or `threading.Event` across loops) and read the cached result once the leader finishes.

### Negative Cache
**Problem**: If a song does not exist on any provider, repeat requests would waste quota re-checking all 19 providers every time.

**Solution**: `negative_cache` (`src/core/negative_cache.py`) remembers confirmed misses for `LYRICA_NEGATIVE_TTL` (default `3600s` = 1 hour). Crucially, **errors, timeouts, and rate-limits are NEVER negative-cached** (`_miss_is_definitive()`, `src/lyrics_core.py:192-198`) so a temporary outage never hides a real song.

### Stale-While-Revalidate (SWR)
Every cached entry has two expirations:
- **`soft_expiry`** (fresh TTL, e.g. `CACHE_TTL`)
- **`hard_expiry`** (`soft_expiry + LYRICA_CACHE_GRACE_TTL`, default 7 days)

Between `soft_expiry` and `hard_expiry`, Lyrica returns the cached response **immediately** with header `X-Cache: STALE` and refreshes it in the background (`src/api/lyrics.py:339-388`). Users never wait for a slow refresh!

### Hands-on: Test caching & `304 Not Modified`
```bash
# 1. First request (MISS)
curl -i -s "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow" | grep -iE "HTTP/|X-Cache|ETag"

# 2. Second request (HIT)
curl -i -s "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow" | grep -iE "HTTP/|X-Cache|ETag"

# 3. Conditional request with ETag -> 304 Not Modified (0-byte body!)
ETAG=$(curl -sI "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow" | grep -i "^etag:" | awk '{print $2}' | tr -d '\r')
curl -i -s -H "If-None-Match: $ETAG" "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow" | head -n 10

# 4. Inspect cache stats
curl -s http://localhost:7860/cache/stats | python -m json.tool
```

---

## Chapter 3 — Async Python & the Event Loop

### What is the event loop?
In FastAPI + Uvicorn, a single Python worker handles **hundreds of concurrent requests** on one **event loop**. Think of it like a chef cooking multiple dishes: while one dish is simmering in the oven (waiting on a network response with `await`), the chef chops vegetables for another order instead of standing still.

### Why synchronous I/O freezes servers
If an `async def` route calls a blocking function (like `requests.get()`, `time.sleep()`, or a slow `sqlite3` query), **the entire event loop stops**. Even fast requests like `GET /health` or L1 cache hits hang until the blocking call finishes.

```text
Blocking (BAD):  [Req A waits 2s for HTTP...] [Req B waits 2s] [Health waits 2s]
Async    (GOOD): [Req A awaits HTTP] -> [Req B L1 HIT 1ms] -> [Health 0.1ms] -> [Req A finishes]
```

### How Lyrica stays non-blocking
1. **Pooled async HTTP client**: `httpx.AsyncClient` via `BaseFetcher.http_get` / `http_post` (`src/sources/base_fetcher.py`). Never `requests` in `src/`.
2. **Thread offloading for sync I/O**: disk cache reads (`asyncio.to_thread(_read_disk_record_status, ...)`), negative cache checks, and `provider_index.get_priors()` (`asyncio.to_thread(idx.get_priors)`, `src/fetch_controller.py:648`).
3. **Async liveness probe**: `GET /health` is `async def` with zero I/O (`src/api/meta.py:89-99`) so even threadpool saturation cannot stall container health checks.

### Hands-on: Observe concurrency
Run `Test/benchmark_p0_mock.py` (uses a 30 ms mock upstream locally — never hits live sites):
```bash
python Test/benchmark_p0_mock.py
```
Notice how L1 throughput stays high under 50 and 200 concurrent requests while RSS stays low!

---

## Chapter 4 — Sync Tiers (`P`/`L`/`W`/`S`), Parsing & `derive_view()`

### The 4 Sync Tiers
Lyrica organizes lyrics by timing precision:

| Code | Tier | Rank | Meaning |
|------|------|------|---------|
| `P` | `plain` | 0 | Text only, no timestamps |
| `L` | `line` | 1 | One start timestamp per line (default) |
| `W` | `word` | 2 | Start timestamp for every word (karaoke) |
| `S` | `syllable` | 3 | Start timestamp for every syllable inside each word |

### Parsing formats in Lyrica
- **LRC** (`[00:12.34]Hello`): standard line-synced format used by LRCLIB, NetEase, Kuwo, QQ Music, etc.
- **TTML** (`<p begin="0:33.642"><span begin="0:33.642">Look</span></p>`): XML format parsed by a **linear `O(n)` `HTMLParser`** (`src/core/ttml.py`, capped at `512 KiB` to prevent CPU/memory DoS) used by Unison and Better Lyrics.
- **KRC**: Kugou's compressed word-synced format.
- **Apple Music TTML**: parsed with hardened `lxml.etree.XMLParser` (`resolve_entities=False`, `no_network=True`, `huge_tree=False`).

### `derive_view()` — Never invent higher tiers, always downgrade safely
If Lyrica fetches and caches a **word**-synced song, a client asking for `tier=plain` or `tier=line` gets an instant downgraded view via `derive_view()` (`src/core/tiers.py:114-156`) **without mutating the cached raw record** and **without calling any provider again**.

If a client asks for `tier=word` and only `line` is available:
- With `allow_lower=true` (default): returns `200` with `tier: "line"` and schedules a background upgrade attempt.
- With `allow_lower=false`: returns `404 {"err": "tier_unavailable", "tier": "line"}`.

### Hands-on: Compare `plain`, `line`, `word`, and `lite`
```bash
curl -s "http://localhost:7860/v2/lyrics?artist=The%20Beatles&song=Imagine&tier=plain" | python -m json.tool
curl -s "http://localhost:7860/v2/lyrics?artist=The%20Beatles&song=Imagine&tier=line&lite=true" | python -m json.tool
curl -s "http://localhost:7860/v2/lyrics?artist=The%20Beatles&song=Imagine&tier=line&fields=lines,src" | python -m json.tool
```
Want to build a real karaoke word highlighter? Jump to the [Word Sync Guide](WORD_SYNC_GUIDE.md)!

---

## Chapter 5 — Providers, SWRR Load Balancing & Health State Machine

### Typed `ProviderError` Contract
Every fetcher in `src/sources/` follows one strict rule:
- Return `None` **only** for a clean "song not found".
- Raise a `ProviderError` subclass for failures (`ProviderTimeout`, `ProviderConnectError`, `ProviderHTTPError`, `ProviderRateLimited`, `ProviderAuthError`, `ProviderBadResponse`).

Why? So the controller can tell the difference between *"this song doesn't exist"* (safe to negative-cache) and *"the provider is down or rate-limiting us"* (trip the circuit breaker, try the next provider, never negative-cache).

### Smooth Weighted Round-Robin (SWRR)
`providers.rank()` (`src/core/providers.py:678-773`) scores every eligible provider using:

```text
weight = base_weight
       × routing_index_prior   (0.5–1.5 from historical hit rate & latency)
       × script_multiplier     (1.5× match / 0.5× mismatch for Hangul/Kana/Han/etc.)
       × health_factor         ((1 - fail_rate)^2)
       × headroom_factor       (token bucket remaining quota)
       × latency_factor        (peer median p50 / own p50)
       × slow_start_factor     (gentle ramp-up after recovery)
```

Instead of sending all traffic to #1 until it melts down, SWRR spreads load smoothly across healthy providers (backed by an atomic Redis Lua script when Redis is enabled, with a local fallback).

### Health State Machine & Canary Probes
Every provider moves through a 6-state machine (`src/core/providers.py`):

```mermaid
stateDiagram-v2
    [*] --> healthy
    healthy --> degraded: error in window
    degraded --> healthy: window clean
    degraded --> suspect: window full of errors
    suspect --> healthy: canary probe OK
    suspect --> held: all canary probes fail
    held --> probing: hold_until expired
    probing --> healthy: canary probe OK
    probing --> held: probe fail (strikes < max)
    probing --> disabled: strikes >= max_strikes
    disabled --> healthy: admin release/enable
```

### SQLite WAL Routing Index
`src/core/provider_index.py` stores **only lightweight routing pointers** (never lyrics!) in `$LYRICA_DATA_DIR/provider_index.sqlite`: which providers had a song, their `best_tier`, `provider_track_id` (for fast `fetch_by_id`), average latency, and hit rate.

### Hands-on: Inspect live provider health
```bash
curl -s http://localhost:7860/v2/health | python -m json.tool
```
Or via the CLI:
```bash
python -m src.cli doctor
```

---

## Chapter 6 — Confidence Verification & Wrong-Song Rejection

### What problem does verification solve?
Search APIs sometimes return *the wrong song* — a karaoke cover, a different artist with the same title, or even an HTML error page with HTTP `200 OK`.

### How `verify_result()` scores every response
`src/core/verifier.py:166-264` computes a weighted `0.0–1.0` confidence score:

| Signal | Weight | What it checks |
|--------|--------|----------------|
| Title match | `0.35` | Fuzzy similarity + extension suffix check (`feat.`, `remix`, etc.) |
| Artist match | `0.25` | `split_artists()` with word boundaries + collab handling |
| Duration match | `0.20` | Compared against caller's `duration` (`±10s` tolerance) |
| Content sanity | `0.10` | Non-empty, `< 1 MB`, not HTML error page, not boilerplate |
| LRC sanity | `0.10` | Numeric finite timestamps, monotonic order, within track length |

- **`>= 0.85`**: Accepted
- **`0.60–0.85`**: Accepted, logged as suspicious
- **`< 0.60`**: Rejected (returns `404 no_match` if no other provider succeeds)

For **timed** lyrics, if the caller supplies `duration` and the recording's length differs by more than `10,000 ms`, the result is **rejected outright** because wrong-length timestamps will drift completely out of sync.

### Hands-on: Verify duration filtering
```bash
# Supply expected track length in seconds (Imagines ~183s)
curl -s "http://localhost:7860/v2/lyrics?artist=The%20Beatles&song=Imagine&duration=183" | python -m json.tool
```

---

## Chapter 7 — Security (Auth, Rate Limiting, CSP & Redaction)

Lyrica is designed to be safe when exposed to the public internet:

1. **Admin Auth (`ADMIN_KEY`)**: accepted via `Authorization: Bearer <key>` or `X-ADMIN-KEY` (never `?key=` in URLs). Compared with `hmac.compare_digest` (constant-time, prevents timing attacks) and protected by per-IP brute-force lockout (`5` failures in `300s` → `300s` lockout, `src/api/admin.py:29-92`).
2. **Sliding-Window Rate Limiting** (`src/api/deps.py`): bounds requests per client IP per window (default `15` req / `60s`), normalizes **IPv6 addresses to `/64`** (so attackers cannot bypass limits by rotating interface IDs), and reads the **rightmost untrusted hop** of `X-Forwarded-For` only when the connecting peer is in `TRUSTED_PROXIES`.
3. **Security Headers & CSP** (`src/asgi.py:162-202`): sets `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, and a strict Content Security Policy (relaxed only on `/admin/status` for its inline dashboard).
4. **Secret Redaction** (`src/core/providers.py:73-78`): masks `Bearer ...`, `token=...`, `api_key=...`, and URL userinfo (`https://`, `socks5h://`, `rediss://`) before logging or returning errors.
5. **Prompt Injection Defense** (`src/groq_processor.py`): lyric lines sent to Groq are wrapped in `<lyrics>...</lyrics>` delimiters with a system instruction treating them strictly as untrusted literal data.
6. **Public Error Hygiene**: `GET /cache/stats` and `GET /v2/health` redact filesystem paths and raw Redis error strings.

### Hands-on: Test admin auth
```bash
# Unauthenticated -> 403
curl -i -s -X POST http://localhost:7860/cache/clear | head -n 5

# Authenticated (replace with your ADMIN_KEY from .env)
curl -s -H "Authorization: Bearer $ADMIN_KEY" http://localhost:7860/admin/providers | python -m json.tool
```

---

## Chapter 8 — Quality Gates, Testing & Production Observability

### The Quality Gate (`scripts/quality.py`)
Run the repo's unified checks anytime:
```bash
python scripts/quality.py
```
It orchestrates:
- `pytest Test/` (unit & integration suite)
- `scripts/verify_docs.py` (validates markdown links, images, and code fences)
- `scripts/check_dead_code.py` (Vulture dead-code check)
- `scripts/dump_openapi.py` check (keeps `openapi.json` in sync)

### Observability Endpoints
- `GET /health` — fast async liveness probe (zero I/O)
- `GET /health/ready` — readiness probe (reports Redis status, never fails on it)
- `GET /v2/health` — provider breakers, quotas, singleflight, negative cache, and L1/L2/L3 stats
- `GET /admin/status` — built-in web dashboard (prompts for `ADMIN_KEY` via `sessionStorage`)
- `GET /metrics` — Prometheus metrics (opt-in via `LYRICA_METRICS=true`, admin-gated unless `LYRICA_METRICS_PUBLIC=true`)

### Hands-on: Run the test suite & docs check
```bash
python -m pytest Test/ -q
python scripts/verify_docs.py
```

---

Next steps:
- [Setup Guide](SETUP_GUIDE.md) — configure `.env` and `.lyrica.config`
- [Word Sync Guide](WORD_SYNC_GUIDE.md) — build a karaoke UI
- [Translation Guide](TRANSLATION_GUIDE.md) — enable Groq AI translation & romanization
- [Deployment Guide](DEPLOYMENT_GUIDE.md) — deploy cleanly in 512 MB RAM
