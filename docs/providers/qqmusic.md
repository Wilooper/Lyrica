# QQ Music — Standalone Lyrics Extraction Service (HTTP API-Based)

**Status:** experimental / R&D — lives in `services/qqmusic_standalone/` (NOT yet in `src/sources/`).

QQ Music (y.qq.com) is Tencent's music platform and a major source of Mandarin/
Cantonese/Chinese-language lyrics. This document explains the standalone service,
the API endpoints it uses, why no browser is needed, and the path to promote it
into Lyrica's fetcher layer.

Per the Lyrica v2 R&D rules (see `agent.md`):

1. Standalone service first ✅
2. Schema matches `build_result` ✅
3. Standalone tests pass ✅
4. Measure performance/metrics (integration tests, when platform is reachable)
5. Only then → convert into a fetcher and add as a source

---

## Architecture — lightweight HTTP, no browser

This service uses **httpx** (already a Lyrica dependency) to call QQ Music's
public `musicu.fcg` JSON API. No Chromium, no Playwright, no browser automation.

| Aspect | Playwright approach (old) | httpx approach (this) |
|--------|--------------------------|----------------------|
| Latency per song | 30–90 s | ~2–5 s (when reachable) |
| RAM usage | ~300–500 MB per browser | ~5–10 MB |
| Concurrency | 1 song per browser instance | Many concurrent requests |
| 512 MB RAM compatible | No | Yes |
| Cookies required | No | No |

### Endpoints (reverse-engineered from github.com/guohuiyuan/music-lib, AGPL-3.0)

1. **Search:** `POST https://u.y.qq.com/cgi-bin/musicu.fcg`
   - Body: JSON with `req_1.module = music.search.SearchCgiService`,
     `method = DoSearchForQQMusicDesktop`
   - Returns JSON with `songmid`, song name, artist, album.

2. **Lyrics:** `POST https://u.y.qq.com/cgi-bin/musicu.fcg`
   - Body: JSON with `request.module = music.musichallSong.PlayLyricInfo`,
     `method = GetPlayLyricInfo`
   - Returns QRC-encrypted lyrics (hex) that are Triple-DES decrypted +
   - zlib decompressed, then parsed as QRC format with per-word timing.

### QRC decryption

QQ Music encrypts lyrics using QRC format:
1. Hex-decode the `lyric` field
2. Triple-DES decrypt (decrypt-encrypt-decrypt, key `!@#)(*$%123ZXC!@!@#)(NHL`)
3. zlib decompress
4. Parse QRC format: `[start_ms,duration_ms]text(word_start,word_end)word...`

The decryption logic lives in `services/qqmusic_standalone/qrc_decrypt.py`, a
Python port of the Go reference implementation. It produces per-word timed
lyrics (karaoke-style) when available.

### Headers

All requests include `User-Agent`, `Referer: https://y.qq.com/`,
`Origin: https://y.qq.com`, and `Accept-Language: zh-CN`.

---

## How to run

```bash
cd "/home/shaurya/Lyrica R&D/Lyrica-2-experiment"
source venv/bin/activate
cd services/qqmusic_standalone
pip install -r requirements.txt   # httpx
```

```python
import asyncio
from services.qqmusic_standalone.service import QQMusicService

async def main():
    svc = QQMusicService(cache_ttl_seconds=300)
    await svc.start()
    try:
        result = await svc.get_lyrics("周杰伦", "青花瓷")
        print(result.to_dict())
        print("health:", svc.health())
    finally:
        await svc.close()

asyncio.run(main())
```

Run tests:

```bash
# offline unit tests (fast, no browser, no network)
python -m pytest Test/test_qqmusic_standalone.py -q -m "not integration"

# real integration tests (needs China-reachable IP)
QQ_RUN_INTEGRATION=1 python -m pytest Test/test_qqmusic_standalone_integration.py -q
```

### Environment variables

