# Word Sync Guide — Plain, Line, Word & Syllable Timestamps (`2.0.0b1`)

This hands-on guide explains how Lyrica represents timing precision across its **4 sync tiers** (`plain`, `line`, `word`, `syllable`), how to request them with `/v2/lyrics`, and how to build a simple **karaoke highlighter** in JavaScript.

---

## 1. The 4 Sync Tiers

Think of sync tiers like zooming in on a timeline:

| Code | Tier | Rank | What you get | Typical use case |
|------|------|------|--------------|------------------|
| `P` | `plain` | 0 | Text string (`text`) | Reading lyrics |
| `L` | `line` | 1 | `[start_ms, text]` | Scrolling line-by-line player (default) |
| `W` | `word` | 2 | `[start_ms, text, [[word_start_ms, word], ...]]` | Karaoke word highlight |
| `S` | `syllable` | 3 | `[start_ms, text, [[word_start_ms, word, [[syl_start_ms, syl], ...]], ...]]` | Smooth karaoke fill |

**Key design rule**: Lyrica **never invents** a higher tier, and **always derives** lower tiers cleanly from a richer cached entry via `derive_view()` (`src/core/tiers.py:114-156`).

- `end_time` and per-line `id` are intentionally omitted in v2 lean payloads to cut bandwidth by ~50–70%. Clients derive each line's/word's end from the **next** item's `start_ms` (or the song's `dur`).

---

## 2. Which Providers Support Which Tiers?

Check your running instance live:
```bash
curl -s http://localhost:7860/v2/capabilities | python -m json.tool
```

| Tier | Capable Providers (when loaded/configured) |
|------|---------------------------------------------|
| `S` (syllable) | `apple_music` (token-gated: `APPLE_MUSIC_DEVELOPER_TOKEN`) |
| `W` (word) | `lrcmux`, `lrc_red`, `lrclib`, `unison`, `better_lyrics`, `kugou`, `apple_music` |
| `L` (line) | All word/syllable sources + `netease`, `megalobiz`, `musixmatch`, `ytmusic`, `qqmusic`, `kuwo`, `vibe` |
| `P` (plain) | All sources except `apple_music` (`genius`, `melon`, `petitlyrics`, `lyricsovh` are plain-only) |

*(Note: `ytmusic` is listed with `L` capability historically, though its current youtubei integration focuses on text lyrics; see `GET /v2/capabilities` for what is active on your instance.)*

---

## 3. Lean v2 JSON Shapes

### Plain (`tier=plain`)
```json
{
  "v": 2,
  "src": "lrclib",
  "tier": "plain",
  "artist": "Coldplay",
  "title": "Yellow",
  "dur": 266000,
  "text": "Look at the stars\nLook how they shine for you"
}
```

### Line (`tier=line`, default)
```json
{
  "v": 2,
  "src": "lrclib",
  "tier": "line",
  "artist": "Coldplay",
  "title": "Yellow",
  "dur": 266000,
  "lines": [
    [33642, "Look at the stars"],
    [35909, "Look how they shine for you"]
  ]
}
```

### Word (`tier=word`)
```json
{
  "v": 2,
  "src": "lrcmux",
  "tier": "word",
  "artist": "Coldplay",
  "title": "Yellow",
  "dur": 266000,
  "lines": [
    [
      33642,
      "Look at the stars",
      [
        [33642, "Look"],
        [33958, "at"],
        [34120, "the"],
        [34400, "stars"]
      ]
    ]
  ]
}
```

### Syllable (`tier=syllable`)
```json
{
  "v": 2,
  "src": "apple_music",
  "tier": "syllable",
  "artist": "Coldplay",
  "title": "Yellow",
  "dur": 266000,
  "lines": [
    [
      33642,
      "Look at the stars",
      [
        [33642, "Look", [[33642, "Lo"], [33800, "ok"]]]
      ]
    ]
  ]
}
```

---

## 4. `allow_lower` — Graceful Fallback vs Strict Mode

When requesting `tier=word` or `tier=syllable`, you choose what happens if only a lower tier exists:

```bash
# Default (allow_lower=true): returns 200 with best available lower tier (and triggers background upgrade!)
curl -s "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow&tier=word&allow_lower=true"

# Strict (allow_lower=false): returns 404 {"err": "tier_unavailable", "tier": "line"} if word sync is unavailable
curl -i -s "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow&tier=word&allow_lower=false"
```

> [!NOTE]
> Even if an earlier request cached a `line` fallback with `allow_lower=true`, a subsequent `allow_lower=false` request checks `tier_rank(hit_tier) < tier_rank(tier)` on the cache HIT path (`src/api/lyrics.py:339-340`) and correctly returns `404 {"err": "tier_unavailable", "tier": "line"}`.

---

## 5. Legacy v1 Flags (Backward Compatibility)

If `tier` is omitted, `/v2/lyrics` still understands the older boolean flags:
- `timestamps=true` → `tier=line`
- `word=true` → `tier=word` (implies `timestamps=true`)
- `syllabus=true` → `tier=syllable` (implies `timestamps=true`)

If `tier` **is** provided, it always wins over the legacy flags.

---

## 6. Hands-On: Build a Karaoke Word Highlighter (JavaScript)

Save this small snippet into your web player to highlight the active line and active word in sync with an `<audio>` element:

```js
async function loadLyrics(artist, song) {
  const url = `/v2/lyrics?artist=${encodeURIComponent(artist)}&song=${encodeURIComponent(song)}&tier=word&allow_lower=true`;
  const res = await fetch(url);
  if (!res.ok) throw new Error(`Lyrica returned ${res.status}`);
  return res.json();
}

function getActivePosition(payload, currentTimeMs) {
  const lines = payload.lines || [];
  let lineIdx = -1;

  for (let i = 0; i < lines.length; i++) {
    if (lines[i][0] <= currentTimeMs) lineIdx = i;
    else break;
  }
  if (lineIdx === -1) return { lineIdx: -1, wordIdx: -1 };

  const line = lines[lineIdx];
  const words = payload.tier === "word" || payload.tier === "syllable" ? (line[2] || []) : [];
  let wordIdx = -1;

  for (let j = 0; j < words.length; j++) {
    if (words[j][0] <= currentTimeMs) wordIdx = j;
    else break;
  }
  return { lineIdx, wordIdx };
}

function render(container, payload, currentTimeMs) {
  const { lineIdx, wordIdx } = getActivePosition(payload, currentTimeMs);
  if (lineIdx === -1) {
    container.textContent = "";
    return;
  }

  const line = payload.lines[lineIdx];
  const words = line[2];
  if (!words || words.length === 0) {
    // Graceful fallback when payload.tier === "line"
    container.textContent = line[1];
    return;
  }

  container.innerHTML = words
    .map(([start, text], idx) => {
      const cls = idx === wordIdx ? "active" : idx < wordIdx ? "past" : "future";
      return `<span class="${cls}" data-start="${start}">${text.replace(/[<>&]/g, c => ({"<":"&lt;",">":"&gt;","&":"&amp;"}[c]))}</span>`;
    })
    .join(" ");
}
```

### Hands-on check with `curl`
```bash
# Compact payload without src/artist/title/dur
curl -s "http://localhost:7860/v2/lyrics?artist=Coldplay&song=Yellow&tier=word&lite=true" | python -m json.tool
```

Next: [USER_GUIDE.md](USER_GUIDE.md) · [SETUP_GUIDE.md](SETUP_GUIDE.md) · [TRANSLATION_GUIDE.md](TRANSLATION_GUIDE.md) · [DEPLOYMENT_GUIDE.md](DEPLOYMENT_GUIDE.md)
