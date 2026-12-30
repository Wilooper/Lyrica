# Lyrics API

Fetch lyrics in the compact **v2 lean format** with automatic multi-provider fallback, confidence verification, multi-tier caching (`L1` → `L2` Redis → `L3` disk), and optional Groq LLM translation/romanization.

## Endpoint

```http
GET /lyrics
```

Hidden compatibility aliases (`include_in_schema=False`, identical behavior):

- `GET /lyrics/`
- `GET /v2/lyrics`

## Query Parameters

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `artist` | `string` | **required** | Artist name (max 200 chars; rejects HTML/script tags and `../` / `..\` traversal with `400 invalid_input`) |
| `song` | `string` | **required** | Song title (max 200 chars; same validation) |
| `tier` | `string` | `line` | Sync level: `plain`, `line`, `word`, or `syllable` (case-insensitive). Overrides `timestamps` and `.lyrica.config`. |
| `allow_lower` | `boolean` | `true` | Only literal `false` disables fallback. When `false` and the requested tier is unavailable, returns `404 {"err": "tier_unavailable", "tier": "<actual>"}`. |
| `lite` | `boolean` | `false` | Compact mode: omits `src`, `artist`, `title`, and `dur`. Takes precedence over `fields`. |
| `fields` | `string` | *(all)* | Comma-separated subset of `v`, `src`, `tier`, `artist`, `title`, `dur`, `text`, `lines`, `tr`, `rom`, `tr_text`, `rom_text`. `v` and `tier` are always retained. Unknown fields return `400 bad_fields`. |
| `translate` | `boolean` | `false` | Translate lyrics via Groq LLM (requires `GROQ_API_KEY`; returns `503 ai_unavailable` if unset). |
| `romanize` | `boolean` | `false` | Romanize lyrics via Groq LLM (requires `GROQ_API_KEY`). |
| `lang` | `string` | `en` | Target language validated against `SUPPORTED_LANGUAGES` (e.g. `en`, `es`, `fr`, `hi`/`hindi`, `ja`/`japanese`, `ko`/`korean`). |
| `language` | `string` | *(none)* | Alias of `lang`. |
| `fast` | `boolean` | `false` | Hedged parallel provider queries (lower cold latency, higher quota usage). |
| `duration` | `string` | *(none)* | Expected track length: values `<= 10000` are seconds; values `> 10000` are milliseconds. Invalid/implausible values return `400 bad_duration`. |
| `sequence` | `string` | *(default order)* | Comma-separated provider names or IDs (e.g. `lrclib,lrcmux` or `2,7`). |
| `pass` | `boolean` | `false` | Use **only** providers in `sequence` with no fallback. Unknown-only sequence → `400 bad_sequence`; all matched providers disabled → `503 provider_disabled`. |
| `config` | `boolean` | `false` | Inherit unset options (`tier`, `allow_lower`, `lang`, `translate`, `romanize`, `fast`) from the server's `.lyrica.config`. |
| `timestamps` | `boolean` | *(none)* | Legacy `line` sync flag. Ignored when `tier` is set. *(Legacy `word` and `syllabus` flags were removed.)* |

### Tier Precedence

1. Explicit `tier` query parameter
2. `timestamps` flag (when `tier` is omitted)
3. Server `.lyrica.config` `default_tier` (only when `config=true`)
4. Default: `line`

### Lenient Flag Parsing

Boolean flags (`translate`, `romanize`, `lite`, `fast`, `config`, `pass`, `timestamps`) treat **only literal `true`** (case-insensitive) as truthy. Conversely, `allow_lower` defaults to `true` and **only literal `false`** disables it.

## Response Formats

### Line Sync (`tier=line`)

```bash
curl "http://127.0.0.1:7860/lyrics?artist=Coldplay&song=Yellow&tier=line"
```

```json
{
  "v": 2,
  "src": "better_lyrics",
  "tier": "line",
  "artist": "Coldplay",
  "title": "Yellow",
  "lines": [
    [33642, "Look at the stars"],
    [36381, "Look how they shine for you"]
  ]
}
```

### Plain Text (`tier=plain`)

```json
{
  "v": 2,
  "src": "lrclib",
  "tier": "plain",
  "artist": "Coldplay",
  "title": "Yellow",
  "text": "Look at the stars\nLook how they shine for you"
}
```

### Word & Syllable Sync (`tier=word` / `tier=syllable`)

Each line entry includes word tuples `[start_ms, word, syllables]`. For syllable-level TTML providers (`better_lyrics`, `unison`, `apple_music`), multi-syllable words populate the `syllables` array (single-syllable words keep `[]`).

```bash
curl "http://127.0.0.1:7860/lyrics?artist=Travis+Scott&song=SICKO+MODE&tier=syllable&allow_lower=false"
```

### Conditional Caching (`ETag` / `304`)

Every `200` response includes an `ETag` header. Sending it back via `If-None-Match` returns `304 Not Modified`:

```bash
curl -H 'If-None-Match: "<etag>"' "http://127.0.0.1:7860/lyrics?artist=Coldplay&song=Yellow"
```

## Error Codes

| HTTP | `err` | Meaning |
|------|-------|---------|
| `400` | `missing_artist_or_song` | Blank or missing `artist` or `song` |
| `400` | `invalid_input` | HTML/script tags or `../` / `..\` path traversal detected |
| `400` | `bad_tier` | `tier` not in `plain`, `line`, `word`, `syllable` |
| `400` | `bad_fields` | Unknown entry in `fields` |
| `400` | `bad_language` | Language not in `SUPPORTED_LANGUAGES` |
| `400` | `bad_duration` | Invalid or implausible `duration` |
| `400` | `bad_sequence` | `pass=true` with no recognized providers in `sequence` |
| `404` | `not_found` / `no_match` | Song not found or rejected by confidence verifier |
| `404` | `tier_unavailable` | Requested tier missing and `allow_lower=false` |
| `429` | *(rate limit JSON)* | Exceeded per-IP rate limit (respect `Retry-After`) |
| `503` | `provider_disabled` | `pass=true` pinned only disabled provider(s) |
| `503` | `ai_unavailable` | `translate=true` or `romanize=true` without `GROQ_API_KEY` |
| `503` | `upstream_unavailable` | All attempted providers failed/timed out |
| `504` | `timeout` | Lookup exceeded server timeout |
