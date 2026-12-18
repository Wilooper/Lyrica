# Quickstart Guide

This guide walks you from zero to your first working lyrics request in under 5 minutes.

---

## 1. Start the Server

Make sure you have Python 3.11+ and dependencies installed (see [Installation](installation.md) if needed).

```bash
# Start the FastAPI server with Uvicorn
uvicorn src.asgi:app --host 0.0.0.0 --port 5002
```

*(You can also run `python run.py` if you prefer the local runner script.)*

Once started, open **`http://127.0.0.1:5002/docs`** in your browser to explore and test every endpoint interactively using Swagger UI.

---

## 2. Check Server Health

Verify the server is alive:

```bash
curl -s http://127.0.0.1:5002/health
```

Expected response:

```json
{
  "status": "healthy",
  "version": "2.0.0b1",
  "service": "Lyrica",
  "mode": "development",
  "uptime_seconds": 4.2,
  "timestamp": "2026-12-15T14:00:00+00:00"
}
```

---

## 3. Check What Providers Are Available

Ask the server which providers and sync tiers are active:

```bash
curl -s http://127.0.0.1:5002/v2/capabilities
```

This tells you which sources are loaded, whether AI translation (`"ai": true/false`) is configured, and which sync tiers (`plain`, `line`, `word`, `syllable`) are supported.

---

## 4. Fetch Plain Lyrics

Request plain text lyrics (`tier=plain`):

```bash
curl -s "http://127.0.0.1:5002/v2/lyrics?artist=Coldplay&song=Yellow&tier=plain"
```

Response:

```json
{
  "v": 2,
  "src": "lrclib",
  "tier": "plain",
  "artist": "Coldplay",
  "title": "Yellow",
  "text": "Look at the stars\nLook how they shine for you..."
}
```

---

## 5. Fetch Synchronized Lyrics (`line` and `word`)

### Line-Level Sync (Default)

Each line in `lines` is a compact `[start_ms, text]` pair:

```bash
curl -s "http://127.0.0.1:5002/v2/lyrics?artist=Coldplay&song=Yellow&tier=line"
```

### Word-Level Sync (Karaoke Mode)

Request per-word timing with `tier=word`:

```bash
curl -s "http://127.0.0.1:5002/v2/lyrics?artist=Coldplay&song=Yellow&tier=word"
```

Each line becomes `[start_ms, text, [[word_start_ms, word_text], ...]]`. If no provider has word-level timing for that song, Lyrica automatically falls back to `line` or `plain` unless you pass `&allow_lower=false`.

---

## 6. Trim the Payload (`lite` and `fields`)

For mobile or bandwidth-constrained clients, you can shrink the JSON response:

```bash
# Drop metadata fields (src, artist, title, dur)
curl -s "http://127.0.0.1:5002/v2/lyrics?artist=Coldplay&song=Yellow&lite=true"

# Keep only specific fields (v and tier are always included)
curl -s "http://127.0.0.1:5002/v2/lyrics?artist=Coldplay&song=Yellow&fields=lines"
```

---

## 7. Translate or Romanize Lyrics

If `GROQ_API_KEY` is configured on the server, you can translate or romanize lyrics into a supported language (e.g. `es`, `fr`, `hi`, `ja`, `ko`):

```bash
curl -s "http://127.0.0.1:5002/v2/lyrics?artist=Coldplay&song=Yellow&translate=true&lang=es"
```

---

## Next Steps

- Learn every parameter in [v2 Lean API](../api/v2.md) and [API Overview](../api/overview.md).
- Explore how Lyrica caches and scales under load in [Architecture Overview](../architecture/overview.md).
