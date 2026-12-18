"""Vulture whitelist for genuine dynamic/framework entrypoints."""

# FastAPI route handlers and exception handlers
from src.api.admin import (  # noqa: F401
    admin_cache_clear,
    admin_cache_stats,
    admin_provider_action,
    admin_providers_list,
    config_reload,
    config_status,
    proxy_clear,
    proxy_list,
    proxy_remove,
    proxy_set,
    route_cache_stats,
    route_clear_cache,
)
from src.api.catalog import (  # noqa: F401
    jiosaavn_play,
    jiosaavn_search,
    suggestion,
    top_queries,
    trending,
    trending_by_country,
    trending_intersection,
    trending_vs_queries,
)
from src.api.home import home  # noqa: F401
from src.api.lyrics import v2_lyrics  # noqa: F401
from src.api.meta import capabilities, health, health_v2, readiness  # noqa: F401
from src.api.misc import app_page, favicon, metadata, static_file  # noqa: F401

# Dynamically imported fetchers (src/sources/__init__.py)
from src.sources.apple_music_fetcher import AppleMusicFetcher  # noqa: F401
from src.sources.better_lyrics_fetcher import BetterLyricsFetcher  # noqa: F401
from src.sources.genie_fetcher import GenieFetcher  # noqa: F401
from src.sources.genius_fetcher import GeniusFetcher  # noqa: F401
from src.sources.kugou_fetcher import KugouFetcher  # noqa: F401
from src.sources.kuwo_fetcher import KuwoFetcher  # noqa: F401
from src.sources.lrc_red_fetcher import LrcRedFetcher  # noqa: F401
from src.sources.lrclib_fetcher import LRCLIBFetcher  # noqa: F401
from src.sources.lrcmux_fetcher import LrcmuxFetcher  # noqa: F401
from src.sources.lyricsovh_fetcher import LyricsOvhFetcher  # noqa: F401
from src.sources.megalobiz_fetcher import MegalobizFetcher  # noqa: F401
from src.sources.musixmatch_fetcher import MusixmatchFetcher  # noqa: F401
from src.sources.netease_fetcher import NetEaseFetcher  # noqa: F401
from src.sources.petitlyrics_fetcher import PetitLyricsFetcher  # noqa: F401
from src.sources.qqmusic_fetcher import QQMusicFetcher  # noqa: F401
from src.sources.unison_fetcher import UnisonFetcher  # noqa: F401
from src.sources.utanet_fetcher import UtanetFetcher  # noqa: F401
from src.sources.vibe_fetcher import VibeFetcher  # noqa: F401
from src.sources.ytmusic_fetcher import YTMusicFetcher  # noqa: F401

# HTMLParser callbacks in src/core/ttml.py
from src.core.ttml import _TTMLScanner  # noqa: F401

_TTMLScanner.handle_starttag
_TTMLScanner.handle_data
_TTMLScanner.handle_endtag

# Backwards-compatible helpers / Part 2 hooks
from src.cache import load_from_cache, make_cache_key, save_to_cache  # noqa: F401
from src.groq_key_manager import GroqKeyManager  # noqa: F401

GroqKeyManager.get_status
