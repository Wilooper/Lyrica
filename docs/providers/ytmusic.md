# YouTube Music

- **ID**: `14` (`ytmusic`)
- **Implementation**: `src/sources/ytmusic_fetcher.py` (`YTMusicFetcher`)
- **Declared Tiers**: `plain` (`P`)
- **Flags**: `not_found_is_404 = False`, `cost_per_fetch = 1`, `fetch_by_id = No`
- **Regions / Scripts**: Global

## How It Works

`YTMusicFetcher` is self-contained and uses the keyless **`youtubei` JSON API** via `BaseFetcher.http_post()` (no browser, cookies, or auth token required):

1. **Search**: `POST https://music.youtube.com/youtubei/v1/search` with `WEB_REMIX` client context (`X-YouTube-Client-Name: 67`) and `query = "{song} {artist}"`. Extracts up to 5 unique `videoId` candidates from `musicCardShelfRenderer` and `musicResponsiveListItemRenderer`.
2. **Watch / Lyrics Tab**: Ranks candidates by title/artist and tries up to 3, calling `POST https://music.youtube.com/youtubei/v1/next` with `videoId` and locating the `"lyrics"` tab's `browseEndpoint.browseId`.
3. **Lyrics Browse**: Calls `POST https://music.youtube.com/youtubei/v1/browse` with `browseId` and extracts text from `contents.sectionListRenderer.contents[].musicDescriptionShelfRenderer.description.runs`.

## Plain Lyrics Only

`YTMusicFetcher` declares `tiers = ('plain',)` and `_extract_lyrics_from_json()` returns `(fast_text, None)`:

- Requests to `ytmusic` return **plain (unsynced) text** with `hasTimestamps: false`.
- When you specifically need line- or word-synced lyrics, prefer `lrclib` (`2`), `unison` (`21`), `lrcmux` (`7`), `better_lyrics` (`11`), `lrc_red` (`12`), or `apple_music` (`8`).

## Error Handling

- Transport/HTTP errors propagate from `self.http_post()` (`allow_404=True`).
- Invalid JSON on the `/browse` response raises `ProviderBadResponse`.
- Non-`200` responses or missing keys on `/search` and `/next` currently return empty candidate lists / `None`.

## Usage

```bash
curl "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow&sequence=14&tier=plain"
```
