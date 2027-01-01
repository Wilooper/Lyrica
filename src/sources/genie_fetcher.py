"""
src/sources/genie_fetcher.py

Genie fetcher (Korean, plain lyrics).

  Search: GET https://www.genie.co.kr/search/searchSong?query=   (HTML rows)
  Lyrics: GET https://www.genie.co.kr/detail/songInfo?xgnm={id}  (<pre id="pLyrics">)

Self-contained: uses the shared pooled HTTP client, no external service layer.
"""

from __future__ import annotations

import html as _html
import logging
import re

from .base_fetcher import BaseFetcher, ProviderBadResponse, build_result, looks_like_html_garbage
from .candidate_ranking import rank_candidates

logger = logging.getLogger("genie_fetcher")

_SEARCH_URL = "https://www.genie.co.kr/search/searchSong"
_SONGINFO_URL = "https://www.genie.co.kr/detail/songInfo?xgnm={id}"
_MAX_CANDIDATES = 3
_MAX_RESULTS = 5

_ROW_RE = re.compile(r'<tr class="list" songid="(\d+)">(.*?)</tr>', re.S)
_TITLE_RE = re.compile(r'class="title ellipsis"[^>]*title="([^"]*)"', re.S)
_ARTIST_RE = re.compile(r'class="artist ellipsis"[^>]*>(.*?)</a>', re.S)
_PRE_RE = re.compile(r'<pre id="pLyrics">(.*?)</pre>', re.S)
_P_RE = re.compile(r'<p>(.*?)</p>', re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def _clean(text: str) -> str:
    return re.sub(r"[ \t]+", " ", _html.unescape(_TAG_RE.sub("", text or ""))).strip()


class GenieFetcher(BaseFetcher):
    source_name = "genie"
    tiers = ('plain',)  # best-first native sync tiers (S=syllable W=word L=line P=plain)
    regions = ("KR",)
    scripts = ("hangul",)

    async def _search(self, artist: str, song: str) -> list[dict]:
        resp = await self.http_get(_SEARCH_URL, params={"query": f"{song} {artist}".strip()}, allow_404=True)
        if resp.status_code == 404:
            return []
        out: list[dict] = []
        for sid, row in _ROW_RE.findall(resp.text):
            title_m = _TITLE_RE.search(row)
            artist_m = _ARTIST_RE.search(row)
            out.append({
                "id": sid,
                "title": _clean(title_m.group(1)) if title_m else "",
                "artist": _clean(artist_m.group(1)) if artist_m else "",
            })
            if len(out) >= _MAX_RESULTS:
                break
        low_head = resp.text[:2048].lower()
        is_genie_search = "genie.co.kr" in low_head or "searchsong" in low_head
        if not out and not is_genie_search and looks_like_html_garbage(resp.text):
            raise ProviderBadResponse("Genie returned HTML error page instead of search results")
        if not out and resp.text.strip().startswith("{"):
            raise ProviderBadResponse("Genie returned unexpected JSON instead of search HTML")
        return out

    async def fetch(self, artist: str, song: str, timestamps: bool = False) -> dict | None:
        """Fetch plain lyrics for ``artist`` - ``song`` from Genie."""
        logger.info("[genie_fetcher] searching: %s - %s", artist, song)

        candidates = await self._search(artist, song)
        for cand in rank_candidates(artist, song, candidates, limit=_MAX_CANDIDATES):
            resp = await self.http_get(_SONGINFO_URL.format(id=cand["id"]), allow_404=True)
            if resp.status_code == 404:
                continue
            pre = _PRE_RE.search(resp.text)
            if not pre:
                continue
            paragraphs = _P_RE.findall(pre.group(1))
            text = (
                "\n".join(_clean(p) for p in paragraphs if _clean(p))
                if paragraphs else _clean(pre.group(1))
            ).strip()
            if not text:
                continue
            return build_result(
                source="genie", artist=cand.get("artist") or cand.get("artistName") or "", title=cand.get("title") or cand.get("name") or "",
                lyrics=text, has_timestamps=False,
                song_id=cand["id"], strategy="candidate_dom",
            )
        return None
