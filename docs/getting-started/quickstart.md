# Quickstart

Start Lyrica and make your first requests in under two minutes. New to APIs? Read the progressive [Learning Path](learning-path.md).

## 1. Start the Server

On **Linux / macOS**:

```bash
python run.py
```

On **Windows** (recommended single-worker dev server):

```powershell
python -m uvicorn src.asgi:app --host 127.0.0.1 --port 7860 --no-proxy-headers
```

By default, Lyrica listens on **`http://127.0.0.1:7860`** (override with `PORT`).

> **Note:** If `ADMIN_KEY` is unset, Lyrica generates one atomically into `$LYRICA_DATA_DIR/admin_key` (mode `0o600`) without printing it to stdout.

## 2. Check Health & Public Cache Count

```bash
curl http://127.0.0.1:7860/health
curl -I http://127.0.0.1:7860/health
curl http://127.0.0.1:7860/cache
```

## 3. Fetch Lyrics (`GET /lyrics`)

Line-synced lyrics (default `tier=line`):

```bash
curl "http://127.0.0.1:7860/lyrics?artist=Coldplay&song=Yellow"
```

Request syllable-synced lyrics without lower-tier fallback:

```bash
curl "http://127.0.0.1:7860/lyrics?artist=Travis+Scott&song=SICKO+MODE&tier=syllable&allow_lower=false"
```

Request a smaller payload (`lite` or `fields`):

```bash
curl "http://127.0.0.1:7860/lyrics?artist=Coldplay&song=Yellow&lite=true"
curl "http://127.0.0.1:7860/lyrics?artist=Coldplay&song=Yellow&tier=plain&fields=title,artist,text"
```

Prefer specific providers, or pin strictly with `pass=true`:

```bash
curl "http://127.0.0.1:7860/lyrics?artist=Coldplay&song=Yellow&sequence=lrclib,lrcmux&fast=true"
curl "http://127.0.0.1:7860/lyrics?artist=Coldplay&song=Yellow&sequence=better_lyrics&pass=true"
```

## 4. Explore Interactive Docs

Open **`http://127.0.0.1:7860/docs`** (Swagger UI) or **`http://127.0.0.1:7860/redoc`**. In `LYRICA_ENV=production`, these routes require `Authorization: Bearer <ADMIN_KEY>`.

## 5. Run Translation / Romanization (Optional)

Set `GROQ_API_KEY` in `.env` (comma-separated keys supported for rotation), then:

```bash
curl "http://127.0.0.1:7860/lyrics?artist=YOASOBI&song=Idol&translate=true&romanize=true&lang=en"
```

## 6. Run the Built-in Benchmark

```bash
python -m src.cli bench
```

## Next Steps

- [Learning Path](learning-path.md) — Beginner → Student → Advanced → Pro tracks
- [Self-Hosting Guide](selfhost.md) — CLI wizard, backups, cache migration, and diagnostics
- [Environment Variables](../configuration/environment.md) — `.env`, Upstash `rediss://`, and Groq settings
- [Lyrics API Reference](../api/lyrics.md) — complete `/lyrics` specification
