# Lyrica

[![Version](https://img.shields.io/badge/version-2.0.0b1-6d28d9.svg)](src/__init__.py)
[![Python](https://img.shields.io/badge/python-3.11%2B-blue.svg)](pyproject.toml)
[![Framework](https://img.shields.io/badge/framework-FastAPI-009688.svg)](src/asgi.py)
[![License](https://img.shields.io/badge/license-MIT-green.svg)](LICENSE)

Lyrica is a high-performance **Python / FastAPI REST API** (`2.0.0b1`) that aggregates song lyrics from **19 registered providers** with multi-tier caching (`L1` memory LRU → `L2` optional Redis → `L3` disk JSON), a SQLite WAL provider routing index, Smooth Weighted Round-Robin (SWRR) load balancing with a health state machine, confidence verification, and optional real-time Groq LLM translation and romanization.

---

## Key Features

- **Async-Native FastAPI + Uvicorn** (`src/asgi.py`, `run.py`): Pooled `httpx.AsyncClient` per event loop, `orjson` serialization, optional `uvloop` + `httptools`, and hardware-aware runtime profiles (`low`, `balanced`, `high`).
- **Four Sync Tiers**: `plain` < `line` < `word` < `syllable` with read-time `derive_view()` projection and strict `allow_lower=false` enforcement.
- **Multi-Tier Caching (`CACHE_VERSION = "v8"`)**: Identity-only raw keys, render-only view keys, byte-bounded L1 LRU, optional Redis L2 with CAS writes, periodic disk sweeps, stale-while-revalidate (SWR), singleflight stampede coalescing, and short-TTL negative caching.
- **Smart Provider Routing**: SWRR load balancing (`src/core/providers.py`), script/region multipliers, SQLite WAL routing index (`src/core/provider_index.py`), health state machine (`healthy` → `degraded` → `suspect` → `held` → `probing` → `disabled`), and hedged `fast=true` mode.
- **AI Translation & Romanization**: Optional Groq LLM integration (`src/groq_processor.py`) with API key rotation/cooldowns, strict `SUPPORTED_LANGUAGES` allowlist, and prompt-delimiter framing.
- **Self-Hosting Ready**: Zero external database required (no Postgres/Supabase), built-in CLI (`python -m src.cli`), Docker & Compose templates, and single-worker 512 MB RAM support.

---

## Architecture

```mermaid
flowchart LR
    C["Client"] --> MW["Middleware (Request ID, CSP, Rate Limit)"]
    MW --> API["GET /v2/lyrics"]
    API --> VC{"View Cache (L1/L2/L3)"}
    VC -- HIT --> RESP["JSON / 304 ETag"]
    VC -- MISS --> SF["Singleflight Coalescer"]
    SF --> RC{"Raw Cache + Negative Cache"}
    RC -- HIT --> DV["derive_view() + Groq (opt)"]
    RC -- MISS --> IDX["SQLite WAL Routing Index"]
    IDX --> SWRR["SWRR Rank + Health State Machine"]
    SWRR --> PROV["19 Lyric Providers (httpx async)"]
    PROV --> VER["Confidence & Duration Verifier"]
    VER --> SAVE["Save Raw (L1/L2/L3) + Index"]
    SAVE --> DV
    DV --> RESP
```

See [Architecture Overview](docs/architecture/overview.md), [Multi-Tier Caching](docs/architecture/caching.md), and [Fallback & Routing](docs/architecture/fallback.md).

---

## Quick Example

```bash
curl "http://localhost:7860/v2/lyrics?artist=Daft+Punk&song=Instant+Crush&tier=word&lite=true"
```

```json
{
  "v": 2,
  "ok": true,
  "source": "lrclib",
  "tier": "line",
  "artist": "Daft Punk",
  "title": "Instant Crush",
  "duration_ms": 337000,
  "lines": [
    [10240, "I didn't want to be the one to forget"],
    [14180, "I thought of everything I'd never regret"]
  ]
}
```

> Key query parameters on `GET /v2/lyrics` (aliases: `/lyrics`, `/lyrics/`): `artist`, `song`, `tier` (`plain|line|word|syllable`), `allow_lower`, `lite`, `fields`, `sequence`, `duration`, `fast`, `translate`, `romanize`, `lang`, `config`. See the [Lyrics API Reference](docs/api/lyrics.md).

---

## Registered Providers (`_SOURCE_BY_ID`)

Numeric IDs are a stable API contract for `&sequence=<id>` and are never renumbered.

| ID | Name | Tiers | Notes |
|----|------|-------|-------|
| 1 | `genius` | P | Optional `GENIUS_TOKEN` |
| 2 | `lrclib` | WLP | Free, `not_found_is_404=True`, `fetch_by_id` |
| 4 | `netease` | LP | Via `syncedlyrics` |
| 5 | `megalobiz` | LP | Via `syncedlyrics` |
| 6 | `musixmatch` | LP | Token-gated (`MUSIXMATCH_TOKEN`) |
| 7 | `lrcmux` | WLP | Free (`api.lrcmux.dev`), `not_found_is_404=True` |
| 8 | `apple_music` | SWL | Token-gated (`APPLE_MUSIC_DEVELOPER_TOKEN`) |
| 9 | `kugou` | WLP | Chinese KRC word sync |
| 10 | `melon` | P | Korean (`utanet_fetcher.py`, requires `selectolax`) |
| 11 | `better_lyrics` | WLP | Community TTML, `not_found_is_404=True` |
| 12 | `lrc_red` | WLP | Word/line/plain, `not_found_is_404=True` |
| 14 | `ytmusic` | LP | YouTube Music youtubei JSON API |
| 15 | `qqmusic` | LP | Chinese |
| 16 | `kuwo` | LP | Chinese |
| 17 | `petitlyrics` | P | Japanese |
| 18 | `vibe` | LP | Korean |
| 19 | `lyricsovh` | P | Plain, `not_found_is_404=True` |
| 20 | `genie` | P | Korean |
| 21 | `unison` | WLP | Community TTML, `not_found_is_404=True`, `fetch_by_id` |

Tiers: **S** = syllable, **W** = word, **L** = line, **P** = plain. See [Providers Overview](docs/providers/overview.md).

---

## Self-Hosting Quick Start

### 1. Local Python (3.11+)

```bash
pip install -r requirements.txt
python -m src.cli init      # Interactive setup (.env & .lyrica.config)
python -m src.cli doctor    # Verify runtime, cache, deps, and config
python run.py               # Starts Uvicorn on http://0.0.0.0:7860
```

### 2. Docker Compose

```bash
# Single-container (L1 + L3 disk + SQLite WAL index)
docker compose -f docker-compose.minimal.yml up -d

# Full stack with optional Redis L2 cache
docker compose --profile redis up -d
```

See [Getting Started](docs/getting-started/selfhost.md), [Docker Deployment](docs/deployment/docker.md), and [Cloud Platforms](docs/deployment/cloud.md) (including 512 MB Render notes).

---

## CLI Tools (`python -m src.cli`)

| Command | Purpose |
|---------|---------|
| `doctor` | Run self-diagnostic checks on deps, config, cache, and SQLite index |
| `init` | Interactive setup wizard (generates `.env` and `ADMIN_KEY` without echoing secrets) |
| `check` | Validate `.lyrica.config` |
| `export` / `import` | Backup/restore state & config archive with SHA-256 manifest verification |
| `migrate-cache` | Rebuild disk cache keys for the current `CACHE_VERSION` |
| `bench` | Run local synthetic benchmark and recommend a runtime profile |

---

## Quality Gate & Testing

```bash
python scripts/quality.py           # Cross-platform check (skips missing optional CLIs)
python scripts/quality.py --strict  # CI mode (missing optional CLIs fail)
python -m pytest Test/ -q           # Run pytest unit & integration suite
python scripts/verify_docs.py       # Validate markdown links, images, and code fences
```

Optional CI-enforced tools configured in `.github/workflows/ci.yml` and `.pre-commit-config.yaml`: `ruff`, `mypy`, `bandit`, `pip-audit`, and `gitleaks`. See [Testing & Benchmarking](docs/development/testing.md).

---

## Documentation & Guides

- **Reference Docs (`docs/`)**: [Index](docs/index.md) · [API Reference](docs/api/overview.md) · [Architecture](docs/architecture/overview.md) · [Providers](docs/providers/overview.md) · [Configuration](docs/configuration/environment.md) · [Upgrading to v2](docs/UPGRADING.md)
- **Step-by-Step Guides (`guide/`)**: [User Guide](guide/USER_GUIDE.md) · [Setup Guide](guide/SETUP_GUIDE.md) · [Word Sync Guide](guide/WORD_SYNC_GUIDE.md) · [Translation Guide](guide/TRANSLATION_GUIDE.md) · [Deployment Guide](guide/DEPLOYMENT_GUIDE.md)
- **Project Notes**: [DECISIONS.md](DECISIONS.md) · [KNOWN_ISSUES.md](KNOWN_ISSUES.md) · [SECURITY_AUDIT.md](SECURITY_AUDIT.md) · [CHANGELOG.md](CHANGELOG.md)

## License

MIT — see [LICENSE](LICENSE).
