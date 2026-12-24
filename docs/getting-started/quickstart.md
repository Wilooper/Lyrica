# Quickstart

Start Lyrica and make your first requests in under two minutes.

## 1. Start the Server

```bash
python run.py
```

By default, Lyrica listens on **`http://localhost:7860`** (override with `PORT`).

You can also invoke Uvicorn directly:

```bash
uvicorn src.asgi:app --host 0.0.0.0 --port 7860
```

> **Note:** On first boot with `ADMIN_KEY` unset, Lyrica generates one atomically into `$LYRICA_DATA_DIR/admin_key` (mode `0o600`) without printing the secret value to stdout.

## 2. Check Health

```bash
curl http://localhost:7860/health
curl http://localhost:7860/v2/health
```

## 3. Fetch Lyrics (`GET /v2/lyrics`)

Line-synced lyrics (default `tier=line`):

```bash
curl "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow"
```

Request word-synced lyrics, disallowing lower-tier fallback:

```bash
curl "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow&tier=word&allow_lower=false"
```

Request plain lyrics with a minimal field subset:

```bash
curl "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow&tier=plain&fields=lyrics,source,tier"
```

Prefer specific providers and enable hedged fast mode:

```bash
curl "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow&sequence=lrclib,lrcmux&fast=true"
```

## 4. Explore Capabilities & Interactive Docs

```bash
curl http://localhost:7860/v2/capabilities
```

Open **`http://localhost:7860/docs`** (Swagger UI) or **`http://localhost:7860/redoc`** in your browser (disable with `LYRICA_DOCS=false`).

## 5. Run Translation / Romanization (Optional)

Set `GROQ_API_KEY` in `.env` (comma-separated keys supported for rotation), then:

```bash
curl "http://localhost:7860/v2/lyrics?artist=YOASOBI&song=Idol&translate=true&romanize=true&lang=en"
```

## 6. Run the Built-in Benchmark

```bash
python -m src.cli bench
```

This runs a bounded local synthetic benchmark and recommends a `LYRICA_PROFILE` (`low`, `balanced`, or `high`).

## Next Steps

- [Self-Hosting Guide](selfhost.md) — CLI wizard, backups, cache migration, and diagnostics
- [Environment Variables](../configuration/environment.md) — all runtime settings
- [API Reference](../api/lyrics.md) — complete `/v2/lyrics` parameter specification
