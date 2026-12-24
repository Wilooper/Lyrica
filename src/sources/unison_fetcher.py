"""
src/sources/unison_fetcher.py

Unison lyrics fetcher (unison.betterlyrics.org) — BaseFetcher adapter.

Keyless, community-sourced TTML lyrics with word-level timing via httpx.
"""

from __future__ import annotations

import logging
from urllib.parse import quote

from src.core.ttml import parse_ttml
from src.core.verifier import DURATION_TOLERANCE_MS
from .base_fetcher import BaseFetcher, ProviderBadResponse, build_result

logger = logging.getLogger("unison_fetcher")

_HEADERS = {
    "User-Agent": "Lyrica/2.0 (https://github.com/Wilooper/Lyrica)",
    "Accept": "application/json",
}

_SEARCH_URL = "https://unison.betterlyrics.org/lyrics/search"
_LYRICS_URL = "https://unison.betterlyrics.org/lyrics/{id}"
_MAX_CANDIDATES = 3


class UnisonFetcher(BaseFetcher):
    source_name = "unison"
    tiers = ('word', 'line', 'plain')
    not_found_is_404 = True
    cost_per_fetch = 2

    def __init__(self, timeout: float = 15.0):
        self.timeout = timeout

    async def fetch(
        self,
        artist: str,
        song: str,
        timestamps: bool = False,
        duration_ms: int | None = None,
    ) -> dict | None:
        """Fetch lyrics for ``artist`` - ``song`` from Unison."""
        logger.info("[unison_fetcher] searching: %s - %s", artist, song)

        resp = await self.http_get(_SEARCH_URL, params={"q": f"{song} {artist}".strip()}, headers=_HEADERS)
        if resp.status_code == 404:
            return None
        try:
            candidates = resp.json().get("data") or []
        except Exception as exc:
            raise ProviderBadResponse(f"Unison invalid search JSON: {exc}") from exc

        if duration_ms and candidates:
            def _dur_key(cand: dict) -> tuple[int, int]:
                try:
                    c_ms = int(float(cand.get("duration") or 0) * 1000)
                except (TypeError, ValueError):
                    return (1, 0)
                if c_ms <= 0:
                    return (1, 0)
                delta = abs(c_ms - duration_ms)
                return (0 if delta <= DURATION_TOLERANCE_MS else 2, delta)

            candidates = sorted(candidates, key=_dur_key)

        for cand in candidates[:_MAX_CANDIDATES]:
            tid = cand.get("id")
            if tid is None:
                continue
            lr = await self.http_get(_LYRICS_URL.replace("{id}", quote(str(tid), safe="")), headers=_HEADERS, allow_404=True)
            if lr.status_code == 404:
                continue
            try:
                payload = lr.json()
            except Exception:
                continue
            if not payload.get("success", True):
                continue
            ttml = (payload.get("data") or {}).get("lyrics") or ""
            plain, timed = parse_ttml(ttml)
            if not plain:
                continue

            cand_duration_ms = None
            if cand.get("duration"):
                try:
                    cand_duration_ms = int(float(cand["duration"]) * 1000)
                except (TypeError, ValueError):
                    cand_duration_ms = None

            return build_result(
                source="unison",
                artist=artist,
                title=song,
                lyrics=plain,
                has_timestamps=bool(timed),
                timed_lyrics=timed,
                song_id=str(tid),
                album=cand.get("album"),
                duration_ms=cand_duration_ms,
                sync_level="word" if (timed and any(t.get("words") for t in timed)) else ("line" if timed else None),
                strategy="candidate_network",
            )
        return None

    async def fetch_by_id(
        self,
        track_id: str,
        artist: str = "",
        song: str = "",
        timestamps: bool = False,
        **kwargs,
    ) -> dict | None:
        if not track_id:
            return None
        lr = await self.http_get(_LYRICS_URL.replace("{id}", quote(str(track_id), safe="")), headers=_HEADERS, allow_404=True)
        if lr.status_code == 404:
            return None
        try:
            payload = lr.json()
        except Exception:
            return None
        if not payload.get("success", True):
            return None
        ttml = (payload.get("data") or {}).get("lyrics") or ""
        plain, timed = parse_ttml(ttml)
        if not plain:
            return None
        return build_result(
            source="unison",
            artist=artist,
            title=song,
            lyrics=plain,
            has_timestamps=bool(timed),
            timed_lyrics=timed,
            song_id=str(track_id),
            sync_level="word" if (timed and any(t.get("words") for t in timed)) else ("line" if timed else None),
            strategy="direct_id",
        )
