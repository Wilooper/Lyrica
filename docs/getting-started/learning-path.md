# Lyrica Learning Path (Beginner → Student → Advanced → Pro)

Whether you are running your very first API server or operating Lyrica in production across multiple nodes, follow the track that matches your experience level.

---

## Level 1 — Beginner (Never Used a Lyrics API Before)

**Goal:** Start Lyrica on your computer and get lyrics for a song in under 5 minutes.

### What Is Lyrica?

Lyrica is a local or self-hosted **REST API** that finds song lyrics for you from many music sources (like LRCLIB, Better Lyrics, Unison, YouTube Music, and more). You send it a song name and artist, and it sends back clean **JSON** text with the lyrics.

### Step 1: Start the Server

Open a terminal inside the project folder and run:

```bash
python -m uvicorn src.asgi:app --host 127.0.0.1 --port 7860 --no-proxy-headers
```

You should see:

```text
Uvicorn running on http://127.0.0.1:7860 (Press CTRL+C to quit)
```

### Step 2: Check That It Works

Open this address in your web browser:

- **Health check:** `http://127.0.0.1:7860/health`
- **Interactive playground (Swagger UI):** `http://127.0.0.1:7860/docs`

### Step 3: Get Your First Lyrics

Open this in your browser or terminal:

```bash
curl "http://127.0.0.1:7860/lyrics?artist=Coldplay&song=Yellow"
```

You get back structured JSON:

```json
{
  "v": 2,
  "src": "better_lyrics",
  "tier": "line",
  "artist": "Coldplay",
  "title": "Yellow",
  "lines": [
    [33642, "Look at the stars"],
    [36381, "Look how they shine for you"]
  ]
}
```

- `33642` is the timestamp in **milliseconds** (`33.642` seconds into the song).
- `src` tells you which provider supplied the lyrics.
- `tier` tells you how detailed the timing is (`line` = one timestamp per line).

**You're done with Level 1!** Continue to [Quickstart](quickstart.md) if you want more copy-paste examples.

---

## Level 2 — Student (Building Apps & Projects)

**Goal:** Use Lyrica cleanly inside a Python, JavaScript, or mobile project and understand tiers, caching, and error handling.

### 1. Understand the Four Sync Tiers

| Tier | What You Get | Best For |
|------|--------------|----------|
| `plain` | Full text string (`text`) with no timestamps | Reading lyrics, search, simple displays |
| `line` *(default)* | `[time_ms, text]` per line | Classic synced lyrics scrolling |
| `word` | Line + word timestamps `[start_ms, word, []]` | Karaoke highlight word-by-word |
| `syllable` | Line + word + syllable timestamps | Apple Music–style smooth karaoke glow |

```bash
# Request plain text only
curl "http://127.0.0.1:7860/lyrics?artist=Coldplay&song=Yellow&tier=plain"

# Request syllable sync — fail with 404 if only line/word exists
curl "http://127.0.0.1:7860/lyrics?artist=Travis+Scott&song=SICKO+MODE&tier=syllable&allow_lower=false"
```

### 2. Call Lyrica from Python (`httpx`)

```python
import httpx

resp = httpx.get(
    "http://127.0.0.1:7860/lyrics",
    params={"artist": "Radiohead", "song": "Creep", "tier": "line"},
    timeout=30.0,
)
if resp.status_code == 200:
    data = resp.json()
    for ms, text in data["lines"][:5]:
        print(f"[{ms/1000:6.2f}s] {text}")
else:
    print("Error:", resp.status_code, resp.json())
```

### 3. Call Lyrica from JavaScript (`fetch`)

```javascript
const url = new URL("http://127.0.0.1:7860/lyrics");
url.searchParams.set("artist", "Radiohead");
url.searchParams.set("song", "Creep");
url.searchParams.set("lite", "true"); // smaller payload

const res = await fetch(url);
const data = await res.json();
console.log(data.tier, data.lines.slice(0, 3));
```

### 4. Save Bandwidth with `lite`, `fields`, and `ETag`

- **`lite=true`**: Drops `src`, `artist`, `title`, and `dur`.
- **`fields=lines,title`**: Returns only the listed fields (`v` and `tier` are always included).
- **`If-None-Match: "<etag>"`**: Re-use the `ETag` response header so unchanged lyrics return **`304 Not Modified`** with zero body bytes.

### 5. Know the Common Status Codes

