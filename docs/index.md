# Lyrica Documentation

Welcome to the official documentation for **Lyrica `2.0.0b1`** — an async-native **Python / FastAPI** lyrics aggregation API supporting **19 registered providers**, four sync tiers (`plain`, `line`, `word`, `syllable`), multi-tier caching (`L1` memory LRU → `L2` optional Redis → `L3` disk JSON), a SQLite WAL routing index, and optional Groq LLM translation and romanization.

---

## Choose Your Path

| Goal | Start Here |
|------|------------|
| Run Lyrica locally in minutes | [Quickstart](getting-started/quickstart.md) |
| Self-host with CLI wizard & profiles | [Self-Hosting Guide](getting-started/selfhost.md) |
| Call `GET /v2/lyrics` and explore endpoints | [API Overview](api/overview.md) · [Lyrics API](api/lyrics.md) |
| Understand caching, SWRR, and routing | [System Overview](architecture/overview.md) |
| Configure `.env` or `.lyrica.config` | [Environment Variables](configuration/environment.md) · [User Config](configuration/user-config.md) |
| Deploy with Docker or on 512 MB cloud tiers | [Docker & Compose](deployment/docker.md) · [Cloud Platforms](deployment/cloud.md) |
| Upgrade from earlier versions | [Upgrading to v2](UPGRADING.md) |
| Check provider tiers, IDs, and tokens | [Providers Overview](providers/overview.md) |
| Run tests, benchmarks, and quality gates | [Testing & Benchmarking](development/testing.md) |

---

## Core Design Principles

1. **Async-native request path**: Built on FastAPI + Uvicorn with one pooled `httpx.AsyncClient` per event loop (`src/sources/base_fetcher.py`).
2. **No external database required**: Runs locally with L1 LRU + L3 disk JSON + SQLite WAL routing index (`provider_index.sqlite`). Redis is strictly optional for multi-node L2 caching and distributed state.
3. **Fail open on storage**: Redis or disk errors are logged and never fail user requests.
4. **Honest provider routing**: Fetchers return `None` only for clean "not found" results and raise typed `ProviderError` subclasses on HTTP/transport failures so the health state machine stays accurate.
5. **Security by default**: Admin keys use constant-time comparison (`Authorization: Bearer` / `X-ADMIN-KEY`, never `?key=` in URLs), proxy mutations accept JSON bodies only, credentials are redacted in logs via `providers.redact()`, and API responses enforce strict CSP and security headers.

---

## Live Interactive Docs

When `LYRICA_DOCS=true` (the default), a running Lyrica server serves:

- **Swagger UI**: `http://localhost:7860/docs`
- **ReDoc**: `http://localhost:7860/redoc`
- **OpenAPI JSON**: `http://localhost:7860/openapi.json`
- **Web App UI**: `http://localhost:7860/app`
