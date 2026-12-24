# Setup Guide — Zero-Config to First API Call (`2.0.0b1`)

This hands-on guide walks you from a fresh clone to a verified, configured Lyrica `2.0.0b1` server using the built-in self-hosting CLI (`python -m src.cli`).

---

## Step 1 — Prerequisites

- **Python 3.11+** (recommended; matches the Docker image)
- **Git**
- Optional: **Redis** (only needed for multi-worker or shared caching)
- Optional: **Groq API key(s)** (only needed for `translate=true` / `romanize=true`)

---

## Step 2 — Install Dependencies

```bash
git clone https://github.com/Wilooper/Lyrica.git
cd Lyrica

python -m venv .venv
source .venv/bin/activate      # Windows PowerShell: .venv\Scripts\Activate.ps1

pip install -r requirements.txt
```

> [!TIP]
> Most providers work with **zero API keys**. If `selectolax` is not installed, only the optional `melon` fetcher is skipped automatically at startup — everything else loads normally.

---

## Step 3 — Zero-Config Run

You don't even need a `.env` file to try Lyrica locally:

```bash
python run.py
```

On first start, Lyrica automatically:
1. Creates `$LYRICA_DATA_DIR` (defaults to `./data`).
2. Generates a random `ADMIN_KEY` saved to `./data/admin_key` (mode `0600`).
3. Starts Uvicorn on `http://0.0.0.0:7860` (controlled by `PORT`).

Test it in a second terminal:
```bash
curl -s http://localhost:7860/health | python -m json.tool
```

---

## Step 4 — Initialize Config with `cli init`

When you're ready to customize your instance, run the interactive setup wizard:

```bash
python -m src.cli init
```

(Or pass `--yes` to accept defaults non-interactively.)

It asks for:
- `PORT` (default `7860`)
- `LYRICA_PROFILE` (`low`, `balanced`, or `high`)
- `REDIS_URL` (leave empty for local-only L1 + L3 disk)
- Optional tokens: `GENIUS_TOKEN`, `MUSIXMATCH_TOKEN`, `APPLE_MUSIC_DEVELOPER_TOKEN`

And writes two files:
- **`.env`** (mode `600`) — secrets and infrastructure (including an auto-generated `ADMIN_KEY`; never printed to stdout)
- **`.lyrica.config`** (`config_version = 2`) — user and `[providers]` preferences

Validate your `.lyrica.config` anytime:
```bash
python -m src.cli check
```

---

## Step 5 — Diagnose Your Environment with `cli doctor`

Run the built-in self-diagnostic tool:

```bash
# Offline checks (Python, deps, config, data dir permissions, Redis if set)
python -m src.cli doctor --no-network

# Full check including live provider canary probes
python -m src.cli doctor

# Machine-readable JSON output
python -m src.cli doctor --json
```

Each check prints `[OK  ]`, `[WARN]`, or `[FAIL]` along with a suggested fix if anything needs attention.

---

## Step 6 — Run the Local Benchmark with `cli bench`

Measure your machine's cache and API latency without hammering third-party providers:

```bash
python -m src.cli bench
```

You can also run the bounded local mock benchmark directly:
```bash
python Test/benchmark_p0_mock.py
```

---

## Step 7 — Make Your First API Calls

Start the server (`python run.py`), then try:

```bash
# 1. Check loaded providers and tier codes (S/W/L/P)
curl -s http://localhost:7860/v2/capabilities | python -m json.tool

# 2. Fetch line-synced lyrics (default tier=line)
curl -s "http://localhost:7860/v2/lyrics?artist=The%20Beatles&song=Imagine" | python -m json.tool

# 3. Fetch plain text lyrics (compact)
curl -s "http://localhost:7860/v2/lyrics?artist=The%20Beatles&song=Imagine&tier=plain&lite=true" | python -m json.tool

# 4. Ask for word-synced lyrics, fall back to line if unavailable
curl -s "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow&tier=word&allow_lower=true" | python -m json.tool

# 5. Inherit defaults from .lyrica.config
curl -s "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow&config=true" | python -m json.tool

# 6. Open interactive API docs in your browser
# http://localhost:7860/docs
```

---

## Other Useful CLI Commands

| Command | Purpose |
|---------|---------|
| `python -m src.cli doctor` | Self-diagnostic checks (`--no-network`, `--json`) |
| `python -m src.cli init` | Generate `.env` (mode `600`) and `.lyrica.config` (`--yes`) |
| `python -m src.cli check` | Validate `.lyrica.config` provider names, weights & holds |
| `python -m src.cli export` | Export cache/state archive with SHA-256 `manifest.json` |
| `python -m src.cli import` | Verify checksums and restore an exported archive |
| `python -m src.cli migrate-cache` | Migrate legacy cache records |
| `python -m src.cli bench` | Quick local latency benchmark |

---

## Troubleshooting Quick Hits

| Symptom | Cause | Fix |
|---------|-------|-----|
| `Fetcher 'melon' unavailable` | Optional `selectolax` missing | Safe to ignore, or `pip install selectolax` |
| `Musixmatch / Apple Music skipped` | Token env vars not set | Optional; set `MUSIXMATCH_TOKEN` / `APPLE_MUSIC_DEVELOPER_TOKEN` if you have them |
| `403 Unauthorized` on `/admin/*` | Missing or wrong key | Send `Authorization: Bearer <ADMIN_KEY>` (read from `.env` or `./data/admin_key`) |
| `503 ai_unavailable` | `translate`/`romanize` called with no Groq key | Add `GROQ_API_KEY=...` to `.env` — see [Translation Guide](TRANSLATION_GUIDE.md) |
| `503 busy` | Lookup semaphore saturated | Wait for `Retry-After: 5` or raise `LYRICA_MAX_CONCURRENT_LOOKUPS` |

Next: [USER_GUIDE.md](USER_GUIDE.md) · [WORD_SYNC_GUIDE.md](WORD_SYNC_GUIDE.md) · [TRANSLATION_GUIDE.md](TRANSLATION_GUIDE.md) · [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md)
