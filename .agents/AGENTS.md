# Lyrica — Agent Rules & Project Conventions

## Project Overview

Lyrica is a high-performance **Python / FastAPI REST API** (`2.0.0b1`, single source of truth in `src/__init__.py`) that aggregates song lyrics from multiple providers (LRCLIB, Unison, Lrcmux, Lrc.red, Genius, YouTube Music, NetEase, Megalobiz, Kugou, Melon, Better Lyrics, QQ Music, Kuwo, PetitLyrics, VIBE, Genie, lyrics.ovh, plus token-gated Musixmatch and Apple Music) with multi-tier caching, SWRR load balancing + health state machine, confidence verification, and real-time Groq LLM translation/romanization.

## Tech Stack

- **Framework**: FastAPI + Uvicorn (`src/asgi.py`, `src/api/*`)
- **HTTP Client**: `httpx` (async, one pooled `AsyncClient` per event loop in `src/sources/base_fetcher.py`) — never `requests` in `src/`
- **Serialization**: `orjson` with stdlib `json` fallback
- **HTML / TTML Parsing**: Linear `html.parser.HTMLParser` (`src/core/ttml.py`), `selectolax` (Melon), `lxml` (Apple Music) — never `bs4`
- **Python**: 3.11+
- **Config**: `.env` for secrets/infrastructure, `.lyrica.config` (INI) for user & `[providers]` preferences
- **Cache**: Multi-tier caching (`L1 Memory LRU` → `L3 Disk JSON` → `L2 Redis`), `CACHE_VERSION = "v8"`, identity-only raw keys, render-only view keys

## Architecture

```
lyrica/
├── run.py                  # Uvicorn ASGI runner
├── pyproject.toml          # Project metadata, pytest, ruff
├── Dockerfile              # Multi-stage Python 3.11-slim image
├── docker-compose.yml      # App + optional Redis stack
├── src/
│   ├── __init__.py         # Single source of truth for __version__
│   ├── asgi.py             # FastAPI app factory (create_app) + middleware
│   ├── api/                # FastAPI routers (lyrics, meta, misc, catalog, admin, home, deps, docs)
│   ├── core/
│   │   ├── normalizer.py   # Canonical identity & dynamic default sequence
│   │   ├── tiers.py        # Sync tiers (plain < line < word < syllable) & derive_view()
│   │   ├── ttml.py         # Linear O(n) TTML parser (HTMLParser, 512 KiB cap)
│   │   ├── verifier.py     # Confidence scoring & DURATION_TOLERANCE_MS
│   │   ├── singleflight.py # Stampede coalescing
│   │   ├── negative_cache.py
│   │   ├── providers.py    # Quota, health state machine, bulkhead, SWRR load balancer
│   │   ├── provider_store.py # Redis (lyrica:prov:*, lyrica:lb:*) & disk persistence
│   │   └── proxy_policy.py
│   ├── sources/            # Fetchers inheriting BaseFetcher (http_get/http_post, ProviderError)
│   ├── cache.py            # Multi-tier cache with Redis CAS & periodic disk sweeps
│   ├── fetch_controller.py # Phase orchestration, SWRR ranking, hedged fast mode
│   ├── lyrics_core.py      # Raw lookup, read-time filters, background tier upgrade
│   ├── groq_key_manager.py # Groq API key rotation & cooldowns
│   ├── groq_processor.py   # Groq LLM translation/romanization with SUPPORTED_LANGUAGES allowlist
│   ├── translation_cache.py
│   ├── metadata_extractor.py
│   ├── trending_analytics.py
│   ├── user_config.py      # .lyrica.config INI parser
│   └── validator.py
├── scripts/
│   ├── dump_openapi.py     # Exports create_app().openapi() to openapi.json
│   ├── verify_docs.py      # Validates markdown links, images, and code fences
│   └── check_dead_code.py  # Runs vulture with vulture_whitelist.py
├── Test/                   # Pytest unit & integration suite
└── tests/                  # Grafana k6 load & security test suite
```

## Source Registry (`_SOURCE_BY_ID`)

| ID | Name | Tiers | Notes |
|----|------|-------|-------|
| 1 | `genius` | P | Optional `GENIUS_TOKEN` |
| 2 | `lrclib` | WLP | Free, `not_found_is_404=True` |
| 4 | `netease` | LP | Via `syncedlyrics` |
| 5 | `megalobiz` | LP | Via `syncedlyrics` |
| 6 | `musixmatch` | LP | Token-gated (`MUSIXMATCH_TOKEN`) |
| 7 | `lrcmux` | WLP | Free (`api.lrcmux.dev`) |
| 8 | `apple_music` | SWL | Token-gated (`APPLE_MUSIC_DEVELOPER_TOKEN`) |
| 9 | `kugou` | WLP | Chinese KRC word sync |
| 10 | `melon` | P | Korean (`utanet_fetcher.py`, requires `selectolax`) |
| 11 | `better_lyrics` | WLP | Community TTML |
| 12 | `lrc_red` | WLP | Word/line/plain |
| 14 | `ytmusic` | LP | YouTube Music youtubei JSON API |
| 15 | `qqmusic` | LP | Chinese |
| 16 | `kuwo` | LP | Chinese |
| 17 | `petitlyrics` | P | Japanese |
| 18 | `vibe` | LP | Korean |
| 19 | `lyricsovh` | P | Plain |
| 20 | `genie` | P | Korean |
| 21 | `unison` | WLP | Community TTML |

## Key Query Parameters (`/v2/lyrics`, aliases `/lyrics`, `/lyrics/`)

- `artist` (required), `song` (required)
- `tier`: `plain`, `line` (default), `word`, `syllable`
- `allow_lower`: `true` (default) | `false`
- `lite`: `true` | `false`
- `fields`: comma-separated subset of `VALID_LEAN_FIELDS`
- `sequence`: comma-separated source names or pinned IDs (read-time preference)
- `duration`: expected track length in seconds/ms (read-time tolerance check)
- `fast`: `true` | `false` (hedged requests)
- `translate`, `romanize`, `lang` / `language` (validated against `SUPPORTED_LANGUAGES`)
- `config`: `true` | `false` (inherit defaults from `.lyrica.config`)

## Coding Rules

1. **Async-native request path**: Use `httpx` via `get_http_client()` / `BaseFetcher.http_get` / `http_post` (one pooled `AsyncClient` per event loop). Never use `requests` or `bs4` in `src/`.
2. **Typed provider errors**: Fetchers return `None` only for a clean "song not found"; transport/HTTP failures raise `ProviderError` subclasses (`ProviderTimeout`, `ProviderConnectError`, `ProviderHTTPError`, `ProviderRateLimited`, `ProviderAuthError`, `ProviderBadResponse`).
3. **No new load-balancing system**: Extend `src/core/providers.py` (and `src/core/provider_store.py` for persistence).
4. **Fail open on storage**: Redis/disk failures must never fail a request; log and fall back to local state.
5. **Security**: Never accept `?key=` in URLs; admin auth via `Authorization: Bearer` or `X-ADMIN-KEY` with brute-force lockout; redact credentials in logs via `providers.redact()`.
6. **Testing**: Run `python -m pytest Test/ -q` and `python scripts/verify_docs.py`.
