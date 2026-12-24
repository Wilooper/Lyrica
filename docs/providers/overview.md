# Providers Overview

Lyrica aggregates lyrics from **19 registered providers** defined in `src/sources/__init__.py` and assigned pinned numeric IDs in `_SOURCE_BY_ID` (`src/fetch_controller.py`). Every fetcher inherits from `BaseFetcher` (`src/sources/base_fetcher.py`).

## Canonical Provider Registry (`_SOURCE_BY_ID`)

Numeric IDs are a stable public API contract for the `sequence` query parameter (for example, `sequence=2,21,1`). Existing IDs are never renumbered.

| ID | Name | Tiers | `not_found_is_404` | `cost_per_fetch` | `fetch_by_id` | Regions | Scripts | Auth / Optional Dep |
|---:|---|---|---:|---:|---|---|---|---|
| 1 | `genius` | `P` | `false` | `1` | No | Global | — | Optional `GENIUS_TOKEN` (public fallback works without it) |
| 2 | `lrclib` | `WLP` | `true` | `1` | Yes | Global | — | Keyless |
| 4 | `netease` | `LP` | `false` | `1` | No | `CN` | `han` | Keyless (via `syncedlyrics`) |
| 5 | `megalobiz` | `LP` | `false` | `1` | No | Global | — | Keyless (via `syncedlyrics`) |
| 6 | `musixmatch` | `LP` | `false` | `1` | No | Global | — | **Requires `MUSIXMATCH_TOKEN`** (skipped when unset) |
| 7 | `lrcmux` | `WLP` | `true` | `1` | No | Global | — | Keyless (`LRCMUX_API_URL`, default `https://api.lrcmux.dev`) |
| 8 | `apple_music` | `SWL` | `false` | `1` | No | Global | — | **Requires `APPLE_MUSIC_DEVELOPER_TOKEN`** (or `DEVELOPER_TOKEN`) |
| 9 | `kugou` | `WLP` | `false` | `1` | No | `CN` | `han` | Keyless |
| 10 | `melon` | `P` | `false` | `1` | No | `KR` | `hangul` | Keyless (requires `selectolax`) |
| 11 | `better_lyrics` | `WLP` | `true` | `1` | No | Global | — | Keyless |
| 12 | `lrc_red` | `WLP` | `true` | `2` | No | Global | — | Keyless |
| 14 | `ytmusic` | `LP`* | `false` | `1` | No | Global | — | Keyless |
| 15 | `qqmusic` | `LP` | `false` | `1` | No | `CN` | `han` | Keyless |
| 16 | `kuwo` | `LP` | `false` | `1` | No | `CN` | `han` | Keyless |
| 17 | `petitlyrics` | `P` | `false` | `1` | No | `JP` | `kana`, `han` | Keyless |
| 18 | `vibe` | `LP` | `false` | `1` | No | `KR` | `hangul` | Keyless |
| 19 | `lyricsovh` | `P` | `true` | `1` | No | Global | — | Keyless |
| 20 | `genie` | `P` | `false` | `1` | No | `KR` | `hangul` | Keyless |
| 21 | `unison` | `WLP` | `true` | `2` | Yes | Global | — | Keyless |

*Note: `ytmusic` declares `tiers = ('line', 'plain')` in `src/sources/ytmusic_fetcher.py`, but its current youtubei JSON extractor only returns plain text. See [YouTube Music](ytmusic.md).*

### Tier Codes

| Code | Tier | Meaning |
|---|---|---|
| `S` | `syllable` | Per-syllable timing (currently only `apple_music`) |
| `W` | `word` | Per-word timing |
| `L` | `line` | Per-line LRC/TTML timestamps |
| `P` | `plain` | Unsynced plain text lyrics |

## Default Source Priority

When no `sequence` is supplied, `_SOURCE_PRIORITY` in `src/fetch_controller.py` sets the initial tie-breaker order (further adjusted by SWRR load balancing, routing index priors, and script multipliers):

