# Lyrics Sources & APIs — Research Notes

Compiled Dec 2026 while extending Lyrica's provider set. Focus: sources a
self-hosted, no-credential-first aggregator can realistically call, and which
sync level (plain / line / word / syllable) each natively offers.

## Already integrated

| Source | Sync | Auth | Notes |
|---|---|---|---|
| LRCLIB | line, plain | none | Free, no key, CORS open. Very reliable. |
| Genius | plain | optional token | Public search fallback; API returns metadata only, full lyrics scraped. |
| NetEase | line | none | Large Chinese catalogue. |
| Megalobiz | line | none | User-contributed LRC. |
| Lrcmux | line, word | none | Musixmatch via api.lrcmux.dev. |
| Musixmatch | line | token (paid) | Commercial; free tier is preview-only. |
| Apple Music | line, word, syllable | developer token | TTML; richest sync. |
| YouTube Music (ytmusic) | line, plain | none | youtubei JSON API; lyrics via LyricFind/Musixmatch. |
| Lrc.red | line, word | none | Structured `lines[]` with word timing. |
| Kugou | line, word | none | KRC format (XOR+zlib). |
| Melon | line | none | Korean; DOM scrape. |
| Better Lyrics | plain | none | betterlyrics.org JSON. |
| JioSaavn | line | none | Indian music; already in codebase. |

## High-value candidates to add (no auth, CJK-heavy)

| Source | Region | Sync | Notes / how it works |
|---|---|---|---|
| QQ Music | CN | word, line, plain | QRC word timing via web API (base64 LRC path; no 3DES needed on the WebAPI route). Translation/romanization often bundled. |
| Kuwo | CN | char, word, line, plain | LRCX format decoded to per-character timing; CJK punctuation preserved. |
| Migu | CN | char, word, line, plain | MRC timing; translation attached when line counts match. |
| PetitLyrics | JP | word, line, plain | WSY format; strongest Japanese catalogue. |
| Naver VIBE | KR | line | Strong Korean catalogue. |
| Genie | KR | line | Korean; complementary to VIBE. |
| KKBox | TW/SEA | line | Taiwan/HK/SG/MY. |
| Zing MP3 | VN | line | Vietnamese. |
| Soda Music (Douyin) | CN | word | Own word-by-word timing. |
| AMLL | global | word | Hand-curated word-by-word lyrics database (community). |
| Yandex Music | RU | plain | Unofficial `yandex_music` Python client; `tracks_lyrics()`. |
| Deezer | global | line | Lyrics exposed through its API/partner data. |
| Spotify | global | line | No official lyrics endpoint; client uses Musixmatch. Third-party scrapers only. |
| lyrics.ovh | global | plain | Free, CORS, no key; thin catalogue. |
| LyricFind | global | line | Licensed B2B; powers many DSPs incl. YouTube Music. Custom pricing. |

## Reference aggregators (open source)

- **LiriQo** (AlFarrizi-Studio) — one endpoint, 11 providers: Apple Music,
  Musixmatch, Unison, NetEase, PetitLyrics, KuGou, Kuwo, Migu, QQ Music,
  LRCLib, YouTube Music. Normalized timestamps + quality ranking.
- **Lyrimuse** (yudaotor) — 16 sources incl. NetEase, QQ, Kugou, Kuwo, Migu,
  LRCLIB, LyricFind, Deezer, AMLL, Soda, VIBE, Genie, PetitLyrics, Zing MP3,
  Megalobiz.

These are the best maps of where word-level CJK timing actually lives.

## Commercial / licensed

- **Musixmatch** — $49+/mo; time-synced starts higher (~$199).
- **LyricFind** — B2B licensed; custom pricing; no public free tier.
- **Spotify / Apple / Amazon** lyrics are licensed, not open APIs.

## Recommendation

