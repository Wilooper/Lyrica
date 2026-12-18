# Lyrica Documentation

**A high-performance, multi-provider lyrics aggregation API with word- and syllable-level sync, AI translation, metadata enrichment, and multi-tier caching.**

---

## Welcome to Lyrica

**Lyrica** is an open-source **Python / FastAPI** REST API that fetches, verifies, and normalizes song lyrics from multiple providers (including LRCLIB, Lrcmux, Genius, Better Lyrics, Unison, NetEase, Megalobiz, and token-gated Apple Music and Musixmatch).

Whether you are:
- **A beginner** building your first music player, karaoke app, or Discord bot, or
- **A student** studying real-world backend architecture (async I/O, multi-tier caching, request coalescing, circuit breakers, and rate limiting),

these docs will guide you from your very first API call to understanding every layer under the hood.

```mermaid
graph LR
    Client([Client App / Browser]) --> ASGI[FastAPI ASGI App]
    ASGI --> Guard[Rate Limiter & Security Headers]
    Guard --> ViewCache{L1 / L2 / L3 View Cache}
    ViewCache -- Hit --> Client
    ViewCache -- Miss --> Sem[Concurrency Semaphore]
    Sem --> SF[Singleflight + Negative Cache]
    SF --> Controller[Fetch Controller]
    Controller --> Providers[Lyrics Providers]
    Controller --> LLM[Groq LLM: Translate & Romanize]
    Controller --> Save[Save Raw & View Cache]
    Save --> Client
```

---

## Key Highlights

- **Beginner-Friendly & Interactive**: Built-in Swagger UI at `/docs` and ReDoc at `/redoc` let you test every endpoint directly in your browser.
- **Zero Required Setup**: Works out of the box with free, tokenless providers (LRCLIB, Lrcmux, Better Lyrics, Unison, and more).
- **4 Sync Tiers (`tier`)**:
  - `plain` — Clean plain-text lyrics
  - `line` — Line-by-line millisecond timestamps (standard LRC)
  - `word` — Per-word karaoke timing
  - `syllable` — Sub-word vocal syllable timing (when supported by the provider)
- **Smart Caching & Coalescing**: L1 in-memory LRU, optional L2 Redis, and bounded L3 disk JSON cache with singleflight stampede protection.
- **AI Translation & Romanization**: Real-time translation and script transliteration via Groq LLMs (`openai/gpt-oss-120b`) with a validated language allowlist.
- **Production Hardened**: Async health/readiness probes, concurrency semaphore (`503` backpressure), trusted-proxy rate limiting, admin brute-force lockout, and security headers.

---

## Documentation Map

| Section | Best For | Link |
|---|---|---|
| **Getting Started** | Beginners running Lyrica for the first time | [Quickstart Guide](getting-started/quickstart.md) |
| **API Reference** | Calling endpoints, auth, and error handling | [API Overview](api/overview.md) |
| **v2 Lean API** | Compact payloads, `tier`, `fields`, and `ETag` | [v2 API Guide](api/v2.md) |
| **System Architecture** | Students studying concurrency, caching & resilience | [Architecture Overview](architecture/overview.md) |
| **Caching Deep Dive** | Raw vs. View keys, promotion, sweeps, negative cache | [Multi-Tier Caching](architecture/caching.md) |
| **Fallback & Verification** | Sync degradation, confidence scoring, breakers | [Fallback Hierarchy](architecture/fallback.md) |
| **Providers** | Supported sources, sync tiers, and tokens | [Providers Matrix](providers/overview.md) |
| **Configuration** | Environment variables and `.lyrica.config` | [Environment Variables](configuration/environment.md) |
| **Deployment** | Docker, Compose with Redis, and cloud hosts | [Docker & Compose](deployment/docker.md) |
| **Troubleshooting** | Common errors, rate limits, and diagnostics | [FAQ & Diagnostics](troubleshooting/faq.md) |

---

## 30-Second Example

Start the server and fetch word-synced lyrics in one request:

```bash
curl -s "http://127.0.0.1:5002/v2/lyrics?artist=Coldplay&song=Yellow&tier=word"
```

Example lean v2 response:

```json
{
  "v": 2,
  "src": "lrcmux",
  "tier": "word",
  "artist": "Coldplay",
  "title": "Yellow",
  "lines": [
    [36189, "Look at the stars", [[36189, "Look"], [36520, "at"], [36800, "the"], [37050, "stars"]]]
  ]
}
```
