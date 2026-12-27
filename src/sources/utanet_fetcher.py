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

import logging
import re

from selectolax.lexbor import LexborHTMLParser as HTMLParser

from .base_fetcher import BaseFetcher, ProviderBadResponse, ProviderError, build_result, looks_like_html_garbage

logger = logging.getLogger("utanet_fetcher")

_WS_RE = re.compile(r"\s+")


def _clean_text(text: str) -> str:
    return _WS_RE.sub(" ", text or "").strip()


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

        for cand in candidates[:3]:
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

        candidates: list[dict[str, str]] = []
        for node in tree.css("a[href*='songId'], a[href*='goSongDetail']"):
            href = node.attributes.get("href", "")
            title = node.text().strip()
            if not title or not href:
                continue

            song_id = None
            m = re.search(r"songId=(\d+)", href)
            if m:
                song_id = m.group(1)
            else:
                m = re.search(r"goSongDetail\(['\"](\d+)['\"]\)", href)
                if m:
                    song_id = m.group(1)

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
            if c["songId"] not in seen:
                seen.add(c["songId"])
                unique.append(c)
        if not unique:
            stripped = html.lstrip()
            low = stripped.lower()
            if stripped.startswith(("{", "[")):
                raise ProviderBadResponse(self.source_name, "Unexpected JSON response from Melon search")
            if ("<html" in low or "<!doctype" in low) and "melon" not in low:
                raise ProviderBadResponse(self.source_name, "Unexpected HTML error page from Melon search")
        return unique[:3]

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
            artist=cand.get("artist") or "",
            title=cand.get("title") or "",
            lyrics=plain_text,
            has_timestamps=False,
            timed_lyrics=None,
            song_id=song_id,
            strategy="candidate_dom",
        )
