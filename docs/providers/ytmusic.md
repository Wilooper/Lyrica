# YouTube Music — Standalone Lyrics Extraction Service (Reverse-Engineered)

**Status:** experimental / R&D — lives in `services/ytmusic_standalone/` (NOT yet in `src/sources/`).

This document explains how the standalone YouTube Music lyrics service works, how it was
reverse-engineered, why no user cookies are required, and how to promote it into Lyrica's
fetcher layer once it proves itself.

> ⚠️ YouTube Music is an undocumented, private internal API. Endpoints, response shapes, and
> anti-bot heuristics can change without notice. This service is intentionally kept **outside**
> `src/sources/` until it is stable enough to replace the legacy `youtube_fetcher.py`.

---

## 1. Why a standalone service first?

Per the Lyrica v2 R&D rules (see `agent.md` in the parent directory):

1. Build a **standalone service** for the source.
2. Make it return a schema similar to Lyrica's canonical `build_result`.
3. Write a **proper test suite** (offline unit tests + optional real-browser integration tests).
4. Run tests and measure performance/metrics.
5. Only if it works well → convert into a fetcher and add it as a source in lyrics.

This doc covers steps 1–4 for YouTube Music.

---

## 2. The old approach (and why it's being replaced)

The legacy `src/sources/youtube_fetcher.py` uses three layers:

| Layer | Tool | Problem |
|-------|------|---------|
| 1 | `ytmusicapi.get_lyrics()` | Calls undocumented internal endpoints with fixed request signatures; breaks when YouTube rotates signing keys or endpoint shapes. Needs `headers_auth.json` (browser cookies) for reliable results. |
| 2 | `youtube-transcript-api` | Only gets auto-captions for music videos that happen to have them; many official music tracks have no captions. |
| 3 | `yt-dlp` subtitles | Slow (full page extraction), fragile, needs cookies for age-restricted/region-blocked content. |

The legacy stack is **cookie-dependent** and **breaks frequently**. The new service replaces it.

---

## 3. The new approach — Playwright-driven Chromium

### Core idea

Instead of calling raw HTTP endpoints (which require reverse-engineering request signing,
cookies, and TLS fingerprints), we drive a **real headless Chromium browser** with Playwright.
The browser loads `music.youtube.com` exactly like a human visitor:

- Chromium manages its **own session cookie jar** — no `cookies.txt` / `headers_auth.json`
  file is ever required from the user.
- JavaScript runs normally, so YouTube's hydration, consent dialogs, and anti-bot
  challenges are handled by the browser itself.
- We **intercept network responses** and scan JSON bodies for lyrics data.

Because we execute real JS and let Chromium handle TLS/fingerprinting/cookies naturally, this
approach is more resilient to endpoint changes than a raw HTTP client. The trade-off is higher
per-request latency (~1–3 s cold), which is fine because Lyrica caches results multi-tier.

### No user cookies required

The service works in fully **unauthenticated** mode:

- It never reads `cookies.txt` or `headers_auth.json`.
- The browser's cookie jar is ephemeral (fresh context per service run).
- Consent/cookie dialogs are dismissed automatically by clicking "I agree / Accept all".

### Extraction flow

```
start()
  ├─ launch stealth Chromium (no automation flags, real UA, 1920x1080)
  ├─ new browser context (en-US locale, realistic viewport)
  ├─ new page
  ├─ goto music.youtube.com  (commit + networkidle)
  ├─ dismiss consent dialog (click "I agree"/"Accept all")
  ├─ search "{song} {artist}"  (direct /search?q= URL)
  ├─ parse search-result candidates: prefer watch?v= links (individual songs)
  │   (browse/MPREb links point to playlists/albums, which have no LYRICS panel)
  ├─ for each candidate (up to max_candidates):
  │     ├─ goto candidate song page
  │     ├─ wait for network idle
  │     ├─ scan captured response bodies for lyrics JSON (backup)
  │     ├─ click the "LYRICS" button to render the lyrics panel
  │     ├─ wait for lyrics to render, then scrape DOM:
  │   │     yt-formatted-string.description elements → per-line lyrics
  │     └─ return first success
  └─ close
```

