"""Native home/documentation route (root `/`)."""

from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter

from src import __version__

router = APIRouter()


_SOURCE_LABELS = {
    "genius": "Genius (GENIUS_TOKEN optional)",
    "lrclib": "LRCLIB",
    "netease": "NetEase (via syncedlyrics)",
    "megalobiz": "Megalobiz (via syncedlyrics)",
    "musixmatch": "Musixmatch (needs MUSIXMATCH_TOKEN)",
    "lrcmux": "Lrcmux (Musixmatch via api.lrcmux.dev)",
    "apple_music": "Apple Music (needs APPLE_MUSIC_DEVELOPER_TOKEN)",
    "kugou": "Kugou (Chinese)",
    "melon": "Melon / Utanet (Korean)",
    "better_lyrics": "Better Lyrics (TTML)",
    "lrc_red": "Lrc.red",
    "ytmusic": "YouTube Music",
    "qqmusic": "QQ Music (Chinese)",
    "kuwo": "Kuwo (Chinese)",
    "petitlyrics": "PetitLyrics (Japanese)",
    "vibe": "Naver VIBE (Korean)",
    "lyricsovh": "lyrics.ovh",
    "genie": "Genie (Korean)",
    "unison": "Unison (TTML)",
}


def _fetchers_table() -> dict:
    """Source id -> label + tier code, generated from the live registry so it
    can never drift from what the server actually loaded."""
    from src.fetch_controller import _SOURCE_BY_ID
    from src.sources import ALL_FETCHERS
    from src.sources.base_fetcher import tier_code

    table = {}
    for source_id, name in sorted(_SOURCE_BY_ID.items()):
        label = _SOURCE_LABELS.get(name, name)
        fetcher = ALL_FETCHERS.get(name)
        table[str(source_id)] = f"{label} [{tier_code(fetcher)}]" if fetcher else f"{label} [not loaded]"
    return table


def build_home_payload(version: str = __version__) -> dict:
    return {
        "api": "Lyrica",
        "version": version,
        "status": "active",
        "description": "A comprehensive lyrics API with metadata extraction, AI translation, and trending insights",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "endpoints": {
            "lyrics": {
                "url": "/v2/lyrics",
                "method": "GET",
                "description": "Fetch lyrics (legacy aliases: /lyrics and /lyrics/)",
                "examples": [
                    "/v2/lyrics?artist=The Beatles&song=Imagine",
                    "/v2/lyrics?artist=The Beatles&song=Imagine&tier=plain",
                    "/v2/lyrics?artist=The Beatles&song=Imagine&tier=word",
                    "/v2/lyrics?artist=The Beatles&song=Imagine&tier=syllable&allow_lower=false",
                    "/v2/lyrics?artist=The Beatles&song=Imagine&sequence=lrclib,netease",
                    "/v2/lyrics?artist=The Beatles&song=Imagine&translate=true&lang=en",
                    "/v2/lyrics?artist=The Beatles&song=Imagine&romanize=true&lang=hindi",
                    "/v2/lyrics?artist=The Beatles&song=Imagine&fast=true&tier=line&duration=183",
                    "/v2/lyrics?artist=The Beatles&song=Imagine&config=true",
                ],
            },
            "metadata_only": {
                "url": "/metadata/",
                "method": "GET",
                "description": "Get song metadata without lyrics",
                "examples": ["/metadata/?artist=The Beatles&song=Imagine"],
            },
            "trending": {
                "url": "/trending/",
                "method": "GET",
                "description": "Get trending songs by country",
                "examples": [
                    "/trending/?country=US&limit=20",
                    "/trending/?country=IN",
                    "/trending/?countries=US,GB,IN&limit=10",
                ],
            },
            "top_queries": {
                "url": "/analytics/top-queries/",
                "method": "GET",
                "description": "Get top user queries globally or by country",
                "examples": [
                    "/analytics/top-queries/?limit=20",
                    "/analytics/top-queries/?country=US&limit=10",
                    "/analytics/top-queries/?country=US&days=7&limit=15",
                ],
            },
            "trending_by_country": {
                "url": "/analytics/trending-by-country/",
                "method": "GET",
                "description": "Get top queries for each country",
                "examples": ["/analytics/trending-by-country/?limit=10"],
            },
            "trending_vs_queries": {
                "url": "/analytics/trending-vs-queries/",
                "method": "GET",
                "description": "Compare trending songs with top user queries",
                "examples": ["/analytics/trending-vs-queries/?country=US&limit=10"],
            },
            "trending_intersection": {
                "url": "/analytics/trending-intersection/",
                "method": "GET",
                "description": "Find queries that match trending songs",
                "examples": ["/analytics/trending-intersection/?country=US&limit=10"],
            },
            "cache_stats": {
                "url": "/cache/stats",
                "method": "GET",
                "description": "Get cache statistics",
            },
            "suggestion": {
                "url": "/suggestion",
                "method": "GET",
                "description": "Search for songs by name and return matching titles with their artist",
                "examples": ["/suggestion?q=Imagine", "/suggestion?q=Imagine&limit=5"],
            },
            "music_app": {
                "url": "/app",
                "method": "GET",
                "description": "Access the web-based music application",
            },
        },
        "parameters": {
            "artist": {"type": "string", "required": True, "description": "Artist name"},
            "song": {"type": "string", "required": True, "description": "Song title"},
            "country": {
                "type": "string", "required": False,
                "description": "Country code (US, GB, IN, BR, JP, DE, FR, CA, AU, MX)",
            },
            "countries": {"type": "string", "required": False, "description": "Comma-separated country codes"},
            "limit": {"type": "integer", "required": False, "default": 20, "description": "Number of results to return"},
            "days": {"type": "integer", "required": False, "description": "Time window in days for query analytics"},
            "tier": {
                "type": "string", "required": False, "default": "line",
                "description": "Sync level: plain, line, word or syllable",
            },
            "allow_lower": {
                "type": "boolean", "required": False, "default": True,
                "description": "Return the best lower tier when the requested one is unavailable",
            },
            "lite": {
                "type": "boolean", "required": False, "default": False,
                "description": "Compact payload without src/artist/title/dur",
            },
            "fields": {"type": "string", "required": False, "description": "Comma-separated response fields to keep"},
            "sequence": {
                "type": "string", "required": False,
                "description": "Provider order: names or ids, e.g. lrclib,netease or 2,4",
            },
            "duration": {"type": "number", "required": False, "description": "Expected track length in seconds"},
            "fast": {
                "type": "boolean", "required": False, "default": False,
                "description": "Use parallel fetching for faster results",
            },
            "translate": {
                "type": "boolean", "required": False, "default": False,
                "description": "Translate lyrics to target language (requires GROQ_API_KEY)",
            },
            "romanize": {
                "type": "boolean", "required": False, "default": False,
                "description": "Romanize/transliterate lyrics to target language script (requires GROQ_API_KEY)",
            },
            "lang": {
                "type": "string", "required": False, "default": "en",
                "description": "Target language for translate/romanize (alias: language)",
            },
            "config": {
                "type": "boolean", "required": False, "default": False,
                "description": "Inherit unset options from the server's .lyrica.config",
            },
            "timestamps / word / syllabus": {
                "type": "boolean", "required": False,
                "description": "Legacy v1 flags, honoured only when tier is not given "
                               "(timestamps=line, word=word, syllabus=syllable)",
            },
        },
        "tier_legend": "S = syllable (+word), W = word, L = line, P = plain",
        "fetchers": _fetchers_table(),
    }


@router.get("/", include_in_schema=False)
def home():
    """Main API documentation endpoint."""
    return build_home_payload()
