# Genius

- **ID**: `1` (`genius`)
- **Implementation**: `src/sources/genius_fetcher.py` (`GeniusFetcher`)
- **Tiers**: `plain` (`P`)
- **Flags**: `not_found_is_404 = False`, `cost_per_fetch = 1`, `fetch_by_id = No`, **Token-gated (`GENIUS_TOKEN`)**
- **Regions / Scripts**: Global

## How It Works

`GeniusFetcher` is **token-gated** in `src/sources/__init__.py`: it is loaded **only** when `GENIUS_TOKEN` is set (otherwise skipped at startup with `Genius fetcher skipped (set GENIUS_TOKEN to enable)`).

The official Genius API does not return lyrics text directly; it returns metadata including the song's web URL. `GeniusFetcher` follows a multi-step flow:

1. **Official API search**: Calls `GET https://api.genius.com/search?q={song} {artist}` with `Authorization: Bearer {GENIUS_TOKEN}` (with internal fallback to `/api/search/multi` only after the fetcher is loaded with a token).
3. **Candidate selection**: `_find_best_match()` prefers an exact artist + title match, then an artist match, then the first song hit (downstream confidence verification in `src/core/verifier.py` rejects wrong songs).
4. **Page scraping**: Calls `self.http_get(page_url, allow_404=True)` and extracts lyrics across multiple `<div data-lyrics-container="true">` elements by tracking nested `<div>` depth (avoiding premature truncation at inner `</div>` tags). UI elements marked `data-exclude-from-selection="true"`, contributor headers, and trailing `Embed` footers are stripped.
5. **Preloaded state fallback**: If container parsing yields no lyrics, `_extract_preloaded_lyrics()` checks `window.__PRELOADED_STATE__` JSON embedded in the page.

## Configuration

| Environment Variable | Required | Description |
|---|---|---|
| `GENIUS_TOKEN` | **Yes** (to load `genius`) | Genius client access token from `genius.com/api/clients`. `src/sources/__init__.py` skips loading `genius` when unset. |

## Usage

```bash
curl "http://localhost:7860/lyrics?artist=Coldplay&song=Yellow&sequence=1&tier=plain"
```

## Notes & Known Limitations

- Genius provides **plain lyrics only** (no timestamps).
- `song_id` is not currently included in `build_result()`, and `fetch_by_id()` is not implemented.
- When `GENIUS_TOKEN` is unset, `headers_api` is initialized to `{}` and the `/songs/{id}` fallback step is skipped cleanly without raising `UnboundLocalError`.
- The official API and `_public_search()` helpers currently use `get_http_client()` directly rather than `self.http_get()`, and log/return `[]` on HTTP errors instead of propagating `ProviderError`.
- Page scraping requires at least 5 words to be accepted; shorter results are treated as empty.
