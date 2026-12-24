# Community & Keyless Synced Sources

These keyless providers form the backbone of Lyrica's default sync chain (`src/fetch_controller.py`). All of them use `BaseFetcher.http_get()` with the shared per-event-loop `httpx.AsyncClient` pool and declare `not_found_is_404 = True`.

## Summary

| ID | Provider | File | Tiers | Cost | `fetch_by_id` | Format |
|---:|---|---|---|---:|---|---|
| 2 | `lrclib` | `src/sources/lrclib_fetcher.py` | `WLP` | `1` | Yes | Lyricsfile YAML (word), LRC (line), plain |
| 21 | `unison` | `src/sources/unison_fetcher.py` | `WLP` | `2` | Yes | TTML (word/line/plain) |
| 7 | `lrcmux` | `src/sources/lrcmux_fetcher.py` | `WLP` | `1` | No | JSON lines (word/line/plain) |
| 11 | `better_lyrics` | `src/sources/better_lyrics_fetcher.py` | `WLP` | `1` | No | TTML (word/line/plain) |
| 12 | `lrc_red` | `src/sources/lrc_red_fetcher.py` | `WLP` | `2` | No | JSON lines + word groups |
| 19 | `lyricsovh` | `src/sources/lyricsovh_fetcher.py` | `P` | `1` | No | Plain JSON |

---

## LRCLIB (`2`, `lrclib`)

- **Endpoints**: `LRCLIB_API_URL` (default `https://lrclib.net/api/get`), `/api/search`, and `/api/get/{track_id}` (`fetch_by_id`).
- **Sync tiers**:
  - `word` — parsed from `lyricsfile` YAML when `hasWordSync` is true and `word_level=True` (requires `pyyaml`, degrades cleanly to line sync otherwise).
  - `line` — parsed from `syncedLyrics` via `parse_lrc()`.
  - `plain` — `plainLyrics` or tag-stripped `syncedLyrics`.
- **Duration steering**: When `duration_ms` is passed, LRCLIB queries with `duration` (rounded seconds). If the default pick differs by more than `10_000 ms`, it searches for a closer cut (`only_close=True`).
- **Errors**: Raises `ProviderBadResponse` on invalid JSON (including in `fetch_by_id()`), `ProviderRateLimited` on `429`, `ProviderTimeout`/`ProviderConnectError`/`ProviderHTTPError` on transport/HTTP failures, and `ProviderError` on unexpected non-`ProviderError` exceptions.
- **Note**: `fetch()` uses `get_http_client()` (or a temporary `AsyncClient` when a `proxy` argument is explicitly passed); `fetch_by_id()` uses `self.http_get()`. Default `timestamps` parameter on `fetch()` is `True`.

```bash
curl "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow&sequence=2&tier=line"
```

---

## Unison (`21`, `unison`)

- **Endpoints**: `GET https://unison.betterlyrics.org/lyrics/search?q={song} {artist}` and `GET https://unison.betterlyrics.org/lyrics/{id}`.
- **Sync tiers**: Community TTML parsed with `src/core/ttml.py` (`parse_ttml()`), yielding `word` when word spans are present, else `line`/`plain`.
- **Features**:
  - `cost_per_fetch = 2` (search + lyrics request).
  - Sorts candidates by proximity to `duration_ms` using `DURATION_TOLERANCE_MS`.
  - Implements `fetch_by_id()` for direct routing-index lookups.
  - URL-encodes `track_id` path segments with `urllib.parse.quote(..., safe="")`.
- **Errors**: Raises `ProviderBadResponse` on invalid search JSON; HTTP/transport failures propagate from `self.http_get()`.

---

## Lrcmux (`7`, `lrcmux`)

- **Endpoint**: `GET {LRCMUX_API_URL}/get` (default `https://api.lrcmux.dev/get`) with `sources=musixmatch`, `format=json`.
- **Sync tiers**: Sends `level=word` when `timestamps=True` and `word_level=True`, `level=line` when `timestamps=True` and `word_level=False`, and omits `level` for plain requests.
- **Features**: Returns `album`, `duration`, `isrc`, and `sync_level` metadata alongside `timed_lyrics`.
- **Errors**: Uses `self.http_get()` directly and raises `ProviderBadResponse` on invalid JSON.

---

## Better Lyrics (`11`, `better_lyrics`)

- **Endpoint**: `GET https://api.betterlyrics.org/getLyrics?s={song}&a={artist}`.
- **Sync tiers**: Parses TTML (`<tt`) via `src/core/ttml.py` (`parse_ttml()`) for `word`/`line` timing; falls back to raw `lyrics`/`text` as plain text if no TTML is present.
- **Errors**: Raises `ProviderBadResponse` on invalid JSON.

---

## Lrc.red (`12`, `lrc_red`)

- **Endpoints**: `GET https://lrc.red/search.json?q={song} {artist}` and `GET https://lrc.red/s/{isrc}.song.json`.
- **Sync tiers**: Parses `lines[].begin`/`end` (seconds → ms) and nested `words` groups into `word`/`line`/`plain`.
- **Features**:
  - `cost_per_fetch = 2` (search + lyrics request).
  - URL-encodes `isrc` path segments with `urllib.parse.quote(..., safe="")`.
  - Returns `song_id=isrc`, `album`, and `duration_ms`.
- **Errors**: Raises `ProviderBadResponse` on invalid search JSON.

---

## lyrics.ovh (`19`, `lyricsovh`)

- **Endpoints**: `GET https://api.lyrics.ovh/v1/{artist}/{title}` with fallback to `GET https://api.lyrics.ovh/suggest/{query}` (up to 3 candidates).
- **Sync tiers**: `plain` (`P`) only.
- **Errors**: Uses `self.http_get()` with proper URL encoding and raises `ProviderBadResponse` on invalid JSON.
