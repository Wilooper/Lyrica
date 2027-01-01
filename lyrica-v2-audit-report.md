# Lyrica v2 (2.0.0b1) audit tracker

## System map

Request path: `GET /lyrics` (also `/lyrics/`, `/v2/lyrics`)

1. `asgi.py`: blocks `?key` / `?proxy`, adds security headers and CORS.
2. `api/deps.py`: rate limit (Redis, else in-memory per worker).
3. `api/lyrics.py`: parses options, checks the view cache (stale entries refresh in the background), limits concurrent lookups.
4. `lyrics_core.py`: raw cache, negative cache, singleflight.
5. `fetch_controller.py`: routing index, then tier phases (syllable → word → line → plain) with hedged requests.
6. `core/providers.py`: quota, circuit breaker, ranking. `sources/*`: upstream fetchers.
7. `core/verifier.py` rejects wrong songs; `core/tiers.py` builds the compact v2 response.

Storage: L1 memory, L2 Redis (optional), L3 disk JSON, SQLite routing index.

Tests on `v2-refactor` at `7ecbc71`: 526 passed, 4 failed, 12 skipped (zip baseline: 529 / 1 / 12).

Recheck of `7ecbc71`: B01 to B04 and B06 reproduce as before; B07 to B11 are unchanged in code or docs.

## Task board

| ID | Task | Status |
|----|------|--------|
| T1 | System map and test baseline | Done |
| T2 | Lyrics route and lyrics core | First pass done |
| T3 | Fetch controller and routing index | First pass done |
| T4 | Cache layers, negative cache, singleflight | First pass done |
| T5 | Provider breaker and quota (`core/providers.py`, `provider_store.py`) | Partial |
| T6 | Each provider fetcher, one by one | Only 404 handling and LRCLIB checked |
| T7 | Validator and verifier accuracy | Verifier read; `validator.py` pending |
| T8 | Admin, proxy manager, security | Auth only |
| T9 | Translation, Groq, metadata, trending | Pending |
| T10 | Deployment (Docker, Render, workflows) | Partial |
| T11 | Tests, docs, OpenAPI | Pending |

## Bugs

"Reproduced" means I triggered it locally with mocked providers. "Code read" still needs a test.

| ID | Sev | Bug | Where | Evidence | Status |
|----|-----|-----|-------|----------|--------|
| B01 | P1 | `render.yaml` sets `TRUST_PROXY=1` but no `TRUSTED_PROXIES`, so users behind one proxy address share one rate limit (and admin lockout) | `api/deps.py`, `render.yaml` | Reproduced (limit set to 5: users 6 and 7 got 429) | Open |
| B02 | P1 | A missing song returns 404 once, then 503: the routing index skips every provider, leaving nothing to report | `fetch_controller.py` | Reproduced | Open |
| B03 | P1 | Concurrent requests for a missing song: followers get 503 instead of 404 when the miss is not negative-cached | `lyrics_core.py` | Reproduced with `sequence` | Open |
| B04 | P2 | `/health` reports `unhealthy` when the LRU cache is full, which is normal for an LRU | `api/meta.py` | Reproduced | Open |
| B05 | P3 | Bearer only is now stated in the code and some docs, but other docs still promise `X-ADMIN-KEY` | `UPGRADING.md`, `docs/UPGRADING.md`, `faq.md`, `selfhost.md`, `contributing.md` | Reproduced (403) | Partly fixed |
| B06 | P2 | LRCLIB's retry never runs: errors are raised before the retry branch | `sources/lrclib_fetcher.py` | Reproduced | Open |
| B07 | P2 | Singleflight key ignores `pass` and duration, so a follower can get another request's outcome | `lyrics_core.py` | Code read | Open |
| B08 | P2 | `UPGRADING.md` says `/lyrics/` keeps the v1 format, but it returns the v2 format | `UPGRADING.md`, `api/lyrics.py` | Code read | Open |
| B09 | P3 | `_trigger_background_upgrade` is never called (dead code) | `lyrics_core.py` | Search | Open |
| B10 | P3 | `/health` field `ai` is always `true` | `api/meta.py` | Code read | Open |
| B11 | P3 | One test depends on whether `GENIUS_TOKEN` is set | `Test/test_tier_resolver.py` | Test run (cause inferred) | Open |
| B12 | P2 | New: `/health` calls `cache_stats()` on the event loop, which now scans Redis lyrics keys (cached 10 s), so a large or remote Redis can stall all requests | `cache.py`, `api/meta.py` | Code read | Open |
| B13 | P2 | New: 3 tests fail because the rate limiter now reads `request.url`, which their fake requests lack | `api/deps.py`, 2 test files | Test run | Open |
| B14 | P3 | New: removed `word=true` / `syllabus=true` are silently ignored, so old clients get line sync with no error | `api/lyrics.py` | Code read | Open |
| B15 | P2 | `/app` web page calls `http://127.0.0.1:9999`, so it can't work on a deployed server | `static/script.js:26` | Code read | Open |

## Cleanup list (commit `7ecbc71`)

| ID | What | Action | Before deleting |
|----|------|--------|-----------------|
| C1 | `src/providers`, `src/manager`, `src/matching`, `src/service`: about 3,400 of 20,100 lines, never loaded by the app (checked at runtime) | Delete, or finish the migration | Remove or rewrite the 3 test files that import them |
| C2 | Legacy routes: `/lyrics/`, `/v2/lyrics` aliases; `/api/jiosaavn/*` 410 stubs; `timestamps` flag | Delete once clients use `/lyrics` | Keep `/v2/lyrics` if v2 apps already call it |
| C3 | Unused functions: `_trigger_background_upgrade`, `_get_raw_lyrics`, `_run_ai_lines`, `normalize_sequence`, async wrappers in `provider_store.py` | Delete | Search tests first |
| C4 | Old cache helpers `make_cache_key`, `load_from_cache`, `save_to_cache` | Delete | 4 test files use them |
| C5 | `parity_stubs.py`, `Test/Test_result.jpg`, `Test/lyrica_debug_report.html`, benchmark result JSON files, `.agents/` | Delete from the repo | Check nothing in CI reads them |
| C6 | Stale text: `home.py` (netease, `word`/`syllabus`), `sources/__init__.py` (musixmatch), `UPGRADING.md` (two copies) | Rewrite | None |
| C7 | `/app`, `templates/`, `static/` | Delete or fix B15 | Your choice whether you want a web page |

## Suggested fixes

- **B01:** log `request.client.host` and `X-Forwarded-For` on the v2 Render service, then set `TRUSTED_PROXIES` to match. If more than one proxy hop is public, check which IP gets picked.
- **B02:** when the index skips providers, count them as `not_found`, or set the outcome to `not_found` if all were skipped that way.
- **B03 / B07:** have the leader share its result and outcome with followers, and put `pass` and duration in the flight key.
- **B04:** remove the L1 fullness check from health.
- **B05:** remove `X-ADMIN-KEY` from the remaining docs.
- **B12:** call it with `await asyncio.to_thread(...)` in `health()`.
- **B13:** add `url` to the fake requests in the tests.
- **B14:** return 400 for the removed flags, or list it in the upgrade guide.
- **B06:** catch timeout, connect and 5xx errors inside the retry loop.

## Migration note

If v1 and v2 use the same Redis, give v2 a separate one. v2 uses the `lyrica:*` prefixes and its cache clear deletes by prefix, so it could wipe v1 entries if v1 uses the same names (v1 code was not in the zip).
