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
from .candidate_ranking import rank_candidates

logger = logging.getLogger("petitlyrics_fetcher")

_SEARCH_URL = "https://petitlyrics.com/search_lyrics"
_LYRICS_URL = "https://petitlyrics.com/lyrics/{id}"
_MAX_CANDIDATES = 3
_MAX_RESULTS = 5

_LINK_RE = re.compile(r'href="(/lyrics/\d+)"[^>]*>(.*?)</a>', re.S)
_CANVAS_RE = re.compile(r'<canvas[^>]*id="lyrics"[^>]*>(.*?)</canvas>', re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_ARTIST_SPAN_RE = re.compile(
    r'<span\b[^>]*class="[^"]*\blyrics-list-artist\b[^"]*"[^>]*>(.*?)</span>', re.S | re.I
)
_ARTIST_LINK_RE = re.compile(
    r'<a\b[^>]*href="/lyrics/artist/\d+"[^>]*>(.*?)</a>', re.S | re.I
)
_DETAIL_ARTIST_LINK_RE = re.compile(
    r'<a\b[^>]*href="/lyrics/artist/\d+"[^>]*>(.*?)</a>', re.S | re.I
)
_WS_RE = re.compile(r"\s+")


def _clean_text(text: str) -> str:
    return _WS_RE.sub(" ", text or "").strip()


def _clean_fragment(fragment: str) -> str:
    return _clean_text(html.unescape(_TAG_RE.sub("", fragment or "")))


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
        matches = list(_LINK_RE.finditer(resp.text))
        for index, match in enumerate(matches):
            href, title_html = match.group(1), match.group(2)
            lid = href.rsplit("/", 1)[-1]
            if lid in seen:
                continue
            seen.add(lid)
            # The artist is rendered next to the title link in the same table row.
            segment_end = matches[index + 1].start() if index + 1 < len(matches) else len(resp.text)
            row_end = resp.text.find("</tr>", match.end())
            if row_end != -1:
                segment_end = min(segment_end, row_end)
            segment = resp.text[match.end():segment_end]
            artist_m = _ARTIST_SPAN_RE.search(segment) or _ARTIST_LINK_RE.search(segment)
            artist = _clean_fragment(artist_m.group(1)) if artist_m else ""
            out.append({
                "id": lid,
                "title": _clean_fragment(title_html),
                "artist": artist,
            })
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

        candidates = await self._search(artist, song)
        for cand in rank_candidates(artist, song, candidates, limit=_MAX_CANDIDATES):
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
            detail_artist_m = _DETAIL_ARTIST_LINK_RE.search(resp.text)
            detail_artist = _clean_fragment(detail_artist_m.group(1)) if detail_artist_m else ""
            return build_result(
                source="petitlyrics",
                artist=cand.get("artist") or cand.get("artistName") or detail_artist,
                title=cand.get("title") or cand.get("name") or "",
                lyrics=plain, has_timestamps=False,
                song_id=cand["id"], strategy="candidate_dom",
            )
        return None
