# Lyrics API

Fetch lyrics in the compact **v2 lean format** with automatic multi-provider fallback, confidence verification, multi-tier caching, and optional Groq LLM translation/romanization.

## Endpoint

```http
GET /v2/lyrics
```

Legacy aliases (hidden from OpenAPI `/docs`, identical behavior):

- `GET /lyrics`
- `GET /lyrics/`

## Query Parameters

| Parameter | Type | Default | Description |
|-----------|------|---------|-------------|
| `artist` | `string` | **required** | Artist name (sanitized; max length enforced by `_MAX_TEXT_LEN`) |
| `song` | `string` | **required** | Song title (sanitized; max length enforced by `_MAX_TEXT_LEN`) |
| `tier` | `string` | `line` | Desired sync level: `plain`, `line`, `word`, or `syllable` (case-insensitive). Overrides legacy v1 flags and `.lyrica.config` defaults. |
| `allow_lower` | `boolean` | `true` | Only the literal `false` disables fallback. When `true`, returns the best lower tier available if the requested tier is missing. When `false`, returns `404 {"err": "tier_unavailable", "tier": "<actual>"}`. |
| `lite` | `boolean` | `false` | Compact mode: omits `src`, `artist`, `title`, and `dur` from the response. |
| `fields` | `string` | *(all)* | Comma-separated projection of `VALID_LEAN_FIELDS` (`v`, `src`, `tier`, `artist`, `title`, `dur`, `text`, `lines`, `tr`, `rom`, `tr_text`, `rom_text`). `v` and `tier` are always retained. Unknown fields return `400`. |
| `translate` | `boolean` | `false` | Translate lyrics via Groq LLM (requires `GROQ_API_KEY`). Only literal `true` is truthy. |
| `romanize` | `boolean` | `false` | Romanize lyrics via Groq LLM (requires `GROQ_API_KEY`). Only literal `true` is truthy. |
| `lang` | `string` | `en` | Target language for translate/romanize (validated against `SUPPORTED_LANGUAGES`, e.g. `en`, `es`, `fr`, `hi`/`hindi`, `ja`/`japanese`, `ko`/`korean`). |
| `language` | `string` | *(none)* | Alias of `lang`. |
| `fast` | `boolean` | `false` | Hedged parallel provider queries for lower latency at higher quota cost. |
| `duration` | `string` | *(none)* | Expected track duration in seconds (parsed via `parse_duration_ms`). Rejects wrong recordings/versions outside tolerance. Invalid values return `400 {"err": "bad_duration"}`. |
| `sequence` | `string` | *(default order)* | Comma-separated provider names or pinned IDs (e.g. `lrclib,netease` or `2,4`). Canonicalized, deduplicated, unknown tokens dropped, capped at 6 providers. |
| `config` | `boolean` | `false` | When `true`, inherit unset options (`tier`, `lang`, `translate`, `romanize`, `fast`) from the server's `.lyrica.config`. |
| `timestamps` | `boolean` | *(none)* | Legacy v1 flag for `line` sync. Ignored when `tier` is set. |
| `word` | `boolean` | *(none)* | Legacy v1 flag for `word` sync (implies `timestamps`). Ignored when `tier` is set. |
| `syllabus` | `boolean` | *(none)* | Legacy v1 flag for `syllable` sync (implies `timestamps`). Ignored when `tier` is set. |

### Tier Precedence

1. Explicit `tier` query parameter
2. Legacy v1 flags (`timestamps`, `word`, `syllabus`)
3. Server `.lyrica.config` defaults (only when `config=true`)
4. Default: `line`

### Lenient Flag Parsing

Boolean flags (`translate`, `romanize`, `lite`, `fast`, `config`, `timestamps`, `word`, `syllabus`) treat **only the literal `true`** (case-insensitive) as truthy — junk values like `translate=yes` normalize to `false` instead of returning `422`. Conversely, `allow_lower` defaults to `true` and **only the literal `false`** disables it.

## Examples

### Basic Request (Line Sync)

```bash
curl "http://localhost:7860/v2/lyrics?artist=The+Beatles&song=Imagine&tier=line"
```

```json
{
  "v": 2,
  "src": "lrclib",
  "tier": "line",
  "artist": "The Beatles",
  "title": "Imagine",
  "dur": 187000,
  "lines": [
    [13500, "Imagine there's no heaven"],
    [19200, "It's easy if you try"]
  ]
}
```

### Plain Tier

```bash
curl "http://localhost:7860/v2/lyrics?artist=The+Beatles&song=Imagine&tier=plain"
```

