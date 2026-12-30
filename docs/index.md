# Lyrica Documentation

Welcome to the official documentation for **Lyrica `2.0.0b1`** — an async-native **Python / FastAPI** lyrics aggregation API supporting four sync tiers (`plain`, `line`, `word`, `syllable`), multi-tier caching (`L1` memory LRU → `L2` optional Redis/Upstash → `L3` disk JSON), a SQLite WAL routing index, and optional Groq LLM translation and romanization.

---

## Choose Your Level

| Audience | Start Here | What You'll Learn |
|----------|------------|-------------------|
| **Beginner** | [Learning Path — Level 1](getting-started/learning-path.md#level-1--beginner-never-used-a-lyrics-api-before) · [Quickstart](getting-started/quickstart.md) | Run Lyrica locally, open `/docs`, fetch your first song |
| **Student** | [Learning Path — Level 2](getting-started/learning-path.md#level-2--student-building-apps--projects) · [Lyrics API](api/lyrics.md) | Sync tiers, Python/JS examples, `lite`/`fields`/`ETag`, `.lyrica.config` |
| **Advanced Dev** | [Learning Path — Level 3](getting-started/learning-path.md#level-3--advanced-developer-integrations-ai--distributed-cache) · [Architecture](architecture/overview.md) | Provider `sequence` + `pass`, `duration`, Upstash `rediss://`, Groq AI, TTML syllables |
| **Pro / SRE** | [Learning Path — Level 4](getting-started/learning-path.md#level-4--pro--sre-operator-production-hardening--operations) · [Administration API](api/administration.md) | Production lockdown, Bearer auth, `/health`, `/admin/doctor`, proxies, rate limits |

---

## Quick Links

| Goal | Guide |
|------|-------|
| Complete API reference | [API Overview](api/overview.md) · [Lyrics API](api/lyrics.md) · [Administration](api/administration.md) |
| Configure `.env` or `.lyrica.config` | [Environment Variables](configuration/environment.md) · [User Config](configuration/user-config.md) |
| Self-host with CLI wizard & profiles | [Self-Hosting Guide](getting-started/selfhost.md) |
| Deploy with Docker or cloud platforms | [Docker & Compose](deployment/docker.md) · [Cloud Platforms](deployment/cloud.md) |
| Check provider tiers, IDs, and tokens | [Providers Overview](providers/overview.md) · [Adding a Provider](ADDING_A_PROVIDER.md) |
| Run tests, benchmarks, and quality gates | [Testing & Benchmarking](development/testing.md) |
| Upgrade from earlier versions | [Upgrading to v2](UPGRADING.md) |

---

## Core Design Principles

1. **Async-native request path**: Built on FastAPI + Uvicorn with one pooled `httpx.AsyncClient` per event loop (`src/sources/base_fetcher.py`).
2. **One endpoint per job**: Public `GET`/`HEAD /health`, public `GET /cache`, canonical `GET /lyrics`, and consolidated admin `GET /admin`, `GET/DELETE /admin/cache`, `POST /reload`, `/proxy/*`.
3. **No external database required**: Runs locally with L1 LRU + L3 disk JSON + SQLite WAL routing index (`provider_index.sqlite`). Redis (including Upstash `rediss://`) is optional for distributed L2 caching and shared provider state.
4. **Fail open on storage**: Redis or disk errors are logged and never fail user requests.
5. **Security by default**: Single admin auth method (`Authorization: Bearer <ADMIN_KEY>`), missing headers do not trigger brute-force lockouts, `/docs` is gated behind admin auth in `LYRICA_ENV=production`, proxy mutations require JSON bodies with strict scheme validation, and credentials are redacted in logs.

---

## Live Interactive Docs

When `LYRICA_DOCS=true` (default; requires `Authorization: Bearer <ADMIN_KEY>` when `LYRICA_ENV=production`):

- **Swagger UI**: `http://localhost:7860/docs`
- **ReDoc**: `http://localhost:7860/redoc`
- **OpenAPI JSON**: `http://localhost:7860/openapi.json`
