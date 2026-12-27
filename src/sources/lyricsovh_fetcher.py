"""
src/sources/lyricsovh_fetcher.py

lyrics.ovh fetcher (plain lyrics, keyless, CORS-friendly).
"""

from __future__ import annotations

import logging
from urllib.parse import quote

from .base_fetcher import BaseFetcher, ProviderBadResponse, build_result

logger = logging.getLogger("lyricsovh_fetcher")

_LYRICS_URL = "https://api.lyrics.ovh/v1/{artist}/{title}"
_SUGGEST_URL = "https://api.lyrics.ovh/suggest/{query}"
_MAX_CANDIDATES = 3


class LyricsOvhFetcher(BaseFetcher):
    source_name = "lyricsovh"
    tiers = ('plain',)
    not_found_is_404 = True

    async def _lyrics_for(self, artist: str, title: str) -> str | None:
        url = _LYRICS_URL.format(artist=quote(artist, safe=""), title=quote(title, safe=""))
        resp = await self.http_get(url)
        if resp.status_code == 404:
            return None
        try:
            text = (resp.json().get("lyrics") or "").strip()
        except Exception as exc:
            raise ProviderBadResponse(f"lyrics.ovh invalid JSON: {exc}") from exc
        return text or None

    async def fetch(self, artist: str, song: str, timestamps: bool = False) -> dict | None:
        """Fetch plain lyrics for ``artist`` - ``song`` from lyrics.ovh."""
        logger.info("[lyricsovh_fetcher] searching: %s - %s", artist, song)

        text = await self._lyrics_for(artist, song)
        if text:
            return build_result(
                source="lyricsovh", artist=artist, title=song,
                lyrics=text, has_timestamps=False, strategy="direct",
                metadata_echoed=True, unverified_metadata=True,
            )

        suf = _SUGGEST_URL.format(query=quote(f"{song} {artist}", safe=""))
        resp = await self.http_get(suf)
        if resp.status_code == 404:
            return None
        try:
            items = resp.json().get("data") or []
        except Exception as exc:
            raise ProviderBadResponse(f"lyrics.ovh suggest invalid JSON: {exc}") from exc

        for item in items[:_MAX_CANDIDATES]:
            title = item.get("title") or item.get("title_short") or ""
            art = (item.get("artist") or {}).get("name") if isinstance(item.get("artist"), dict) else ""
            if not title or not art:
                continue
            text = await self._lyrics_for(art, title)
            if text:
                return build_result(
                    source="lyricsovh", artist=art, title=title,
                    lyrics=text, has_timestamps=False, strategy="suggest_fallback",
                )
        return None
