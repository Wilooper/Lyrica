"""
src/sources/utanet_fetcher.py

Uta-Mel (Melon Music) lyrics fetcher — standalone service.

Uses httpx to call Melon's public pages — no browser, no Chromium, no Playwright.
Fast, lightweight, concurrent-friendly, runs on 512 MB RAM.

Endpoints:

1. Search: GET https://www.melon.com/search/keyword/index.jsp?q={query}
   Tries multiple search URL patterns; returns HTML with song links containing
   songId= parameters.

2. Lyrics: GET https://www.melon.com/song/detail.htm?songId={song_id}
   Parses the <div class="lyric"> element for plain-text lyrics.

No user cookies required. Works in fully unauthenticated mode.
"""

from __future__ import annotations

import html
import logging
import re

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .base_fetcher import BaseFetcher, ProviderBadResponse, ProviderError, build_result, looks_like_html_garbage
from .candidate_ranking import rank_candidates

logger = logging.getLogger("utanet_fetcher")

_WS_RE = re.compile(r"\s+")
_TAG_RE = re.compile(r"<[^>]+>")
_ROW_RE = re.compile(r"<tr\b[^>]*>(.*?)</tr>", re.S)
_ROW_TITLE_RE = re.compile(r'<a\b[^>]*class="[^"]*\bfc_gray\b[^"]*"[^>]*>(.*?)</a>', re.S)
_ROW_ARTIST_DIV_RE = re.compile(
    r'<div\b[^>]*id=["\']artistName["\'][^>]*>(.*?)</div>', re.S | re.I
)
_DETAIL_TITLE_RE = re.compile(
    r'<div\b[^>]*class=["\'][^"\']*\bsong_name\b[^"\']*["\'][^>]*>(.*?)</div>', re.S | re.I
)
_DETAIL_ARTIST_DIV_RE = re.compile(
    r'<div\b[^>]*class=["\'][^"\']*\bartist\b[^"\']*["\'][^>]*>(.*?)</div>', re.S | re.I
)
_DETAIL_ARTIST_LINK_RE = re.compile(
    r'<a\b[^>]*class=["\'][^"\']*\bartist_name\b[^"\']*["\'][^>]*>(.*?)</a>', re.S | re.I
)


def _clean_text(text: str) -> str:
    return _WS_RE.sub(" ", text or "").strip()


def _strip_html(fragment: str) -> str:
    """Strip tags/entities from a small HTML fragment and collapse whitespace."""
    cleaned = _TAG_RE.sub("", fragment or "")
    return _clean_text(html.unescape(cleaned))


def _extract_song_id(fragment: str) -> str:
    for pattern in (
        r"goSongDetail\(['\"](\d+)['\"]\)",
        r"songId=(\d+)",
        r'name=["\']input_check["\'][^>]*value=["\'](\d+)["\']',
    ):
        m = re.search(pattern, fragment)
        if m:
            return m.group(1)
    return ""


def _parse_search_rows(html_text: str) -> list[dict[str, str]]:
    """Parse Melon song search result rows (title + artist + songId)."""
    rows: list[dict[str, str]] = []
    for row in _ROW_RE.findall(html_text):
        song_id = _extract_song_id(row)
        if not song_id:
            continue
        title_m = _ROW_TITLE_RE.search(row)
        title = _strip_html(title_m.group(1)) if title_m else ""
        artist = ""
        artist_div_m = _ROW_ARTIST_DIV_RE.search(row)
        if artist_div_m:
            anchors = re.findall(r"<a\b[^>]*>(.*?)</a>", artist_div_m.group(1), re.S)
            names: list[str] = []
            for anchor in anchors:
                name = _strip_html(anchor)
                if name and name not in names:
                    names.append(name)
            artist = ", ".join(names)
        rows.append({
            "title": title,
            "artist": artist,
            "songId": song_id,
            "url": f"https://www.melon.com/song/detail.htm?songId={song_id}",
        })
    return rows


def _parse_detail_metadata(html_text: str) -> tuple[str, str]:
    """Parse the title and artist shown on a Melon song detail page."""
    title = ""
    title_m = _DETAIL_TITLE_RE.search(html_text)
    if title_m:
        fragment = re.sub(r"<strong\b[^>]*>.*?</strong>", "", title_m.group(1), flags=re.S | re.I)
        title = _strip_html(fragment)

    artist = ""
    artist_div_m = _DETAIL_ARTIST_DIV_RE.search(html_text)
    if artist_div_m:
        div_html = artist_div_m.group(1)
        anchors = _DETAIL_ARTIST_LINK_RE.findall(div_html)
        names: list[str] = []
        for anchor in anchors:
            name = _strip_html(anchor)
            if name and name not in names:
                names.append(name)
        if names:
            artist = ", ".join(names)
        else:
            artist = _strip_html(div_html)
    return title, artist


