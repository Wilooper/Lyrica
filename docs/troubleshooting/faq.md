# Troubleshooting & FAQ

Start with the built-in diagnostic command:

```bash
python -m src.cli doctor
```

## Common Warnings & Errors

### `Fetcher 'melon' unavailable: No module named 'selectolax'`

`selectolax` is an optional HTML parser used only by the Korean `melon` provider. Install it to enable `melon`:

```bash
pip install selectolax
```

If you don't need `melon`, Lyrica runs normally with the remaining active providers.

### Redis unavailable / `redis` package missing

Redis L2 caching is completely optional. Without `REDIS_URL` or the `redis` package, Lyrica automatically runs with **L1 memory LRU + L3 disk JSON + SQLite WAL routing index**. If Redis goes down after startup, Lyrica logs a warning and fails open with exponential backoff retries (`5s` → `60s`).

### Redis `allkeys-lru` warning

Configure Redis with `--maxmemory-policy volatile-lru` instead of `allkeys-lru`. `allkeys-lru` can evict keys without TTLs (such as provider state/config). See [Docker Deployment](../deployment/docker.md).

### `403 Forbidden` on admin endpoints

- Admin auth is accepted **only** via `Authorization: Bearer <ADMIN_KEY>` or `X-ADMIN-KEY: <ADMIN_KEY>`. Query parameter `?key=` is always rejected.
- If `ADMIN_KEY` was not set in `.env`, read the auto-generated key from `$LYRICA_DATA_DIR/admin_key`.
- Note: on Render `plan: free` without a persistent disk, auto-generated keys reset on restart — set `ADMIN_KEY` explicitly as an env var.

### `429 Too Many Requests` (rate limit or admin lockout)

- Public rate limits and admin brute-force lockouts track client IP (respecting `TRUSTED_PROXIES` and the rightmost untrusted `X-Forwarded-For` hop).
- Admin lockout triggers after repeated failed auth attempts and temporarily returns `429` even for the valid key until the cooldown expires.

### `503 Server busy, too many concurrent lookups`

The per-worker lookup semaphore (`LYRICA_MAX_CONCURRENT_LOOKUPS`, profile default `low=8`, `balanced=30`, `high=80`) is saturated. Cached L1 hits still return immediately; uncached misses shed with `503` and `Retry-After: 5`. Increase `LYRICA_MAX_CONCURRENT_LOOKUPS` if you have RAM/CPU headroom.

### `ai_unavailable` or translation/romanization skipped

- Ensure `GROQ_API_KEY` is set in `.env` (comma-separated keys supported for automatic rotation and cooldowns).
- Verify `lang` / `language` is in `SUPPORTED_LANGUAGES` (invalid languages return `400`).
- If Groq returns HTTP 429, the key manager temporarily cools down the key and rotates to the next one.

### `render.yaml` deploy fails with persistent disk error

Render does not allow persistent disks on `plan: free`. Keep `disk:` commented out on `plan: free` (ephemeral `/data`) or upgrade to `plan: starter` and uncomment it. See [Cloud Deployment](../deployment/cloud.md).

### `Test/test_tier_resolver.py` skips or fails

The test checks `melon` when `selectolax` is available; install `selectolax` or ensure you are on the latest `2.0.0b1` test suite which skips/guards missing optional deps.
