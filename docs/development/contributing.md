# Contributing

Thanks for contributing to Lyrica! Please follow these repository conventions so reviews stay fast and reliable.

## Core Conventions

1. **Async-native HTTP**: Always use `httpx` via `get_http_client()` or `BaseFetcher.http_get()` / `http_post()` (one pooled `AsyncClient` per event loop). Never use `requests` or `bs4` in `src/`.
2. **Typed provider errors**: Fetchers return `None` **only** for a clean "song not found". Transport, HTTP, auth, rate-limit, and parse failures must raise `ProviderError` subclasses (`ProviderTimeout`, `ProviderConnectError`, `ProviderHTTPError`, `ProviderRateLimited`, `ProviderAuthError`, `ProviderBadResponse`).
3. **One load-balancing & health system**: Extend `src/core/providers.py` (and `src/core/provider_store.py` for persistence). Do not introduce a separate circuit breaker or load balancer.
4. **Fail open on storage**: Redis/disk/SQLite failures must log and fall back to local state rather than failing user requests.
5. **Security first**:
   - Never accept `?key=` in URLs; admin auth uses `Authorization: Bearer` or `X-ADMIN-KEY`.
   - Never accept secrets/proxy credentials in query parameters.
   - Redact credentials in logs via `providers.redact()`.
   - Use parameterized SQLite queries and hardened XML/HTML parsers (`HTMLParser`, `selectolax`, or `lxml` with `resolve_entities=False, no_network=True`).

## Adding a New Lyrics Fetcher

1. Create `src/sources/<name>_fetcher.py` subclassing `BaseFetcher`.
2. Declare:
   - `source_name` (exact match to `_SOURCE_BY_ID` in `src/fetch_controller.py`)
   - `tiers` (best first, subset of `("syllable", "word", "line", "plain")`)
   - `not_found_is_404` and `cost_per_fetch` as appropriate
3. Implement `async def fetch(self, artist: str, song: str, timestamps: bool = False)` (and optional `fetch_by_id()`), using `self.http_get()` / `self.http_post()` and `build_result()`.
4. URL-encode dynamic path segments with `urllib.parse.quote(..., safe="")`.
5. Register the fetcher in `src/sources/__init__.py` and assign a canonical ID in `src/fetch_controller.py` (`_SOURCE_BY_ID`).
6. Add mocked unit tests in `Test/` (never rely on live third-party APIs in default pytest runs).

## Before Opening a Pull Request

```bash
python scripts/quality.py
python scripts/dump_openapi.py   # only if you changed API routes/schemas
python scripts/verify_docs.py    # if you edited markdown docs
```

Keep commits focused, avoid committing `.env`, `data/`, `cache_data/`, logs, or editor files, and follow the [Testing Guide](testing.md).
