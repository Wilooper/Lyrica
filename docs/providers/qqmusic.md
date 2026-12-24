# Chinese Sources

Lyrica includes four Chinese-catalog providers, all tagged with `regions = ("CN",)` and `scripts = ("han",)`. On Han (Chinese) queries they receive a `1.5×` SWRR ranking boost via `src/core/script_detect.py`; on Latin-only queries they stay at `1.0×`.

## Summary

| ID | Provider | File | Tiers | `not_found_is_404` | Cost | `fetch_by_id` | Transport / Format |
|---:|---|---|---|---:|---:|---|---|
| 15 | `qqmusic` | `src/sources/qqmusic_fetcher.py` | `LP` | `False` (`allow_404`) | `1` | No | `self.http_get`/`http_post` (LRC) |
| 9 | `kugou` | `src/sources/kugou_fetcher.py` | `WLP` | `False` (`allow_404`) | `1` | No | `self.http_get` (base64 + XOR + zlib KRC) |
| 16 | `kuwo` | `src/sources/kuwo_fetcher.py` | `LP` | `False` (`allow_404`) | `1` | No | `self.http_get` (JSON `lrclist`) |
| 4 | `netease` | `src/sources/netease_fetcher.py` | `LP` | `False` | `1` | No | `syncedlyrics` executor (LRC) |

---

## QQ Music (`15`, `qqmusic`)

- **Search**: Tries `GET https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg` first, falling back to `POST https://u.y.qq.com/cgi-bin/musicu.fcg` (`DoSearchForQQMusicDesktop`).
- **Lyrics**: `GET https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg?songmid={mid}&format=json&nobase64=1&g_tk=5381` (with `Referer: https://y.qq.com/`).
- **Parsing**: Parses LRC timestamps with shared `parse_lrc()`. Up to 3 candidates are tried.
- **Note**: If QQ Music returns unsynced text without LRC tags, `parse_lrc()` returns `[]` and the candidate is skipped. JSON decode errors are currently caught per-candidate rather than raising `ProviderBadResponse`.

```bash
curl "http://localhost:7860/v2/lyrics?artist=Jay+Chou&song=Qing+Hua+Ci&sequence=15&tier=line"
```

---

## Kugou (`9`, `kugou`)

- **Endpoints**:
  1. Search: `GET https://mobileservice.kugou.com/api/v3/lyric/search` (`keyword={song} {artist}`)
  2. Lyric search: `GET https://krcs.kugou.com/search?hash={hash}`
  3. Download: `GET https://lyrics.kugou.com/download?id={id}&accesskey={accesskey}&fmt=krc&charset=utf8`
- **KRC decoding**: Strips optional `<!--KG_TAG_RES_START-->` / `<!--KG_TAG_RES_END-->` wrappers on JSON responses, base64-decodes the KRC payload, strips the 4-byte `krc1` header, XOR-decrypts with Kugou's 16-byte key, and zlib-decompresses to UTF-8.
- **Word sync**: `_parse_krc()` extracts `[start_ms,duration_ms]<word_start,word_dur,0>word` spans into `timed_lyrics[].words`. Repeated chorus/refrain lines are preserved (no `seen_texts` deduplication).
- **Duration normalization**: `_ms_from_optional()` converts seconds (`< 10_000`) to milliseconds.
- **Errors**: Malformed JSON, invalid base64, or zlib errors raise `ProviderBadResponse`.

```bash
curl "http://localhost:7860/v2/lyrics?artist=Jay+Chou&song=Qing+Hua+Ci&sequence=9&tier=word"
```

---

## Kuwo (`16`, `kuwo`)

- **Search**: `GET https://search.kuwo.cn/r.s` (HTTPS) with `Referer: https://m.kuwo.cn/`. Scores up to 10 results, penalizing variant markers (`remix`, `live`, `cover`, `instrumental`, `伴奏`, `现场`, etc.), and tries up to 8 candidates.
- **Lyrics**: `GET https://m.kuwo.cn/newh5/singles/songinfoandlrc?musicId={rid}&httpsStatus=1` (`httpsStatus=1` is required by the upstream API).
- **Parsing**: Converts `data.lrclist[]` (`lineLyric`, `time` seconds) into timed lines with `end_time` filled from the next line's start.

---

## NetEase (`4`, `netease`)

- **Backend**: Calls `syncedlyrics.search(query, providers=["NetEase"])` inside `loop.run_in_executor(None, ...)` with `asyncio.wait_for(..., timeout=15.0)`.
- **Parsing**: Uses `parse_lrc()` when `[` and `]` tags are present; otherwise returns plain text.
- **Errors & caveats**:
  - Timeouts raise `ProviderTimeout`; other exceptions raise `ProviderError` (without granular `429`/`401` status classification).
  - If `syncedlyrics` is not installed (`ImportError`), logs an error and returns `None`.
  - Runs outside `BaseFetcher`'s `httpx` pool and `proxy_policy`.