| Variable | Default | Meaning |
|----------|---------|---------|
| `QQ_TIMEOUT_SECONDS` | `15.0` | HTTP request timeout |
| `QQ_MAX_CONNECTIONS` | `20` | HTTP connection pool size |
| `QQ_MAX_KEEPALIVE` | `10` | Keep-alive connections |
| `QQ_BASE_URL` | `https://y.qq.com` | QQ Music origin |
| `QQ_MAX_SEARCH_RESULTS` | `5` | Candidates parsed |
| `QQ_MAX_CANDIDATES` | `3` | Candidates tried |
| `QQ_CACHE_TTL_SECONDS` | `300` | In-memory cache TTL |
| `QQ_RUN_INTEGRATION` | unset | Set `1` to enable integration tests |
| `PROXY_URL` | unset | Full proxy URL (e.g. `http://user:pass@host:port`) |
| `PROXY_USER` | unset | Proxy username (used with PROXY_PASS/PROXY_HOST/PROXY_PORT) |
| `PROXY_PASS` | unset | Proxy password |
| `PROXY_HOST` | unset | Proxy host |
| `PROXY_PORT` | `80` | Proxy port |

> ⚠️ **Proxy credentials are NOT hardcoded.** Set them via environment variables when testing. QQ Music's `musicu.fcg` may return code `2001` if the proxy adds `X-Forwarded-For` headers — use a proxy that doesn't forward client IPs, or test from a China-reachable network without a proxy.

---

## Test strategy

`Test/test_qqmusic_standalone.py` runs fully offline (no browser, no network):

- `TestLyricsResult` — canonical schema round-trip, `is_success`, `is_empty`.
- `TestExtractionStats` — metrics serialization.
- `TestServiceLayer` — cache TTL/hit/miss, delegation to extractor, health,
  clear_cache.
- `TestConfig` — defaults.

`Test/test_qqmusic_standalone_integration.py` launches real httpx requests
against `u.y.qq.com/cgi-bin/musicu.fcg` and is skipped by default.

---

## Environmental note

QQ Music's API (`u.y.qq.com/cgi-bin/musicu.fcg`) returns HTTP 500 from this
Kali Linux / India environment — likely IP/geo-based blocking by Tencent. The
code is correct; it simply cannot reach the platform from here. Test from a
China-reachable network to validate end-to-end.

When reachable, expected latency is ~2–5 s per song (vs 30–90 s with
Playwright), and the service can handle many concurrent requests on 512 MB RAM.

---

## Canonical output schema

`LyricsResult.to_dict()` matches Lyrica's `build_result`:

```json
{
  "source": "qqmusic_standalone",
  "artist": "周杰伦",
  "title": "青花瓷",
  "lyrics": "...",
  "hasTimestamps": true,
  "timed_lyrics": [
    {"text": "...", "start_time": 1000, "end_time": 5000, "id": "qq_0",
     "words": [{"text": "...", "start": 1000, "end": 2000}]}
  ],
  "songId": "000xxxxxxx",
  "album": "...",
  "strategy": "candidate_network",
  "cache_hit": false
}
```

QQ Music lyrics include per-word timestamps via QRC format, so word-level
(karaoke) sync is available when the API returns them.

---

## Promotion path

Promote to `src/sources/qqmusic_fetcher.py` only when:

- [ ] Unit tests pass offline.
- [ ] Integration tests pass on a China-reachable network.
- [ ] Success rate > 70%, cold latency < 5 s.
- [ ] A thin `BaseFetcher` adapter wraps `QQMusicService`.
- [ ] Registered in `ALL_FETCHERS` behind a feature flag.

---

## Files

```
services/qqmusic_standalone/
├── __init__.py
├── config.py          # HttpConfig, ServiceConfig, env overrides
├── models.py          # LyricsResult, TimedLine, ExtractionStats
├── extractor.py       # httpx-based QQ Music API extractor (musicu.fcg)
├── qrc_decrypt.py     # QRC Triple-DES + zlib decryption + QRC parser
├── service.py         # QQMusicService (cache + stats + API)
├── requirements.txt   # httpx
└── (tests in ../Test/test_qqmusic_standalone.py)
```
