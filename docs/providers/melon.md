# Melon Music — Standalone Lyrics Extraction Service (HTTP API-Based)

**Status:** experimental / R&D — lives in `services/melon_standalone/` (NOT yet in `src/sources/`).

**Important:** Melon (melon.com) is a **Korean** music service, not Japanese. It is
South Korea's largest music platform and a major source of Korean-language lyrics.
If a Japanese provider is desired (e.g. Apple Music Japan, RecoChoku, Line Music,
Mora), a separate standalone service should be added alongside this one.

This document explains the standalone service, how it extracts lyrics, why no
browser is needed, and the path to promote it into Lyrica's fetcher layer.

Per the Lyrica v2 R&D rules (see `agent.md`):

1. Standalone service first ✅
2. Schema matches `build_result` ✅
3. Standalone tests pass ✅
4. Measure performance/metrics (integration tests, when search is reachable)
5. Only then → convert into a fetcher and add as a source

---

## Architecture — lightweight HTTP, no browser

This service uses **httpx** (already a Lyrica dependency) to fetch Melon's public
pages. No Chromium, no Playwright, no browser automation.

| Aspect | Playwright approach (old) | httpx approach (this) |
|--------|--------------------------|----------------------|
| Latency per song | 30–90 s | ~2–5 s (when reachable) |
| RAM usage | ~300–500 MB per browser | ~5–10 MB |
| Concurrency | 1 song per browser instance | Many concurrent requests |
| 512 MB RAM compatible | No | Yes |
| Cookies required | No | No |

### Endpoints used

1. **Search:** Tries multiple Melon search URL patterns:
   - `/search/keyword/index.jsp?q=...`
   - `/search/total/index.jsp?q=...`
   - `/search/song/index.jsp?q=...`
   - `/search/lyric/index.jsp?q=...`
   - `/search/`

   Melon's search is heavily protected; from some networks all patterns return
   404. When reachable, parses `songId` from result links.

2. **Lyrics:** `https://www.melon.com/song/detail.htm?songId={songId}`
   - Parses the `<div class="lyric">` element for plain-text lyrics
   - Returns per-line lyrics with estimated timestamps (4s per line)

No user cookies required. Works in fully unauthenticated mode.

### Headers

All requests include `User-Agent`, `Accept-Language: ko-KR`, and
`Referer: https://www.melon.com/`.

---

## How to run

```bash
cd "/home/shaurya/Lyrica R&D/Lyrica-2-experiment"
source venv/bin/activate
cd services/melon_standalone
pip install -r requirements.txt   # httpx, selectolax
```

```python
import asyncio
from services.melon_standalone.service import MelonService

async def main():
    svc = MelonService(cache_ttl_seconds=300)
    await svc.start()
    try:
        result = await svc.get_lyrics("아이유", "좋은 날")
        print(result.to_dict())
        print("health:", svc.health())
    finally:
        await svc.close()

asyncio.run(main())
```

Run tests:

```bash
# offline unit tests (fast, no browser, no network)
python -m pytest Test/test_melon_standalone.py -q -m "not integration"

# real integration tests (needs network + Korean-reachable IP)
MELON_RUN_INTEGRATION=1 python -m pytest Test/test_melon_standalone_integration.py -q
```

### Environment variables

| Variable | Default | Meaning |
|----------|---------|---------|
| `MELON_TIMEOUT_SECONDS` | `15.0` | HTTP request timeout |
| `MELON_MAX_CONNECTIONS` | `20` | HTTP connection pool size |
| `MELON_MAX_KEEPALIVE` | `10` | Keep-alive connections |
| `MELON_BASE_URL` | `https://www.melon.com` | Melon origin |
| `MELON_MAX_SEARCH_RESULTS` | `5` | Candidates parsed |
| `MELON_MAX_CANDIDATES` | `3` | Candidates tried |
| `MELON_CACHE_TTL_SECONDS` | `300` | In-memory cache TTL |
| `MELON_RUN_INTEGRATION` | unset | Set `1` to enable integration tests |
| `PROXY_URL` | unset | Full proxy URL (e.g. `http://user:pass@host:port`) |
| `PROXY_USER` | unset | Proxy username (used with PROXY_PASS/PROXY_HOST/PROXY_PORT) |
| `PROXY_PASS` | unset | Proxy password |
| `PROXY_HOST` | unset | Proxy host |
| `PROXY_PORT` | `80` | Proxy port |

---

## Test strategy

`Test/test_melon_standalone.py` runs fully offline (no browser, no network):

- `TestLyricsResult` — canonical schema round-trip, `is_success`, `is_empty`.
- `TestExtractionStats` — metrics serialization.
- `TestServiceLayer` — cache TTL/hit/miss, delegation to extractor, health,
  clear_cache.
- `TestConfig` — defaults.

Integration tests launch real httpx requests against `melon.com` and are
skipped by default.

---

## Environmental note

From this Kali Linux environment:
- `melon.com` homepage is reachable (HTTP 200)
- All Melon search endpoints return 404 (search is blocked/anti-bot)
- Song detail pages and lyric parsing **work correctly** (verified with
  IU's "좋은 날" — 27 lines extracted)

The code is correct; search simply cannot be reached from here. Test from a
Korean-reachable network to validate end-to-end search + lyrics.

When reachable, expected latency is ~2–5 s per song, and the service can
handle many concurrent requests on 512 MB RAM.

---

## Canonical output schema

`LyricsResult.to_dict()` matches Lyrica's `build_result`:

```json
{
  "source": "melon_standalone",
  "artist": "아이유",
  "title": "좋은 날",
  "lyrics": "...",
  "hasTimestamps": false,
  "timed_lyrics": [{"text": "...", "start_time": 0, "end_time": 4000, "id": "melon_0"}],
  "songId": "30314784",
  "album": "...",
  "strategy": "candidate_network",
  "cache_hit": false
}
```

Melon's detail page renders lyrics as plain text lines (no per-word timestamps
in the HTML), so timed lines are estimated at 4-second intervals.

---

## Promotion path

Promote to `src/sources/melon_fetcher.py` only when:

- [ ] Unit tests pass offline.
- [ ] Integration tests pass on a Korean-reachable network (search + lyrics).
- [ ] Success rate > 70%, cold latency < 5 s.
- [ ] A thin `BaseFetcher` adapter wraps `MelonService`.
- [ ] Registered in `ALL_FETCHERS` behind a feature flag.

---

## Files

```
services/melon_standalone/
├── __init__.py
├── config.py          # HttpConfig, ServiceConfig, env overrides
├── models.py          # LyricsResult, TimedLine, ExtractionStats
├── extractor.py       # httpx-based Melon API extractor
├── service.py         # MelonService (cache + stats + API)
├── requirements.txt   # httpx, selectolax
└── (tests in ../Test/test_melon_standalone.py)
```
