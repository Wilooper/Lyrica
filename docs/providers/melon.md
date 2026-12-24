# Melon

- **ID**: `10` (`melon`)
- **Implementation**: `src/sources/utanet_fetcher.py` (`UtanetFetcher`)
- **Tiers**: `plain` (`P`)
- **Flags**: `not_found_is_404 = False`, `cost_per_fetch = 1`, `fetch_by_id = No`
- **Regions / Scripts**: `KR` / `hangul` (receives `1.5×` SWRR boost on Hangul queries, `0.5×` on other non-Latin scripts)

## Requirements

Melon requires the optional HTML parser **`selectolax`** (`from selectolax.lexbor import LexborHTMLParser`). If `selectolax` is not installed, `src/sources/__init__.py` logs a warning and skips `melon` without crashing the server.

```bash
pip install selectolax
```

## How It Works

No browser, Chromium, or user cookies are required. All requests go through `BaseFetcher.http_get()` with `allow_404=True`:

1. **Search**: Tries up to 5 public Melon search URL patterns (`/search/keyword/index.jsp`, `/search/total/index.jsp`, `/search/song/index.jsp`, `/search/lyric/index.jsp`, `/search/`) and extracts up to 3 unique `songId` links matching `a[href*='songId'], a[href*='goSongDetail']`.
2. **Lyrics fetch**: Requests `GET https://www.melon.com/song/detail.htm?songId={song_id}` and parses `<div class="lyric">` via `LexborHTMLParser`.
3. **Result**: Returns plain-text lyrics with `song_id` set (`fetch_by_id()` is not implemented).

## Error Handling

- If all search patterns return 404 or no candidates, returns `None` (unless a `ProviderError` occurred, in which case the last `ProviderError` is re-raised).
- Note: `self.timeout` is accepted by `__init__` but not currently forwarded to `self.http_get()`.
- Search queries currently use `query.replace(" ", "+")` instead of full URL encoding.

## Usage

```bash
curl "http://localhost:7860/v2/lyrics?artist=IU&song=Palette&sequence=10&tier=plain"
```
