"""
src/sources/petitlyrics_fetcher.py

PetitLyrics fetcher (Japanese, plain lyrics).

  Search: GET https://petitlyrics.com/search_lyrics?title=&artist=  (HTML)
  Lyrics: GET https://petitlyrics.com/lyrics/{id}                    (HTML)

Self-contained: uses the shared pooled HTTP client, no external service layer.
"""

from __future__ import annotations

import html
import logging
import re

from .base_fetcher import BaseFetcher, ProviderBadResponse, build_result, looks_like_html_garbage

logger = logging.getLogger("petitlyrics_fetcher")

_SEARCH_URL = "https://petitlyrics.com/search_lyrics"
_LYRICS_URL = "https://petitlyrics.com/lyrics/{id}"
_MAX_CANDIDATES = 3
_MAX_RESULTS = 5

_LINK_RE = re.compile(r'href="(/lyrics/\d+)"[^>]*>(.*?)</a>', re.S)
_CANVAS_RE = re.compile(r'<canvas[^>]*id="lyrics"[^>]*>(.*?)</canvas>', re.S)
_TAG_RE = re.compile(r"<[^>]+>")


class PetitLyricsFetcher(BaseFetcher):
    source_name = "petitlyrics"
    tiers = ('plain',)  # best-first native sync tiers (S=syllable W=word L=line P=plain)
    regions = ("JP",)
    scripts = ("kana", "han")

    async def _search(self, artist: str, song: str) -> list[dict]:
        resp = await self.http_get(_SEARCH_URL, params={"title": song, "artist": artist}, allow_404=True)
        if resp.status_code == 404:
            return []
        seen: set[str] = set()
        out: list[dict] = []
        for href, title_html in _LINK_RE.findall(resp.text):
            lid = href.rsplit("/", 1)[-1]
            if lid in seen:
                continue
            seen.add(lid)
            out.append({"id": lid, "title": html.unescape(_TAG_RE.sub("", title_html)).strip()})
            if len(out) >= _MAX_RESULTS:
                break
        low_head = resp.text[:2048].lower()
        is_petit_search = "petitlyrics" in low_head or "search_lyrics" in low_head
        if not out and not is_petit_search and looks_like_html_garbage(resp.text):
            raise ProviderBadResponse("PetitLyrics returned HTML error page instead of search results")
        if not out and resp.text.strip().startswith("{"):
            raise ProviderBadResponse("PetitLyrics returned unexpected JSON instead of search HTML")
        return out

    async def fetch(self, artist: str, song: str, timestamps: bool = False) -> dict | None:
        """Fetch plain lyrics for ``artist`` - ``song`` from PetitLyrics."""
        logger.info("[petitlyrics_fetcher] searching: %s - %s", artist, song)

        for cand in (await self._search(artist, song))[:_MAX_CANDIDATES]:
            resp = await self.http_get(_LYRICS_URL.format(id=cand["id"]), allow_404=True)
            if resp.status_code == 404:
                continue
            m = _CANVAS_RE.search(resp.text)
            if not m:
                continue
            text = html.unescape(m.group(1)).replace("\r\n", "\n").replace("\r", "\n")
            plain = "\n".join(ln.strip() for ln in text.split("\n") if ln.strip()).strip()
            if not plain:
                continue
            if looks_like_html_garbage(plain):
                raise ProviderBadResponse("PetitLyrics returned HTML garbage instead of lyrics")
            return build_result(
                source="petitlyrics", artist=cand.get("artist") or cand.get("artistName") or "", title=cand.get("title") or cand.get("name") or "",
                lyrics=plain, has_timestamps=False,
                song_id=cand["id"], strategy="candidate_dom",
            )
        return None
