# Lyrica Source Report

Sync legend: **P** = plain (unsynced text) · **L** = line-synced (LRC timestamps) ·
**W** = word-level timing · **S** = syllable-level timing.

## Totals

- **19** fetcher classes (17 load with no extra config; 2 load only with tokens).
- **17** active in `ALL_FETCHERS` by default.
- **17** standalone service packages under `services/`.
- **1** discarded source (LyricsPlus). YouTube legacy has been removed entirely.

Sync coverage (highest level each source can produce):
- **Syllable (S):** 1 source (Apple Music)
- **Word (W):** 7 sources (Lrcmux, Lrc.red, Kugou, LRCLIB, Better Lyrics, Unison, Apple Music)
- **Line (L):** 12 sources
- **Plain-only (P):** 6 sources (Genius, Melon, Better Lyrics, PetitLyrics, Genie, lyrics.ovh)

## Registered sources

| # | Source | Region | Sync | Auth | Notes |
|---|---|---|---|---|---|
| 1 | genius | Global | P | optional `GENIUS_TOKEN` | Public-search fallback; API is metadata-only, lyrics scraped. |
| 2 | lrclib | Global | **W**, L, P | none | Free, no key. Word sync from Lyricsfile YAML when `hasWordSync`; line from LRC; else plain. |
| 3 | netease | CN | L, P | none | Large Chinese catalogue (LRC). |
| 4 | megalobiz | Global | L, P | none | User-contributed LRC. |
| 5 | lrcmux | Global | L, W | none | Musixmatch via api.lrcmux.dev; `level=word` for word sync. |
| 6 | ytmusic | Global | L (best-effort), P | none | youtubei JSON; lyrics via LyricFind/Musixmatch. Usually plain. |
| 7 | lrc_red | Global | L, W | none | Structured `lines[]` with word timing. |
| 8 | kugou | CN | L, W | none | KRC format (XOR + zlib). |
| 9 | melon | KR | P | none | Melon detail page (plain text only). |
| 10 | better_lyrics | Global | **W**, L, P | none | api.betterlyrics.org TTML. |
| 11 | unison | Global | **W**, L | none | unison.betterlyrics.org TTML (keyless). |
| 11 | qqmusic | CN | L | none | LRC via `fcg_query_lyric_new`; QRC word needs auth. |
| 12 | kuwo | CN | L | none | `lrclist` (needs `httpsStatus=1`). |
| 13 | petitlyrics | JP | P | none | `canvas#lyrics`; WSY timing endpoint retired. |
| 14 | vibe | KR | L | none | Naver VIBE `lyric/{id}` (`sec|text#`). |
| 15 | genie | KR | P | none | `<pre id="pLyrics">` on songInfo page. |
| 16 | lyricsovh | Global | P | none | Keyless; `/suggest` fallback. |

## Conditionally loaded (need env config)

| Source | Region | Sync | Auth |
|---|---|---|---|
| musixmatch | Global | L, P | `MUSIXMATCH_TOKEN` |
| apple_music | Global | L, W, S | `APPLE_MUSIC_DEVELOPER_TOKEN` (+ user token for storefront) |

## Not registered

| Source | Reason |
|---|---|
| lyricsplus | Discarded — upstream is an unreachable Cloudflare Tunnel (HTTP 530). Code kept for reference only. |
| lrclib (standalone) | Superseded: the real `lrclib_fetcher` now supports word sync. The standalone package remains as an isolated test harness. |

## Language / region coverage

- **Chinese (CN):** NetEase, Kugou, QQ Music, Kuwo
- **Korean (KR):** Melon, VIBE, Genie
- **Japanese (JP):** PetitLyrics
- **Global / English-first:** Genius, LRCLIB, Megalobiz, Lrcmux, YTMusic, Lrc.red, Better Lyrics, lyrics.ovh, Musixmatch, Apple Music, YouTube

## Standalone service packages (`services/`)

`better_lyrics`, `genie`, `japanese`, `kugou`, `kuwo`, `lrc_red`, `lrclib`
(experimental), `lyricsovh`, `lyricsplus` (discarded), `melon`, `petitlyrics`,
`qqmusic`, `utanet`, `vibe`, `ytmusic` — 15 total.