Add in this order (max value, no credentials): **QQ Music → Kuwo → Migu**
(Chinese word-level), then **PetitLyrics** (Japanese) and **VIBE/Genie**
(Korean). Each fits the existing "standalone service → tests → benchmark →
BaseFetcher adapter" pipeline.

## Implementation status (this round)

Probed live, then built as standalone services + fetchers:

| Source | Status | Sync | Live result |
|---|---|---|---|
| QQ Music (`qqmusic`) | ✅ working | line | Yellow / 青花瓷: 44 timed lines |
| Kuwo (`kuwo`) | ✅ working (flaky) | line | Yellow: 60–210 lines; search ranking is noisy and the API throttles |
| PetitLyrics (`petitlyrics`) | ✅ working | plain | Lemon / 夜に駆ける: full text; WSY timing endpoint now 404s |
| Naver VIBE (`vibe`) | ✅ working | line | Yellow / 좋은 날: 32–42 synced lines via `lyric/{id}` |
| lyrics.ovh (`lyricsovh`) | ✅ working | plain | Yellow / Hello; keyless, CORS, suggest fallback |
| Migu | ⛔ blocked | — | Public APIs retired — see below |

### Migu: why it is blocked (probed 2026-12)

Every historically-used endpoint was tested live:

- `music.migu.cn/v3/api/music/search/song`, `/search`, `/audioPlayer/getLyric`
  → **302 redirect to `https://music.migu.cn/v5/`** (the v3 JSON API is retired).
- `m.music.migu.cn/migu/remoting/scr_search_tag` → **301 → `/v5`** for every UA
  (the legacy mobile JSON endpoint is gone).
- `pd.musicapp.migu.cn` / `app.c.nf.migu.cn` `MIGUM2.0|3.0/content/search_all.do`
  → HTTP 200 but body is only `{"code":"000000","info":"success"}` with **no
  `songResultData`**, across every documented parameter combination
  (`ua=Android_migu`, `version=5.0.1`, `isCopyright=1`, `isCorrect=1`,
  full `searchSwitch`, `channel:0`, `Origin/Referer: music.migu.cn/v3`).

Conclusion: Migu now gates its API behind the official signed open API
(open.migu.cn developer credentials). It cannot be added without registered
app key/secret, so no standalone service was built (rather than shipping a
guesser that would always return empty).


Notes:
- QQ search is reliable via `smartbox_new.fcg`; `musicu.fcg` search intermittently
  returns `req.code=2001` (anti-bot) so it is used only as a fallback.
- Kuwo lyrics need `httpsStatus=1` on `m.kuwo.cn/newh5/singles/songinfoandlrc`.
- Migu needs more reverse-engineering of its search payload before it can be added.

## Deferred sources (add after migration is complete)

Verified live this session; intentionally NOT integrated yet:

| Source | Base | Notes |
|---|---|---|
| **Unison** | `https://unison.betterlyrics.org` | Keyless JSON API. `GET /lyrics/search?q={song artist}` → candidates (id, videoId, duration, `format: ttml`, `syncType: richsync`). `GET /lyrics/{id}` or `GET /lyrics?v={videoId}` → TTML (word/line). |
| **Karalyr** | `https://www.karalyr.com` (bare host 308s) | LRCLIB-compatible, word-synced. `GET /api/get?artist_name=&track_name=&duration=`, `/api/get/{id}`, `/api/search?q=`, `/api/chords`. Returns `plainLyrics`/`syncedLyrics` (Enhanced LRC) + `karalyr{...}`. Sparse catalogue at time of testing. |
| **Better Lyrics API** | `https://api.betterlyrics.org` | TTML multi-provider. `GET /getLyrics?s=&a=` (default, TTML), plus `/ttml/getLyrics`, `/kugou/getLyrics`, `/qq/getLyrics`, `/legacy/getLyrics`. OpenAPI at `/openapi.json`. |

All three return TTML or enhanced-LRC (word/syllable-level) and fit the existing
"standalone service → tests → BaseFetcher adapter" pipeline.