### What we look for

YouTube Music does **not** expose a lyrics endpoint on initial page load — lyrics are fetched/rendered only after the viewer clicks the "LYRICS" button. Therefore:

1. **Network scan (backup)**: We still intercept responses matching
   `youtubei/v1/{search,browse,player,lyrics,...}` and scan their JSON bodies for
   lyric nodes (`text`/`simpleText`/`runs` + `startTimeMs`/`endTimeMs`). This catches
   any lyrics that ship in the initial payload.
2. **DOM scrape (primary)**: We click the "LYRICS" button, wait for the panel to
   render, then extract per-line text from
   `yt-formatted-string.description` elements (class
   `description style-scope ytmusic-description-shelf-renderer`). This is the
   reliable path and returns clean plain-text lyrics.

Because YouTube Music renders lyrics as plain text lines (not per-word timestamps in
the DOM), the current extraction yields **plain lyrics** (`hasTimestamps=False`).
Timed/syllable-level sync would require a separate reverse-engineering effort on the
synced-lyrics panel.

---

## 4. Canonical output schema

The service returns a `LyricsResult` whose `to_dict()` matches Lyrica's canonical
`build_result` shape, so it can be dropped into the fetcher layer with zero translation:

```json
{
  "source": "youtube_music_standalone",
  "artist": "Coldplay",
  "title": "Yellow",
  "lyrics": "Look at the stars\nLook how they shine for you...",
  "hasTimestamps": true,
  "timestamp": "2026-12-10 13:00:00",
  "timed_lyrics": [
    {"text": "Look at the stars", "start_time": 1000, "end_time": 5000, "id": "yt_0"},
    {"text": "Look how they shine for you", "start_time": 5000, "end_time": 9000, "id": "yt_1"}
  ],
  "duration": 267000,
  "videoId": "dQw4w9WgXcQ",
  "strategy": "candidate_network",
  "cache_hit": false
}
```

- `source` — service identifier.
- `lyrics` — plain-text lyrics (derived from timed lines if no separate plain text).
- `hasTimestamps` — true when `timed_lyrics` present.
- `timed_lyrics` — list of `{text, start_time, end_time, id[, words]}`.
- `strategy` — which extraction succeeded (`candidate_network`, `candidate_dom`, `network_scan`).
- `cache_hit` — set by the service layer when served from the in-memory cache.

---

## 5. How to run

From the experiment directory:

```bash
cd "/home/shaurya/Lyrica R&D/Lyrica-2-experiment"
source venv/bin/activate
```

The standalone service has its own tiny dependency file:

```bash
cd services/ytmusic_standalone
pip install -r requirements.txt   # playwright
```

Then use it:

```python
import asyncio
from services.ytmusic_standalone.service import YTMusicService

async def main():
    svc = YTMusicService(cache_ttl_seconds=300)
    await svc.start()
    try:
        result = await svc.get_lyrics("Coldplay", "Yellow")
        print(result.to_dict())
        print("health:", svc.health())
    finally:
        await svc.close()

asyncio.run(main())
```

Run the test suite:

```bash
# offline unit tests (fast, no browser, no network)
python -m pytest Test/test_ytmusic_standalone.py -q -m "not integration"

# include real-browser integration tests (needs network + Chromium)
YTM_RUN_INTEGRATION=1 python -m pytest Test/test_ytmusic_standalone.py -q
```

### Environment variables

