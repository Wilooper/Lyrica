# Apple Music

- **ID**: `8` (`apple_music`)
- **Implementation**: `src/sources/apple_music_fetcher.py` (`AppleMusicFetcher`)
- **Tiers**: `syllable`, `word`, `line` (`SWL`) — **no plain tier**
- **Flags**: `not_found_is_404 = False`, `cost_per_fetch = 1`, `fetch_by_id = No`
- **Regions / Scripts**: Global (storefront-configurable)

Apple Music is the only registered provider capable of **syllable-level** synced lyrics. It is skipped at startup unless a developer JWT token is configured, and excluded automatically from `timestamps=false` (plain) requests.

## Configuration

| Environment Variable | Required | Default | Description |
|---|---|---|---|
| `APPLE_MUSIC_DEVELOPER_TOKEN` | Yes (or `DEVELOPER_TOKEN`) | — | Apple Music developer JWT token used for `Authorization: Bearer ...`. |
| `DEVELOPER_TOKEN` | Fallback | — | Alternate env var checked if `APPLE_MUSIC_DEVELOPER_TOKEN` is unset. |
| `MUSIC_USER_TOKEN` | No | — | Optional user token sent as `Music-User-Token`; enables storefront auto-resolution via `/v1/me/storefront`. |
| `APPLE_STOREFRONT` | No | `us` | Catalog storefront code (lowercased). |
| `APPLE_LYRICS_LANGUAGE` | No | `en-gb` | Value for `l[lyrics]` query parameter. |
| `APPLE_LYRICS_SCRIPT` | No | `en-Latn` | Value for `l[script]` query parameter. |

## How It Works

1. **Optional storefront resolution**: If `APPLE_STOREFRONT` is unset and `MUSIC_USER_TOKEN` is provided, queries `GET https://api.music.apple.com/v1/me/storefront`.
2. **Catalog search**: Calls `GET https://api.music.apple.com/v1/catalog/{storefront}/search?term={song} {artist}&types=songs&limit=5`.
3. **Candidate ranking**: Prefers songs whose `artistName` matches the requested artist, then tries up to 3 candidates.
4. **Syllable-lyrics fetch**: Calls `GET https://amp-api.music.apple.com/v1/catalog/{storefront}/songs/{song_id}/syllable-lyrics` with `l[lyrics]`, `l[script]`, and `extend=ttmlLocalizations`.
5. **TTML parsing**: Uses a hardened `lxml.etree.XMLParser` (`resolve_entities=False`, `no_network=True`, `dtd_validation=False`, `load_dtd=False`, `huge_tree=False`) and `_TTMLConverter` to emit `line`, `word`, or `syllable` timed structures.

## Error Contract

`_am_request()` retries retryable statuses (`429`, `500`, `502`, `503`, `504`) and transport errors up to `_DEFAULT_MAX_RETRIES = 3` (with `Retry-After` capped at 30s), then raises typed errors instead of returning `None`:

- `ProviderTimeout` on exhausted timeouts
- `ProviderConnectError` on exhausted transport errors
- `ProviderRateLimited` on exhausted `429`
- `ProviderAuthError` on `401` / `403`
- `ProviderHTTPError` on other non-`200` statuses (except `404`, which returns `None`)
- `ProviderBadResponse` on invalid JSON

## Usage

```bash
curl "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow&sequence=8&tier=syllable"
```

## Notes

- Uses its own per-fetch `httpx.AsyncClient` with `AsyncHTTPTransport(retries=3)` and `get_proxy_manager().get_next()`, rather than `BaseFetcher.http_get()`.
- Returns `song_id` in `build_result()` (for the routing index) but does not yet implement `fetch_by_id()`.
