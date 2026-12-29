"""Melon Music provider (Korean, plain lyrics via selectolax)."""

from __future__ import annotations

import re

from src.providers.contract import (
    Candidate,
    CredentialSpec,
    Http,
    ProviderBadResponse,
    Query,
    RawLyrics,
)

try:
    from selectolax.lexbor import LexborHTMLParser as _HTMLParser
except ImportError:  # pragma: no cover - optional on Windows App Control
    _HTMLParser = None  # type: ignore[assignment,misc]

_BASE_URL = "https://www.melon.com"
_SEARCH_URL_PATTERNS = (
    "{base}/search/keyword/index.jsp?q={query}",
    "{base}/search/song/index.htm?q={query}",
)
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.8",
    "Referer": "https://www.melon.com/",
}
_WS_RE = re.compile(r"\s+")
_HTML_RE = re.compile(r"<\s*(?:!doctype|html|head|body)\b", re.I)


def _clean_text(text: str) -> str:
    return _WS_RE.sub(" ", text or "").strip()


class MelonProvider:
    name = "melon"
    sequence_id = 10
    tiers = frozenset({"plain"})
    regions = ("KR",)
    scripts = ("hangul",)
    default_rpm = 20
    default_timeout_s = 15.0
    default_concurrency = 4
    proxy_default = False
    credentials: tuple[CredentialSpec, ...] = ()

    async def _search_once(self, url: str, http: Http) -> list[Candidate]:
        if _HTMLParser is None:
            return []
        resp = await http.get(url, headers=_HEADERS, allow_404=True)
        if resp.status_code == 404:
            return []
        html_text = resp.text
        if "페이지를 찾을 수 없습니다" in html_text or "Page not found" in html_text:
            return []
        try:
            tree = _HTMLParser(html_text)
        except Exception:
            return []

        seen: set[str] = set()
        out: list[Candidate] = []
        for node in tree.css("a[href*='songId'], a[href*='goSongDetail']"):
            href = node.attributes.get("href", "")
            title = _clean_text(node.text())
            if not title or not href:
                continue
            m = re.search(r"songId=(\d+)", href) or re.search(r"goSongDetail\(['\"](\d+)['\"]\)", href)
            if not m:
                continue
            sid = m.group(1)
            if sid in seen:
                continue
            seen.add(sid)
            out.append(Candidate(id=sid, title=title, artists=()))
            if len(out) >= 3:
                break

        if not out:
            stripped = html_text.lstrip()
            low = stripped.lower()
            if stripped.startswith(("{", "[")):
                raise ProviderBadResponse("Unexpected JSON response from Melon search")
            if ("<html" in low or "<!doctype" in low) and "melon" not in low:
                raise ProviderBadResponse("Unexpected HTML error page from Melon search")
        return out

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        q_str = f"{query.song} {query.artist}".strip().replace(" ", "+")
        last_err: Exception | None = None
        for pattern in _SEARCH_URL_PATTERNS:
            url = pattern.format(base=_BASE_URL, query=q_str)
            try:
                cands = await self._search_once(url, http)
                if cands:
                    return cands
            except ProviderBadResponse as exc:
                last_err = exc
                continue
        if last_err is not None:
            raise last_err
        return []

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        if _HTMLParser is None:
            return None
        resp = await http.get(
            f"{_BASE_URL}/song/detail.htm?songId={candidate.id}",
            headers=_HEADERS,
            allow_404=True,
        )
        if resp.status_code == 404:
            return None
        try:
            tree = _HTMLParser(resp.text)
        except Exception:
            return None
        lyric_el = tree.css_first("div.lyric")
        if not lyric_el:
            return None
        lyric_text = lyric_el.text(separator="\n", strip=True)
        if not lyric_text:
            return None
        plain = "\n".join(ln.strip() for ln in lyric_text.split("\n") if ln.strip())
        if not plain:
            return None
        if _HTML_RE.search(plain[:512]):
            raise ProviderBadResponse("Melon returned HTML garbage instead of lyrics")
        return RawLyrics(text=plain, tier="plain", source_meta={"song_id": candidate.id})
