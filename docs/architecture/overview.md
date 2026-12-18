# Architecture Overview

This document is a system-design guide to how Lyrica works internally. If you are a student studying backend engineering, pay attention to **why** each layer exists: how an async web server coordinates blocking/threadpool work, prevents cache stampedes, isolates failing external APIs, and defends itself against slow or malicious inputs.

---

## 1. High-Level System Architecture

Lyrica is built on **FastAPI + Uvicorn (ASGI)** (`src/asgi.py`), organized into five distinct layers:

```mermaid
graph TD
    Client([HTTP Client / Browser])

    subgraph Edge["1. Edge & Middleware Layer (src/asgi.py, src/api/deps.py)"]
        ReqID["Request-ID + Security Headers"]
        Limiter["Sliding-Window Rate Limiter<br/>(Trusted-Proxy XFF + Bounded Buckets)"]
        AdminGuard["Admin Auth + Brute-Force Lockout"]
    end

    subgraph Routes["2. API Routers (src/api/*)"]
        LyricsRoute["/v2/lyrics, /lyrics"]
        MetaRoute["/health, /health/ready, /v2/capabilities, /v2/health"]
        CatalogRoute["/trending, /analytics/*, /suggestion, /api/jiosaavn/*"]
        AdminRoute["/cache/*, /v2/proxy/*, /config/*"]
    end

    subgraph Concurrency["3. Concurrency & Coalescing (src/api/lyrics.py, src/lyrics_core.py)"]
        Sem["Lookup Semaphore (503 fast-fail)"]
        SF["Singleflight (1 upstream fetch per song)"]
        NegCache["Negative Cache (avoid repeat misses)"]
    end

    subgraph Cache["4. Multi-Tier Cache (src/cache.py, src/core/tiers.py)"]
        L1["L1: In-Memory Bounded LRU"]
        L2["L2: Redis (optional, shared)"]
        L3["L3: Bounded Disk JSON (periodic sweep)"]
    end

    subgraph Engine["5. Fetch, Verify & Enrich"]
        Ctrl["Fetch Controller (src/fetch_controller.py)"]
        Breakers["Per-Provider Circuit Breakers & Quotas (src/core/providers.py)"]
        Pool["Per-Loop httpx.AsyncClient Pool (src/sources/base_fetcher.py)"]
        Verifier["Confidence Verifier (src/core/verifier.py)"]
        TTML["Linear TTML / LRC Parsers (src/core/ttml.py)"]
        Groq["Groq LLM Translator (src/groq_processor.py)"]
    end

    Client --> ReqID --> Limiter --> Routes
    LyricsRoute --> Cache
    Cache -- Hit --> Client
    Cache -- Miss --> Sem --> SF --> NegCache --> Ctrl
    Ctrl --> Breakers --> Pool --> Verifier --> TTML
    Ctrl --> Groq
    Ctrl --> Cache
```

---

## 2. Request Lifecycle (Step by Step)

When a client requests `GET /v2/lyrics?artist=Coldplay&song=Yellow&tier=word&translate=true&lang=es`:

```mermaid
sequenceDiagram
    autonumber
    actor Client
    participant ASGI as FastAPI + Middleware
    participant Cache as View & Raw Cache
    participant Sem as Lookup Semaphore
    participant SF as Singleflight
    participant Ctrl as Fetch Controller
    participant LLM as Groq LLM

    Client->>ASGI: GET /v2/lyrics?...
    ASGI->>ASGI: Rate limit + validate artist, song, tier, fields, lang
    ASGI->>Cache: Lookup view_key (L1 -> L3 Disk -> L2 Redis)
    alt View Cache Hit
        Cache-->>ASGI: Pre-serialized JSON bytes
        ASGI-->>Client: 200 OK (or 304 Not Modified via ETag)
    else View Cache Miss
        ASGI->>Sem: Try acquire slot (non-blocking)
        alt Server Saturated
            Sem-->>Client: 503 busy (Retry-After: 5)
        else Slot Acquired
            ASGI->>SF: Join or lead singleflight(raw_key)
            SF->>Ctrl: Query providers (with circuit breakers)
            Ctrl-->>SF: Verified raw lyrics (cached at richest tier)
            opt translate=true or romanize=true
                ASGI->>LLM: Translate/romanize lines (cached in translation_cache)
                LLM-->>ASGI: Aligned lines
            end
            ASGI->>Cache: Save rendered view_key
            ASGI-->>Client: 200 OK + ETag + X-Cache: MISS
        end
    end
```

---

## 3. Key Architectural Patterns (Study Notes)

### A. Keeping Health Probes Non-Blocking (`async` vs. Threadpool)
- FastAPI runs `async def` routes directly on the **event loop**, while sync `def` routes and `run_in_threadpool(...)` calls run on AnyIO's **worker threadpool** (default 40 threads).
- If 40+ slow upstream lookups or 120-second LLM translations fill the threadpool, any synchronous `/health` handler would queue behind them and cause container orchestrators (Docker/Kubernetes) to restart a healthy process.
- **Solution**: Both `/health` and `/health/ready` in `src/api/meta.py` are `async def` (with `/health` performing zero I/O), and cache-miss lyric lookups in `src/api/lyrics.py` are bounded by a `threading.Semaphore` (`_MAX_CONCURRENT_LOOKUPS = 30`) that immediately returns `503` when full, leaving threadpool headroom for other routes.

### B. Protecting the Event Loop & Threads from Poisoned Inputs (ReDoS)
- Python's `re` engine executes on the CPU while holding the **GIL** (Global Interpreter Lock). A backtracking regex (such as `<p\b([^>]*)>(.*?)</p>` on 300 KB of unterminated `<p ` tags) has $O(n^2)$ worst-case complexity and can freeze all Python threads for tens of seconds.
- **Solution**:
  1. `src/core/ttml.py` uses `html.parser.HTMLParser` (a single-pass $O(n)$ state machine) plus a 512 KiB size cap.
  2. `src/sources/base_fetcher.py` caps `parse_lrc` at 512 KiB.
  3. `src/core/normalizer.py` and `src/validator.py` cap string normalization inputs at 512 characters.
  4. `src/sources/genius_fetcher.py` uses non-backtracking character classes (`[^<>]*`) and bounds tail regexes.

### C. Connection Pooling & Resource Cleanup
- `src/sources/base_fetcher.py` maintains one `httpx.AsyncClient` per event loop (`WeakKeyDictionary[AbstractEventLoop, AsyncClient]`, up to `max_connections=200`).
- When a temporary worker loop finishes in `src/lyrics_core.py` (`_run_coro_in_new_thread`), `close_loop_http_client(loop)` closes its `AsyncClient` via `aclose()` **before** `loop.close()` so sockets never leak.
- Similarly, `src/groq_processor.py` uses `async with AsyncGroq(...) as client:` so each Groq SDK HTTP pool is closed cleanly after use.

### D. Security Boundaries
- **Trusted-Proxy Rate Limiting** (`src/api/deps.py`): `X-Forwarded-For` is only read when the TCP peer is inside `TRUSTED_PROXIES`. Keys are validated as IP addresses and capped at 64 characters, and stale buckets are periodically evicted.
- **Admin Auth Hardening** (`src/api/admin.py`): `?key=` URL query authentication is disabled (preventing secret leakage in Uvicorn access logs); only `Authorization: Bearer` or `X-ADMIN-KEY` headers are accepted, protected by a per-client `429` brute-force lockout.
- **LLM Cost Control** (`src/groq_processor.py`): `lang` is validated against `SUPPORTED_LANGUAGES` so arbitrary prompt-like strings cannot bypass the translation cache and burn Groq tokens.
