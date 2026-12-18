# Environment Variables (`.env`)

Lyrica uses environment variables for secrets, infrastructure connections, rate limits, and cache bounds. Supply them in a local `.env` file or via your container/cloud environment.

---

## 1. Security, Rate Limiting & Server Concurrency

| Variable | Default | Description |
|---|---|---|
| `ADMIN_KEY` | — | Secret token required for `/cache/clear`, `/v2/proxy/*`, `/config/*`, and `/admin/*` (via `Authorization: Bearer` or `X-ADMIN-KEY` header). |
| `LYRICA_ENV` | `development` | Set to `production` to hide raw exception details, increase L1 cache capacity (`5000`), and extend L1 TTL (`43200s`). |
| `LYRICA_RATELIMIT_ENABLED` | `true` | Enable or disable the sliding-window rate limiter (`src/api/deps.py`). |
| `LYRICA_RATELIMIT_LIMIT` | `15` | Maximum requests per client within `LYRICA_RATELIMIT_WINDOW` seconds. |
| `LYRICA_RATELIMIT_WINDOW` | `60` | Sliding rate-limit window in seconds. |
| `LYRICA_RATELIMIT_MAX_BUCKETS` | `10000` | Maximum tracked client buckets in memory before stale/oldest buckets are evicted. |
| `TRUSTED_PROXIES` | — | Comma-separated IP addresses or CIDRs (e.g. `127.0.0.1,10.0.0.0/8`) allowed to supply `X-Forwarded-For`. |
| `LYRICA_ADMIN_MAX_FAILURES` | `5` | Failed admin auth attempts before locking out the client IP with `429`. |
| `LYRICA_ADMIN_FAILURE_WINDOW` | `300` | Window in seconds for counting failed admin auth attempts. |
| `LYRICA_ADMIN_LOCKOUT_SECONDS` | `300` | Lockout duration in seconds after exceeding `LYRICA_ADMIN_MAX_FAILURES`. |
| `LYRICA_MAX_CONCURRENT_LOOKUPS` | `30` | Maximum concurrent uncached lyrics lookups before returning `503 busy`. |
| `MAX_TEXT_LENGTH` | `200` | Maximum length for `artist`, `song`, and similar query text fields. |
| `LOG_LEVEL` | `INFO` | Logging level (`DEBUG`, `INFO`, `WARNING`, `ERROR`). |

---

## 2. Provider API Tokens

| Variable | Default | Description |
|---|---|---|
| `GENIUS_TOKEN` | — | Genius client access token (optional; falls back to public search). |
| `APPLE_MUSIC_DEVELOPER_TOKEN` | — | Apple Music Developer JWT token (also accepts `DEVELOPER_TOKEN`). |
| `APPLE_MUSIC_USER_TOKEN` | — | Optional Apple Music user token (also accepts `MUSIC_USER_TOKEN`). |
| `APPLE_STOREFRONT` | `us` | Default Apple Music storefront country code. |
| `APPLE_LYRICS_LANGUAGE` | `en` | Preferred Apple Music lyrics language code. |
| `APPLE_LYRICS_SCRIPT` | `latin` | Preferred Apple Music lyrics script code. |
| `MUSIXMATCH_TOKEN` | — | Musixmatch client token (Lrcmux provides tokenless Musixmatch data). |

---

## 3. Groq LLM (Translation & Romanization)

| Variable | Default | Description |
|---|---|---|
| `GROQ_API_KEY` | — | Groq API key(s), comma-separated for round-robin load balancing. |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Groq model identifier used for translation and romanization. |

---

## 4. Caching & Disk Bounds

| Variable | Default | Description |
|---|---|---|
| `REDIS_URL` | — | Optional Redis URL for L2 distributed cache (`redis://localhost:6379/0`). |
| `CACHE_TTL` | `86400` | Cache TTL in seconds (24h default). |
| `CACHE_DIR` | `cache_data` | Directory for L3 disk JSON cache files. |
| `LYRICA_DISK_MAX_FILES` | `5000` | Max `.json` files in `CACHE_DIR` before oldest files are swept. |
| `LYRICA_DISK_MAX_BYTES` | `268435456` | Max bytes (256 MiB) in `CACHE_DIR` before oldest files are swept. |
| `LYRICA_NEGATIVE_TTL` | `3600` | Seconds to cache confirmed `not_found` responses. |
| `LYRICA_NEGATIVE_MAX` | `5000` | Max in-memory negative-cache entries. |
| `LYRICA_NEGATIVE_DISK_MAX_FILES` | `2000` | Max files in `cache_data/negative_cache/`. |
| `LYRICA_NEGATIVE_DISK_MAX_BYTES` | `16777216` | Max bytes (16 MiB) in `cache_data/negative_cache/`. |
| `LYRICA_TRANS_DISK_MAX_FILES` | `2000` | Max files in `cache_data/translations/`. |
| `LYRICA_TRANS_DISK_MAX_BYTES` | `67108864` | Max bytes (64 MiB) in `cache_data/translations/`. |
| `METADATA_CACHE_TTL` | `3600` | In-memory metadata cache TTL in seconds. |
| `METADATA_CACHE_MAX` | `2000` | Maximum in-memory metadata cache entries. |

---

## 5. Provider Resilience & Upstream Overrides

| Variable | Default | Description |
|---|---|---|
| `LYRICA_BREAKER_THRESHOLD` | `5` | Consecutive failures before a provider circuit breaker opens. |
| `LYRICA_BREAKER_COOLDOWN` | `30` | Seconds before a half-open breaker probe is allowed. |
| `LYRICA_BREAKER_GOOD_PROBES` | `2` | Successful probes required to close a breaker. |
| `LYRICA_PROVIDER_CONCURRENCY` | `8` | Max in-flight calls per provider per event loop. |
| `LYRICA_DISABLED_PROVIDERS` | — | Comma-separated provider names to disable. |
| `LYRICA_PROVIDER_<NAME>_RPM` | per-provider | Override requests-per-minute quota for a specific provider. |
| `PROXY_URL` | — | Comma-separated HTTP/HTTPS/SOCKS5 proxies for the round-robin pool. |
| `LRCLIB_API_URL` | `https://lrclib.net/api/get` | Override LRCLIB endpoint URL. |
| `LRCMUX_API_URL` | `https://api.lrcmux.dev` | Override Lrcmux base URL. |
| `MUSICBRAINZ_API_URL` | `https://musicbrainz.org/ws/2/recording/` | Override MusicBrainz suggestion endpoint URL. |
| `JIOSAAVN_API_URL` | `https://saavnapi-nine.vercel.app` | Override JioSaavn helper API base URL. |