| Status | Meaning | Example |
|--------|---------|---------|
| `200` | Success | Lyrics found (check `X-Cache: HIT` vs `MISS`) |
| `304` | Not Modified | Your `If-None-Match` ETag is still fresh |
| `400` | Bad Request | `missing_artist_or_song`, `bad_tier`, `bad_fields`, `bad_duration`, `bad_sequence`, `invalid_input` |
| `403` | Forbidden | Missing or wrong `Authorization: Bearer <ADMIN_KEY>` on admin routes |
| `404` | Not Found | `not_found`, `no_match`, or `tier_unavailable` (when `allow_lower=false`) |
| `429` | Rate Limited | Slow down — wait for the `Retry-After` header seconds |
| `503` | Unavailable | `ai_unavailable`, `provider_disabled`, or `upstream_unavailable` |

### 6. Set Project Defaults with `.lyrica.config`

Instead of passing the same query parameters on every call, create a `.lyrica.config` file in the project root (loaded automatically on startup):

```ini
[general]
config_version = 2

[lyrics]
default_tier = word
allow_lower_tier = true
include_metadata = false
```

Then pass `?config=true`:

```bash
curl "http://127.0.0.1:7860/lyrics?artist=Arctic+Monkeys&song=Do+I+Wanna+Know%3F&config=true"
```

Explicit query params always override `.lyrica.config`. See [User Config](../configuration/user-config.md).

---

## Level 3 — Advanced Developer (Integrations, AI & Distributed Cache)

**Goal:** Control provider routing, verify track durations, add Upstash Redis L2 caching, and enable Groq LLM translation/romanization.

### 1. Control Providers with `sequence` and `pass=true`

- **Preference order (with fallback):**
  ```bash
  curl "http://127.0.0.1:7860/lyrics?artist=Coldplay&song=Yellow&sequence=lrclib,lrcmux"
  ```
- **Strict pin (no fallback):**
  ```bash
  curl "http://127.0.0.1:7860/lyrics?artist=Coldplay&song=Yellow&sequence=better_lyrics&pass=true"
  ```
  - If every token in `sequence` is unknown → **`400 {"err": "bad_sequence"}`**.
  - If every matched provider is disabled → **`503 {"err": "provider_disabled"}`**.

### 2. Avoid Wrong Versions with `duration`

Pass the expected track length in seconds (values `<= 10000` are seconds; values `> 10000` are milliseconds):

```bash
curl "http://127.0.0.1:7860/lyrics?artist=Coldplay&song=Yellow&duration=267"
```

### 3. Faster Cold Fetches with Hedged Mode (`fast=true`)

`fast=true` queries multiple healthy providers in parallel and returns the first valid match (higher upstream quota cost, lower cold latency).

### 4. Distributed L2 Caching with Redis / Upstash

Install the `redis` package and set `REDIS_URL` in `.env`:

```bash
pip install redis
```

```env
REDIS_URL=rediss://default:<PASSWORD>@<HOST>.upstash.io:6379
```

> **Important (Upstash & TLS):** Always use **`rediss://`** (double `s`) for TLS-only Redis servers like Upstash. Plain `redis://` connections are immediately closed by the server.

What Lyrica stores in Redis:
- `lyrica:lyrics:*` — Cached raw and rendered lyrics (24h default TTL). **Only these** are counted by public `GET /cache`.
- `lyrica:neg:*` — Confirmed `not_found` negative cache entries.
- `lyrica:prov:*` & `lyrica:lb:*` — Provider health state, sliding windows, rate limits, and SWRR load-balancer state.

### 5. AI Translation & Romanization (Groq)

Set one or more comma-separated Groq API keys in `.env`:

```env
GROQ_API_KEY=gsk_key1,gsk_key2
GROQ_MODEL=openai/gpt-oss-120b
```

```bash
curl "http://127.0.0.1:7860/lyrics?artist=YOASOBI&song=Idol&translate=true&romanize=true&lang=en"
```

Without a key configured, these requests return `503 {"err": "ai_unavailable"}`.

### 6. Syllable-Level TTML Sync (`better_lyrics` & `unison`)

Both `better_lyrics` and `unison` declare `SWLP` (`syllable`, `word`, `line`, `plain`) and parse TTML `<span>` timing groups including background vocals (`ttm:role="x-bg"`) while skipping `x-translation` / `x-roman` spans.

---

## Level 4 — Pro / SRE Operator (Production Hardening & Operations)

