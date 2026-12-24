# Installation

Lyrica requires **Python 3.11+**.

## Local Python Setup

```bash
git clone https://github.com/Wilooper/Lyrica.git
cd Lyrica

python -m venv .venv
# Linux / macOS
source .venv/bin/activate
# Windows (PowerShell)
.venv\Scripts\Activate.ps1

pip install -r requirements.txt
```

### Development Dependencies (Optional)

```bash
pip install -r requirements-dev.txt
```

## Key Dependencies

| Package | Purpose | Notes |
|---------|---------|-------|
| `fastapi>=0.115`, `uvicorn[standard]>=0.32` | Async ASGI API server | Runs via `python run.py` or `uvicorn src.asgi:app` |
| `httpx==0.28.1` | Pooled async HTTP client | One `AsyncClient` per event loop (`src/sources/base_fetcher.py`) |
| `orjson>=3.10.0` | Fast JSON serialization | Falls back to stdlib `json` if missing |
| `rapidfuzz>=3.9.0` | Track/artist similarity scoring | Used by `src/core/verifier.py` |
| `python-dotenv==1.2.2` | `.env` loading | Read at startup in `src/config.py` |
| `syncedlyrics==1.0.1` | `netease`, `megalobiz`, `musixmatch` fetchers | Optional; errors classified safely |
| `selectolax>=0.3.21` | HTML parsing for `melon` | If missing, `melon` is skipped cleanly at startup |
| `lxml>=5.0.0` | Hardened XML parsing for `apple_music` | Only needed when `APPLE_MUSIC_DEVELOPER_TOKEN` is set |
| `groq==1.6.0` | Translation & romanization | Active when `GROQ_API_KEY` is configured |
| `redis>=5.0.0`, `hiredis>=2.3.2` | Optional L2 cache & shared provider state | App fails open to L1 + L3 disk if Redis is absent |

## Optional Environment Setup

Copy the example templates if you want to customize settings:

```bash
cp .env.example .env
cp .lyrica.config.example .lyrica.config
```

Or run the interactive wizard:

```bash
python -m src.cli init
```

## Verify Your Installation

```bash
python -m src.cli doctor
```

`doctor` checks Python version, writable `LYRICA_DATA_DIR`, active profile, optional dependencies, Redis connectivity (if configured), and provider availability.

## Docker Installation

No local Python setup required:

```bash
docker compose -f docker-compose.minimal.yml up -d
```

See [Docker Deployment](../deployment/docker.md) for the full Compose setup with optional Redis.
