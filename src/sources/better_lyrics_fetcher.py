"""
src/sources/better_lyrics_fetcher.py

Better Lyrics API fetcher (api.betterlyrics.org) — BaseFetcher adapter.
"""

from __future__ import annotations

import logging
import os

from src.core.ttml import parse_ttml, ttml_sync_level
from .base_fetcher import (
    BaseFetcher,
    ProviderAuthError,
    ProviderBadResponse,
    build_result,
    looks_like_html_garbage,
)

logger = logging.getLogger("better_lyrics_fetcher")

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
}

_LYRICS_URL = "https://api.betterlyrics.org/getLyrics"


class BetterLyricsFetcher(BaseFetcher):
    source_name = "better_lyrics"
    tiers = ('syllable', 'word', 'line', 'plain')
    not_found_is_404 = True

    def __init__(self, timeout: float = 15.0):
        self.timeout = timeout

    async def fetch(self, artist: str, song: str, timestamps: bool = False) -> dict | None:
        """Fetch lyrics for ``artist`` - ``song`` from Better Lyrics.

        Better Lyrics serves already-cached songs anonymously (HTTP 200), but
        returns HTTP 401 for uncached songs unless ``X-API-Key`` is supplied via
        ``BETTER_LYRICS_API_KEY``. When no key is configured, treat 401 as a
        clean miss so it does not trip the provider health breaker.
        """
        params = {"s": song, "a": artist}
        api_key = (os.getenv("BETTER_LYRICS_API_KEY") or "").strip()
        headers = {**_HEADERS, "X-API-Key": api_key} if api_key else _HEADERS
        logger.info("[better_lyrics_fetcher] searching: %s - %s", artist, song)

        try:
            resp = await self.http_get(_LYRICS_URL, params=params, headers=headers)
        except ProviderAuthError:
            if not api_key:
                logger.debug(
                    "[better_lyrics_fetcher] uncached query requires BETTER_LYRICS_API_KEY: %s - %s",
                    artist,
                    song,
                )
                return None
            raise
        if resp.status_code == 404:
            return None

        try:
            data = resp.json()
        except Exception as exc:
            raise ProviderBadResponse(f"BetterLyrics invalid JSON: {exc}") from exc

        raw = data.get("ttml") or data.get("lyrics") or data.get("text") or ""
        if not raw:
            return None

        plain, timed = (None, None)
        if "<tt" in raw:
            plain, timed = parse_ttml(raw)
            if not plain:
                return None
        elif looks_like_html_garbage(raw):
            raise ProviderBadResponse("BetterLyrics returned HTML garbage instead of lyrics")
        lyrics_text = plain or raw
        if not lyrics_text:
            return None

        verified_ttml = bool(timed and plain and len(timed) >= 3 and len(plain.strip()) >= 50)
        return build_result(
            source="better_lyrics",
            artist=artist,
            title=song,
            lyrics=lyrics_text,
            has_timestamps=bool(timed),
            timed_lyrics=timed,
            song_id=data.get("songId"),
            sync_level=ttml_sync_level(timed),
            strategy="candidate_network",
            metadata_echoed=not verified_ttml,
            unverified_metadata=not verified_ttml,
        )
