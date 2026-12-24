"""
src/sources/better_lyrics_fetcher.py

Better Lyrics API fetcher (api.betterlyrics.org) — BaseFetcher adapter.
"""

from __future__ import annotations

import logging

from src.core.ttml import parse_ttml
from .base_fetcher import BaseFetcher, ProviderBadResponse, build_result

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
    tiers = ('word', 'line', 'plain')
    not_found_is_404 = True

    def __init__(self, timeout: float = 15.0):
        self.timeout = timeout

    async def fetch(self, artist: str, song: str, timestamps: bool = False) -> dict | None:
        """Fetch lyrics for ``artist`` - ``song`` from Better Lyrics."""
        params = {"s": song, "a": artist}
        logger.info("[better_lyrics_fetcher] searching: %s - %s", artist, song)

        resp = await self.http_get(_LYRICS_URL, params=params, headers=_HEADERS)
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
        lyrics_text = plain or raw
        if not lyrics_text:
            return None

        return build_result(
            source="better_lyrics",
            artist=artist,
            title=song,
            lyrics=lyrics_text,
            has_timestamps=bool(timed),
            timed_lyrics=timed,
            song_id=data.get("songId"),
            sync_level="word" if (timed and any(t.get("words") for t in timed)) else ("line" if timed else None),
            strategy="candidate_network",
        )