_BASE_URL = "https://www.melon.com"

_SEARCH_URL_PATTERNS = [
    "{base}/search/keyword/index.jsp?q={query}",
    "{base}/search/total/index.jsp?q={query}",
    "{base}/search/song/index.jsp?q={query}",
    "{base}/search/lyric/index.jsp?q={query}",
    "{base}/search/",
]

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
    "Referer": "https://www.melon.com/",
}


class UtanetFetcher(BaseFetcher):
    source_name = "melon"
    tiers = ('plain',)  # best-first native sync tiers (S=syllable W=word L=line P=plain)
    regions = ("KR",)
    scripts = ("hangul",)

    def __init__(self, timeout: float = 15.0):
        self.timeout = timeout

    async def fetch(self, artist: str, song: str, timestamps: bool = False) -> dict | None:
        """Extract lyrics for ``artist`` - ``song`` from Melon Music."""
        candidates = await self._search(artist, song)
        if not candidates:
            return None

        for cand in rank_candidates(artist, song, candidates, limit=3):
            result = await self._try_candidate(cand, artist, song)
            if result:
                return result

        return None

    async def _search(self, artist: str, song: str) -> list[dict[str, str]]:
        query = f"{song} {artist}"
        logger.info("[utanet_standalone] searching: %s", query)

        last_err: ProviderError | None = None
        for pattern in _SEARCH_URL_PATTERNS:
            url = pattern.format(base=_BASE_URL, query=query.replace(" ", "+"))
            try:
                candidates = await self._search_once(url, query)
                if candidates:
                    return candidates
            except ProviderError as exc:
                last_err = exc
                logger.debug("[utanet_standalone] search pattern failed %s: %s", url, exc)
                continue
        if last_err is not None:
            raise last_err

        logger.warning("[melon_standalone] all search patterns failed for: %s", query)
        return []

    async def _search_once(self, url: str, query: str) -> list[dict[str, str]]:
        resp = await self.http_get(url, headers=_HEADERS, allow_404=True)
        if resp.status_code == 404:
            return []

        html = resp.text
        if "페이지를 찾을 수 없습니다" in html or "Page not found" in html:
            return []

        try:
            tree = HTMLParser(html)
        except Exception:
            return []

        candidates = _parse_search_rows(html)
        if not candidates:
            # Minimal/anchor-only pages (and old keyword-search markup).
            for node in tree.css("a[href*='songId'], a[href*='goSongDetail']"):
                href = node.attributes.get("href", "")
                title = node.text().strip()
                if not title or not href:
                    continue

                song_id = _extract_song_id(href)
                if not song_id:
                    continue

                candidates.append({
                    "title": _clean_text(title),
                    "artist": "",
                    "songId": song_id,
                    "url": f"https://www.melon.com/song/detail.htm?songId={song_id}",
                })

        seen: set[str] = set()
        unique: list[dict[str, str]] = []
        for c in candidates:
            if c["songId"] not in seen and c.get("title"):
                seen.add(c["songId"])
                unique.append(c)
        if not unique:
            stripped = html.lstrip()
            low = stripped.lower()
            if stripped.startswith(("{", "[")):
                raise ProviderBadResponse(self.source_name, "Unexpected JSON response from Melon search")
            if ("<html" in low or "<!doctype" in low) and "melon" not in low:
                raise ProviderBadResponse(self.source_name, "Unexpected HTML error page from Melon search")
        return unique[:10]

    async def _try_candidate(
        self, cand: dict[str, str], artist: str, song: str
    ) -> dict | None:
        song_id = cand.get("songId")
        if not song_id:
            return None

        logger.info("[melon_standalone] trying candidate: %s (songId=%s)", cand.get("title"), song_id)

        url = f"https://www.melon.com/song/detail.htm?songId={song_id}"
        resp = await self.http_get(url, headers=_HEADERS, allow_404=True)
        if resp.status_code == 404:
            return None
        html = resp.text
        try:
            tree = HTMLParser(html)
        except Exception:
            return None

        lyric_el = tree.css_first("div.lyric")
        if not lyric_el:
            return None

        detail_title, detail_artist = _parse_detail_metadata(html)
        result_title = detail_title or cand.get("title") or ""
        result_artist = detail_artist or cand.get("artist") or ""

        lyric_text = lyric_el.text(separator="\n", strip=True)
        if not lyric_text:
            return None

        lines = [line.strip() for line in lyric_text.split("\n") if line.strip()]
        plain_text = "\n".join(lines)
        if not plain_text:
            return None
        if looks_like_html_garbage(plain_text):
            raise ProviderBadResponse("Melon returned HTML garbage instead of lyrics")

        return build_result(
            source="melon",
            artist=result_artist,
            title=result_title,
            lyrics=plain_text,
            has_timestamps=False,
            timed_lyrics=None,
            song_id=song_id,
            strategy="candidate_dom",
        )