**Goal:** Run Lyrica reliably at scale with locked-down docs, single-method admin auth, monitoring, proxy pools, and incident controls.

### 1. Production Security Checklist

Set these in your production environment:

```env
LYRICA_ENV=production
ADMIN_KEY=<long-random-secret>
REDIS_URL=rediss://...
TRUSTED_PROXIES=10.0.0.0/8,172.16.0.0/12
```

What `LYRICA_ENV=production` enables:
- **`/docs`, `/redoc`, and `/openapi.json` require `Authorization: Bearer <ADMIN_KEY>`** (`403` otherwise).
- Default public rate limit rises from `15` to `60 req/min` (admin routes `/admin`, `/reload`, `/proxy/` allow `max(limit, 120)`).
- Raw exception details are suppressed from HTTP responses.
- L1 cache TTL is capped cleanly.

### 2. Single Admin Auth Method + Brute-Force Protection

- **Only** `Authorization: Bearer <ADMIN_KEY>` is accepted (`X-ADMIN-KEY` and `?key=` are rejected with `403`).
- Missing `Authorization` headers return `403` **without** incrementing the lockout counter (so an accidental unauthenticated hit cannot lock out an operator).
- Repeated **invalid** tokens trigger `429 Too Many Requests` with `Retry-After`.

### 3. Monitoring & Health Probes

- **`GET /health`** — Returns `healthy | unhealthy | critical`, `active_providers`, `tiers`, `providers`, `ai`, and `byok` (no internal Redis/cache breakdown).
- **`HEAD /health`** — Returns `200` (hidden from OpenAPI, ideal for uptime monitors and Kubernetes probes).
- **`GET /cache`** — Public aggregate count only: `{"total_cached_requests": <int>}` (excludes internal `lyrica:prov:*`, `lyrica:lb:*`, and `lyrica:neg:*` keys).

### 4. Admin Operations Quick Reference

```bash
export ADMIN_KEY="your-secret"

# Consolidated diagnostics (version, uptime, profile, Redis, cache, providers, proxies, config, recent_logs)
curl -H "Authorization: Bearer $ADMIN_KEY" http://localhost:7860/admin

# Self-diagnostic check (platform-aware: skips uvloop warning on Windows)
curl -H "Authorization: Bearer $ADMIN_KEY" http://localhost:7860/admin/doctor

# Cache stats & full wipe (preserves provider health state in Redis)
curl -H "Authorization: Bearer $ADMIN_KEY" http://localhost:7860/admin/cache
curl -X DELETE -H "Authorization: Bearer $ADMIN_KEY" http://localhost:7860/admin/cache

# Hot-reload .lyrica.config
curl -X POST -H "Authorization: Bearer $ADMIN_KEY" http://localhost:7860/reload

# Incident control on a single provider (hold | release | enable | disable)
curl -X POST -H "Authorization: Bearer $ADMIN_KEY" "http://localhost:7860/admin/providers/kugou/hold?seconds=300"
curl -X POST -H "Authorization: Bearer $ADMIN_KEY" http://localhost:7860/admin/providers/kugou/release
```

### 5. Distributed Rate Limiting Trade-Off

By default, rate limiting uses a sub-millisecond in-process sliding window per worker (`LYRICA_RATELIMIT_REDIS=false`). Only enable `LYRICA_RATELIMIT_REDIS=true` when you have a **low-latency** Redis instance (same VPC/region); against remote cloud Redis over TLS, per-request round-trips add noticeable latency to every endpoint.

### 6. Proxy Pool Management

All proxy mutations require `Authorization: Bearer <ADMIN_KEY>` and a JSON body (never query strings):

- Invalid schemes (`ftp://`, missing scheme) return **`400`**.
- Duplicate valid proxies return **`200 skipped`**.
- `GET /proxy/list` masks credentials; `GET /admin` displays full proxy details for authenticated operators.

---

## Where to Go Next

- [API Overview](../api/overview.md) · [Lyrics API](../api/lyrics.md) · [Administration API](../api/administration.md)
- [Environment Variables](../configuration/environment.md) · [User Config](../configuration/user-config.md)
- [System Architecture](../architecture/overview.md) · [Docker & Compose](../deployment/docker.md) · [Cloud Platforms](../deployment/cloud.md)
- [Providers Overview](../providers/overview.md) · [Adding a Provider](../ADDING_A_PROVIDER.md)