`lrclib`, `unison`, `lrcmux`, `lrc_red`, `genius`, `ytmusic`, `netease`, `megalobiz`, `kugou`, `melon`, `better_lyrics`, `qqmusic`, `kuwo`, `petitlyrics`, `vibe`, `genie`, `lyricsovh`, `musixmatch`, `apple_music`.

When `timestamps=false` (plain request), `apple_music` is excluded because it has no plain-lyrics tier. Plain-only providers are tried first so richer synced providers preserve quota.

## Script and Region Weighting

First-time song lookups use Unicode script detection (`src/core/script_detect.py`) to weight regional providers inside SWRR ranking:

| Condition | Multiplier |
|---|---:|
| Provider has no `scripts`, or query is empty / Latin-only | `1.0×` |
| Query contains a non-Latin script matching provider `scripts` | `1.5×` |
| Query contains a non-Latin script NOT matching provider `scripts` | `0.5×` |

When both `kana` and `han` appear in a query, `han` is dropped from the query set so Japanese providers (`kana`, `han`) receive `1.5×` without boosting Chinese-only (`han`) providers.

## Typed `ProviderError` Contract

Fetchers communicate upstream failures cleanly to the health state machine (`src/core/providers.py`) instead of silently returning `None`:

- Return **`None`** *only* for a clean "song not found" (for example, HTTP 404 when `not_found_is_404 = True` or `allow_404=True`, or empty search hits).
- Raise a **`ProviderError`** subclass (`src/sources/base_fetcher.py`) for transport and protocol failures:

| Exception | Trigger / Meaning | Controller Outcome |
|---|---|---|
| `ProviderTimeout` | Request timeout | `fail` |
| `ProviderConnectError` | DNS, TCP, TLS, or network error | `fail` |
| `ProviderHTTPError` | Unexpected HTTP status (`>= 400`) | `gone` (404) or `fail` |
| `ProviderRateLimited` | HTTP `429` (carries `retry_after`) | `limited` |
| `ProviderAuthError` | HTTP `401` / `403` | `auth` |
| `ProviderBadResponse` | Invalid JSON, XML/KRC decode failure, or broken schema | `fail` |

`BaseFetcher.http_get()` and `http_post()` share a per-event-loop pooled `httpx.AsyncClient` (`keepalive_connections` derived from `resolve_profile().httpx_keepalive` / `LYRICA_HTTPX_KEEPALIVE`), apply adaptive timeouts from recent p99 latency, and honor `src/core/proxy_policy.py`.

## Direct-by-ID Lookup (`fetch_by_id`)

The SQLite provider routing index (`src/core/provider_index.py`) caches `provider_track_id` when a fetcher returns `song_id`. Currently `lrclib` and `unison` implement `fetch_by_id()` to skip search on repeat lookups. If `fetch_by_id()` raises `ProviderRateLimited` or `ProviderAuthError`, `fetch_controller.py` preserves the error and does **not** mark the routing entry stale or fall back to `fetch()`.

## Token-Gated & Optional Providers

- **`musixmatch` (ID 6)**: Loaded only when `MUSIXMATCH_TOKEN` is set.
- **`apple_music` (ID 8)**: Loaded only when `APPLE_MUSIC_DEVELOPER_TOKEN` or `DEVELOPER_TOKEN` is set.
- **`melon` (ID 10)**: Requires optional package `selectolax`; skipped with a warning if not installed.
- **`netease` (ID 4), `megalobiz` (ID 5), `musixmatch` (ID 6)**: Run blocking `syncedlyrics.search()` calls in the default executor with a 15s timeout.

## Provider Guides

- [Community & Keyless Synced Sources](community.md) — LRCLIB, Unison, Lrcmux, Better Lyrics, Lrc.red, lyrics.ovh
- [Genius](genius.md)
- [Apple Music](apple-music.md)
- [Chinese Sources](qqmusic.md) — QQ Music, Kugou (KRC), Kuwo, NetEase
- [Melon](melon.md)
- [YouTube Music](ytmusic.md)
