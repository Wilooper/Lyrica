# Upgrading from Lyrica v1 to v2-beta

This guide summarizes the breaking changes, deprecations, new environment variables, and deployment updates when migrating from Lyrica v1 to v2-beta (`2.0.0b1`).

## Summary of Breaking Changes

| Area | v1 | v2-beta |
|------|----|---------|
| Default port | `5000` (Flask) | `7860` (FastAPI + Uvicorn ASGI) |
| Lyrics endpoints | `/lyrics/` (v1 JSON format) | `/lyrics/` (v2 format, not v1) and `/v2/lyrics` (compact v2 format) |
| Removed providers | `netease`, `megalobiz`, `musixmatch` active | Removed / deprecated in default v2 routing |
| Removed endpoints | `/suggestion`, `/api/jiosaavn/*` | Removed |
| Removed query params | `?key=`, `?proxy=` | Removed for security (use `Authorization: Bearer` / `X-ADMIN-KEY` and `PROXY_URL`) |
| Healthcheck in Docker | `curl`-based override in compose | Inherits `Dockerfile` stdlib Python `HEALTHCHECK` (no `curl` in slim image) |

## Endpoints

- **`/v2/lyrics`** — New compact response format with `tier` (`plain`, `line`, `word`, `syllable`), `allow_lower`, `lite`, `fields`, `sequence`, `duration`, `fast`, `translate`, `romanize`, and `lang`.
- **`/lyrics/`** (and `/lyrics`) — Returns the **v2 format** (the same compact format as `/v2/lyrics`), not the v1 JSON format. Update clients that still parse the old v1 shape.
- **`word=true` and `syllabus=true`** — These legacy query flags are now ignored on `/lyrics` (and its aliases). Use `tier=word` / `tier=syllable` instead.
- **Removed endpoints** — `/suggestion` and `/api/jiosaavn/*` have been removed.

## Providers

- **Removed providers** — `netease`, `megalobiz`, and `musixmatch` are no longer part of the active v2 provider lineup.
- **Better Lyrics** — Uncached queries now support/require `BETTER_LYRICS_API_KEY`.
- **Apple Music** — Both `APPLE_MUSIC_USER_TOKEN` and `MUSIC_USER_TOKEN` are accepted in `src/config.py` (`APPLE_MUSIC_USER_TOKEN` takes precedence when both are set).

## Security & Networking

- **No `?key=` or `?proxy=` query parameters** — Admin authentication uses `Authorization: Bearer <token>` or `X-ADMIN-KEY`. Outbound proxying is configured server-side via `PROXY_URL`.
- **`TRUSTED_PROXIES`** — Comma-separated IP/CIDR allowlist of reverse proxies trusted to forward client IP headers (`X-Forwarded-For`, `cf-ipcountry`) when `TRUST_PROXY=1`.
- **CORS (`CORS_ORIGINS` / `LYRICA_CORS_ORIGINS`)** — Both environment variables are read (`LYRICA_CORS_ORIGINS` takes precedence over `CORS_ORIGINS`). Set explicit comma-separated origins in production.
- **Rate limiting (`LYRICA_RATELIMIT_LIMIT`)** — Defaults to `60` requests/minute when `LYRICA_ENV=production` (and `15` otherwise). Override with `LYRICA_RATELIMIT_LIMIT`.

## Performance, Profiles & Caching

- **Memory profile (`LYRICA_PROFILE=low`)** — Use `LYRICA_PROFILE=low` on memory-constrained hosts such as 512 MB Render free/starter instances (with `WEB_CONCURRENCY=1` and `MALLOC_ARENA_MAX=2`).
- **Redis L2 caching** — Set `REDIS_URL` (e.g., `redis://localhost:6379/0`) to enable distributed L2 caching across workers and containers. In `docker-compose.yml`, start the optional Redis service with:

```bash
docker compose --profile redis up -d
```

- **Optional `.lyrica.config` mount** — `docker-compose.yml` includes a commented-out read-only bind mount (`./.lyrica.config:/app/.lyrica.config:ro`) so `docker compose up` succeeds even when `.lyrica.config` does not exist on the host.

## Upgrade Checklist

1. Update reverse proxies, load balancers, and health checks to target port **`7860`**.
2. Migrate clients to the v2 response format: both `/v2/lyrics` and `/lyrics/` return v2 (not v1). Replace `word=true` / `syllabus=true` with `tier=word` / `tier=syllable`.
3. Remove references to `/suggestion`, `/api/jiosaavn/*`, `?key=`, and `?proxy=`.
4. Remove `netease`, `megalobiz`, and `musixmatch` from any custom `sequence` values or client configs.
5. Configure `TRUST_PROXY=1` and `TRUSTED_PROXIES` when running behind nginx, Caddy, or Cloudflare.
6. Set `LYRICA_CORS_ORIGINS` (or `CORS_ORIGINS`) to your allowed frontend origins.
7. Set `LYRICA_RATELIMIT_LIMIT` if the production default of `60`/min does not match your traffic profile.
8. Set `LYRICA_PROFILE=low` on 512 MB deployments (e.g., Render).
9. Set `BETTER_LYRICS_API_KEY` if you rely on uncached Better Lyrics lookups.
10. Optionally configure `REDIS_URL` for Redis L2 distributed caching.