```json
{
  "v": 2,
  "src": "genius",
  "tier": "plain",
  "artist": "The Beatles",
  "title": "Imagine",
  "text": "Imagine there's no heaven\nIt's easy if you try"
}
```

### Word Tier

Each line entry appends `[[word_start_ms, word_text], ...]`:

```json
{
  "v": 2,
  "src": "lrcmux",
  "tier": "word",
  "artist": "Example Artist",
  "title": "Example Song",
  "dur": 210000,
  "lines": [
    [
      12000,
      "Hello world",
      [
        [12000, "Hello"],
        [12650, "world"]
      ]
    ]
  ]
}
```

### Syllable Tier

Each word entry appends `[[syllable_start_ms, syllable_text], ...]`:

```json
{
  "v": 2,
  "src": "apple_music",
  "tier": "syllable",
  "artist": "Example Artist",
  "title": "Example Song",
  "dur": 210000,
  "lines": [
    [
      12000,
      "Hello",
      [
        [
          12000,
          "Hello",
          [
            [12000, "Hel"],
            [12300, "lo"]
          ]
        ]
      ]
    ]
  ]
}
```

### Translation & Romanization (`lite` + `fields`)

```bash
curl "http://localhost:7860/v2/lyrics?artist=BTS&song=Dynamite&tier=line&translate=true&romanize=true&lang=en&lite=true"
```

```json
{
  "v": 2,
  "tier": "line",
  "lines": [[12000, "Cos ah-ah, I'm in the stars tonight"]],
  "tr": ["Because ah-ah, I am in the stars tonight"],
  "rom": ["Kos a-a, aim in deo seutajeu tunait"]
}
```

## Caching & Conditional Requests (`304 Not Modified`)

Every successful response includes:

```http
ETag: "9f86d081884c7d659a2feaa0c55ad015"
X-Cache: HIT
X-Cache-Tier: line
Cache-Control: public, max-age=3600
```

- `X-Cache: MISS` — fetched from upstream providers.
- `X-Cache: HIT` — served from view cache (L1 memory / L2 Redis / L3 disk).
- `X-Cache: STALE` — served immediately while a background SWR refresh runs.

Send `If-None-Match` with the `ETag` value to receive `304 Not Modified` with an empty body:

```bash
curl -H 'If-None-Match: "9f86d081884c7d659a2feaa0c55ad015"' \
  "http://localhost:7860/v2/lyrics?artist=The+Beatles&song=Imagine"
```

On cache hits, `allow_lower=false` is still enforced at read time: if the cached view's tier is lower than requested, Lyrica returns `404 {"err": "tier_unavailable", "tier": "<cached_tier>"}`.

## Error Responses

| Status | Body | Cause |
|--------|------|-------|
| `400` | `{"err": "missing_artist_or_song"}` | Missing or blank `artist` / `song` |
| `400` | `{"status": "error", "error": {"message": "artist and song must each be at most ... characters", "timestamp": "..."}}` | Oversized `artist` or `song` |
| `400` | `{"err": "bad_tier", "allowed": ["plain", "line", "word", "syllable"]}` | Invalid `tier` value |
| `400` | `{"err": "bad_fields", "allowed": [...]}` | Unknown field in `fields` |
| `400` | `{"err": "bad_language", "allowed": [...]}` | Language not in `SUPPORTED_LANGUAGES` |
| `400` | `{"err": "bad_duration"}` | Unparseable `duration` value |
| `404` | `{"err": "not_found"}` | No provider had lyrics for the song |
| `404` | `{"err": "no_match"}` | Candidates were rejected by confidence/duration verification |
| `404` | `{"err": "tier_unavailable", "tier": "<actual>"}` | Lower tier exists, but `allow_lower=false` was set |
| `429` | `{"detail": {"message": "Rate limit exceeded..."}}` | Per-client rate limit exceeded (`Retry-After` header included) |
| `500` | `{"err": "internal"}` | Unexpected internal error |
| `502` | `{"err": "ai_failed"}` | Groq translation/romanization call failed |
| `503` | `{"err": "busy", "status": "error", "error": {"message": "Server busy, too many concurrent lookups"}}` | Concurrency semaphore saturated (`Retry-After: 5`) |
| `503` | `{"err": "upstream_unavailable"}` | All upstream providers errored or were unavailable |
| `503` | `{"err": "ai_unavailable"}` | `translate=true` or `romanize=true` requested without any `GROQ_API_KEY` |
| `504` | `{"err": "timeout"}` | Lyrics fetch or AI processing exceeded timeout |
