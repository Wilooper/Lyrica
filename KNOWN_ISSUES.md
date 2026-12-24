# Known Issues & Deferred Backlog (KNOWN_ISSUES.md)

Tracked P2/P3 defects, environment limitations, and deployment constraints as of `2026-12-20`. No P0/P1 blockers remain open after Phase 4 remediation.

## Deployment Constraints
- **Render `plan: free` ephemeral storage** (`render.yaml`): Render does not support persistent disks on the `free` plan, so `disk:` is commented out. L3 disk cache (`$LYRICA_DATA_DIR/cache_data`) and `provider_index.sqlite` reset on every redeploy/restart unless upgraded to `plan: starter` (with persistent disk) or paired with external Redis (`REDIS_URL`).
- **Untested deployment templates**: `fly.toml`, `railway.toml`, and `render.yaml` are templates and have not been deployed live from this workspace. `vercel.json` routes all traffic to `/run.py` on an ephemeral filesystem.

## Missing Local Optional Dependencies & Tooling
In this local Windows audit environment, the following optional packages/tools are not installed:
- **`selectolax`**: `melon` fetcher (`src/sources/utanet_fetcher.py`) is unavailable at runtime (`No module named 'selectolax'`).
- **`redis`**: L2 distributed cache and Redis-backed provider/index persistence fall back to local memory/disk/SQLite (fails open cleanly).
- **`pytest-asyncio`**: emits `PytestConfigWarning: Unknown config option: asyncio_mode` and skips 2 async integration tests (`Test/lrcmux/test_fetcher_integration.py`, `Test/test_production_upgrades.py`).
- **Static analysis / security CLIs**: `ruff`, `mypy`, `bandit`, `pip-audit`, `gitleaks`, and `pre-commit` are not installed locally (enforced via CI / `scripts/quality.py --strict`).

## Deferred P2 Issues
- **Provider error-handling & tier accuracy**:
  - `src/sources/ytmusic_fetcher.py`: declares `('line', 'plain')` tiers but never parses timed lyrics (always returns `None` for `timed_lyrics`); swallows some JSON/non-200 errors.
  - `src/sources/apple_music_fetcher.py`: creates a fresh `httpx.AsyncClient(transport=AsyncHTTPTransport(retries=3))` per fetch (bypasses shared pooled client & `proxy_policy`, stacking retries on top of `_am_request()`).
  - `src/sources/genius_fetcher.py`: official API and `_public_search` bypass `self.http_get()` and swallow HTTP/transport errors as `[]`; `_try_songs_endpoint()` is dead code.
  - `src/sources/lrclib_fetcher.py`: default `timestamps=True` (inconsistent with `BaseFetcher`); uses raw `AsyncClient` when `proxy` is passed.
  - `src/sources/netease_fetcher.py`, `megalobiz_fetcher.py`, `musixmatch_fetcher.py`: run blocking `syncedlyrics.search()` on default thread pool (`wait_for` cannot cancel stuck threads); swallow `ImportError` as `None`.
  - Swallowed JSON/parse errors as `None`/`[]` in `lrc_red_fetcher.py`, `unison_fetcher.py`, `qqmusic_fetcher.py`, `kuwo_fetcher.py`, `utanet_fetcher.py`.
  - Plaintext fallback dropped when untimed in `qqmusic_fetcher.py` and `vibe_fetcher.py`.
  - `src/sources/utanet_fetcher.py`: unescaped query string (`query.replace(" ", "+")`).
  - Unused `self.timeout` constructor arg in `better_lyrics_fetcher.py`, `kugou_fetcher.py`, `unison_fetcher.py`, `utanet_fetcher.py`.
  - `cost_per_fetch` defaults to `1` on multi-request fetchers (`kuwo`, `utanet`, `ytmusic`, `qqmusic`, `lyricsovh`, `genie`, `petitlyrics`, `vibe`).
- **Event-loop blocking on optional Redis paths**: sync `redis.from_url(...).ping()` in `src/cache.py:271-278` and sync Redis calls in `src/translation_cache.py` / `src/core/negative_cache.py` block the calling thread if invoked from an `async def` handler during a Redis stall.
- **Unbounded-by-bytes auxiliary memory caches**: `_TRANS_MEM_CACHE` (`src/translation_cache.py`) is capped by entry count (`1000`) rather than bytes, and `_NegativeCache` (`src/core/negative_cache.py`) is capped at `5000` entries.
- **Incomplete lifespan shutdown** (`src/asgi.py`): lifespan `finally` cancels `_warmup_task` and closes `provider_index`, but does not drain `_BG_TASKS` (`src/api/lyrics.py`), close `httpx.AsyncClient` pools in `base_fetcher._CLIENTS`, or close `_REDIS_CLIENT`.
- **CSP / frontend cleanup**: `/app` (`templates/index.html:8-9`) references external Google Fonts/FontAwesome blocked by CSP without SRI; `static/script.js:26` hardcodes `API_BASE_URL = 'http://127.0.0.1:9999'`; `/admin/status` uses `'unsafe-inline'` CSP until JS/CSS are moved to `/static/`.
- **Redundant proxy-trust knob**: `src/api/lyrics.py` still checks `TRUST_PROXY` in addition to `_is_trusted_proxy(peer)`. Unify on `TRUSTED_PROXIES`.

## Deferred P3 Issues
- **Dependency pinning**: `requirements.txt` has no lockfile/hashes; 9 of 13 dependencies use unpinned `>=` ranges.
- **Compose Redis auth**: `docker-compose.yml` runs Redis without `--requirepass` (internal bridge network only, no published ports).
- **In-memory rate limiting / lockout**: `src/api/deps.py` and `src/api/admin.py` track state per-worker (multiplies by worker count, resets on restart).
- **Security header & CORS polish**: `src/asgi.py` omits `Strict-Transport-Security` and `Permissions-Policy`; optional CORS `allow_methods` omits `DELETE` (needed only if browser admin calls `DELETE /v2/proxy/remove`).
- **Duration heuristic boundary**: `10000` ms/s heuristic is inconsistent (`src/core/verifier.py:84` vs `src/core/tiers.py:193`); centralize in one shared helper.
- **Minor edge cases**:
  - `src/core/providers.py`: blocking Redis I/O inside `self.lock`; canary probe thread leaks thread-local `httpx` pool; `_trigger_gone_probe` can override admin `disabled` state.
  - `src/metadata_extractor.py`: `get_cover_art` uses full `GET` instead of `HEAD`; transient failures cached for full 1h TTL.
  - `src/api/lyrics.py`: `_swr_refresh` does not re-check `allow_lower_tier` and may overwrite translated views if `has_keys` temporarily drops.
  - Multi-timestamp LRC stripping (`line.split("]", 1)[-1]`) leaves tags in `netease`, `megalobiz`, `musixmatch`; `musixmatch_fetcher.py` mutates global `os.environ`.
  - Thin test coverage on `POST /admin/providers/{name}/{action}`, `GET /admin/doctor`, `GET /admin/index/stats`, `GET /metrics`, full proxy CRUD lifecycle, and `duration=abc` → `400`.
  - 4 retired v1 `/lyrics` skipped tests remain in `Test/test_v2_core.py`.