| Variable | Default | Meaning |
|----------|---------|---------|
| `YTM_HEADLESS` | `true` | Run Chromium headless |
| `YTM_CHANNEL` | `chromium` | `chromium` \| `chrome` \| empty |
| `YTM_USER_AGENT` | Chrome 126 UA | Browser user agent |
| `YTM_TIMEOUT_MS` | `30000` | Page action timeout |
| `YTM_NAV_TIMEOUT_MS` | `30000` | Navigation timeout |
| `YTM_MAX_SEARCH_RESULTS` | `5` | Candidates parsed from search |
| `YTM_MAX_CANDIDATES` | `3` | Candidates tried before giving up |
| `YTM_CACHE_TTL_SECONDS` | `300` | In-memory cache TTL |
| `YTM_BASE_URL` | `https://music.youtube.com` | YouTube Music origin |
| `YTM_RUN_INTEGRATION` | unset | Set to `1` to enable integration tests |

---

## 6. Test strategy

### Unit tests (`Test/test_ytmusic_standalone.py`, `-m "not integration"`)

Run fully offline with no browser and no network:

- `TestLyricsResult` — canonical schema round-trip (`to_dict`/`from_dict`), `is_success`,
  `is_empty`.
- `TestExtractionStats` — metrics serialization.
- `TestJsonScanning` — core reverse-engineering logic: extracts lyrics from flat timed JSON,
  nested JSON, and returns `(None, None)` for unusable payloads.
- `TestServiceLayer` — cache TTL behavior, cache hit on repeat, delegation to extractor,
  health summary with no network.
- `TestConfig` — defaults and API path list.

### Integration tests (`-m "integration"`, gated by `YTM_RUN_INTEGRATION=1`)

Launch real Playwright Chromium against `music.youtube.com`. These are slow and network-dependent,
so they are **skipped by default**. See `Test/test_ytmusic_standalone_integration.py`.

---

## 7. Performance & metrics to measure

Before promoting to `src/sources/youtube_fetcher.py`, measure:

| Metric | Target | How to measure |
|--------|--------|----------------|
| Cold-start latency (first song) | < 3 s | `ExtractionStats.latency_ms` |
| Warm/cached latency | < 50 ms | service in-memory cache hit |
| Success rate (top-50 songs) | > 80% | integration tests over a song list |
| Network calls intercepted per song | < 10 | `network_calls_intercepted` |
| Cookie files required | 0 | confirm no `cookies.txt` read |

Record results in `docs/release-notes/` as you iterate.

---

## 8. Promotion path (when to convert into a fetcher)

Promote `services/ytmusic_standalone/` into `src/sources/youtube_fetcher.py` only when:

- [ ] Unit tests pass offline (`-m "not integration"`).
- [ ] Integration tests pass on a representative song list (`YTM_RUN_INTEGRATION=1`).
- [ ] Success rate > 80% and cold latency < 3 s.
- [ ] A thin adapter wraps `YTMusicService` to match `BaseFetcher.fetch(artist, song, timestamps)`.
- [ ] It is registered in `ALL_FETCHERS` and added to the fallback sequence behind a feature flag.
- [ ] The legacy fetcher is removed or deprecated.

---

## 9. Risks & maintenance

- **YouTube changes internal API shapes** → JSON scanning heuristics break. Fix `_scan_json_for_lyrics` / `_extract_lyrics_from_json`.
- **Anti-bot challenges (CAPTCHA)** → increase stealth (user agent, viewport, add more `navigator` overrides), or rotate contexts more frequently.
- **Consent dialog changes** → update `CONFIG.browser.consent_selectors`.
- **Rate limiting** → YouTube may throttle rapid searches from one IP; rely on Lyrica's cache and per-provider rate limits/buckets.

---

## 10. Files

```
services/ytmusic_standalone/
├── __init__.py        # public exports
├── config.py          # BrowserConfig, ServiceConfig, env overrides
├── models.py          # LyricsResult, TimedLine, ExtractionStats
├── extractor.py       # Playwright-driven reverse-engineering extractor
├── service.py         # YTMusicService (cache + stats + public API)
├── requirements.txt   # playwright
└── (tests live in ../Test/test_ytmusic_standalone.py)
```
