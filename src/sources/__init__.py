"""
sources/__init__.py

Exposes ALL_FETCHERS: a dict of fetcher name → fetcher instance.

Fetchers are instantiated lazily (at import time here, but each fetcher's
internal clients are lazy too) so a missing optional dependency like
lyricsgenius won't crash the whole server — it will just
make that fetcher silently unavailable.

Every fetcher declares its native sync ``tiers`` (see BaseFetcher); the fetch
controller, /v2/capabilities and the home page all derive from that, so the
authoritative per-source list lives in each fetcher class (and in the README
"Provider Registry" table).

Token-gated (loaded only when configured): musixmatch (MUSIXMATCH_TOKEN),
apple_music (APPLE_MUSIC_DEVELOPER_TOKEN).

Removed / not registered: youtube, simpmusic, chartlyrics, lyricsfreek, and
lyricsplus (upstream is an unreachable Cloudflare Tunnel).
"""
import os
from src.logger import get_logger

logger = get_logger("sources")

ALL_FETCHERS: dict = {}

def _try_import(name: str, module: str, cls: str):
    try:
        mod = __import__(module, fromlist=[cls])
        instance = getattr(mod, cls)()
        ALL_FETCHERS[name] = instance
        logger.info(f"Fetcher loaded: {name}")
    except Exception as e:
        logger.warning(f"Fetcher '{name}' unavailable: {e}")

# ── Active fetchers ──────────────────────────────────────────────────────────
_try_import("genius",         "src.sources.genius_fetcher",      "GeniusFetcher")
_try_import("lrclib",         "src.sources.lrclib_fetcher",      "LRCLIBFetcher")
_try_import("netease",        "src.sources.netease_fetcher",     "NetEaseFetcher")
_try_import("megalobiz",      "src.sources.megalobiz_fetcher",   "MegalobizFetcher")
_try_import("lrcmux",         "src.sources.lrcmux_fetcher",      "LrcmuxFetcher")

# ── New standalone-service adapters (Lyrica v2 R&D) ──────────────────────────
_try_import("kugou",          "src.sources.kugou_fetcher",       "KugouFetcher")
_try_import("melon",          "src.sources.utanet_fetcher",      "UtanetFetcher")
_try_import("better_lyrics",  "src.sources.better_lyrics_fetcher", "BetterLyricsFetcher")
_try_import("lrc_red",        "src.sources.lrc_red_fetcher",     "LrcRedFetcher")
_try_import("ytmusic",        "src.sources.ytmusic_fetcher",     "YTMusicFetcher")
_try_import("qqmusic",        "src.sources.qqmusic_fetcher",     "QQMusicFetcher")
_try_import("kuwo",           "src.sources.kuwo_fetcher",        "KuwoFetcher")
_try_import("petitlyrics",    "src.sources.petitlyrics_fetcher", "PetitLyricsFetcher")
_try_import("vibe",           "src.sources.vibe_fetcher",        "VibeFetcher")
_try_import("lyricsovh",      "src.sources.lyricsovh_fetcher",   "LyricsOvhFetcher")
_try_import("genie",          "src.sources.genie_fetcher",       "GenieFetcher")
_try_import("unison",         "src.sources.unison_fetcher",      "UnisonFetcher")
# lyricsplus discarded: upstream (lyricsplus.prjktla.my.id) is an unreachable
# Cloudflare Tunnel (HTTP 530). Standalone code is kept under
# services/lyricsplus_standalone for reference but is NOT registered.

# ── Musixmatch (requires a token) ────────────────────────────────────────────
# The unauthenticated endpoint returns 401, so do not even instantiate the
# fetcher unless the operator supplied MUSIXMATCH_TOKEN.
if os.getenv("MUSIXMATCH_TOKEN"):
    _try_import("musixmatch", "src.sources.musixmatch_fetcher", "MusixmatchFetcher")
else:
    logger.info("Musixmatch fetcher skipped (set MUSIXMATCH_TOKEN to enable)")

# ── Apple Music (requires developer token) ───────────────────────────────────
# Only loaded when APPLE_MUSIC_DEVELOPER_TOKEN or DEVELOPER_TOKEN is set.
# Apple Music provides syllable-level, word-level, and line-level synced lyrics
# (no plain/unsynced lyrics). Requires an Apple Music developer JWT token.
if os.getenv("APPLE_MUSIC_DEVELOPER_TOKEN") or os.getenv("DEVELOPER_TOKEN"):
    _try_import("apple_music", "src.sources.apple_music_fetcher", "AppleMusicFetcher")
else:
    logger.info(
        "Apple Music fetcher skipped (set APPLE_MUSIC_DEVELOPER_TOKEN to enable)"
    )

# ── Disabled fetchers (do NOT load into ALL_FETCHERS) ────────────────────────
# lyricsovh is enabled above; dead fetchers were removed entirely.

logger.info(f"Active fetchers: {list(ALL_FETCHERS.keys())}")
