"""PetitLyrics provider (Japanese, plain lyrics)."""

from __future__ import annotations

import html
import re

from src.providers.contract import (
    Candidate,
    CredentialSpec,
    Http,
    ProviderBadResponse,
    Query,
    RawLyrics,
)

_SEARCH_URL = "https://petitlyrics.com/search_lyrics"
_LYRICS_URL = "https://petitlyrics.com/lyrics/{id}"
_LINK_RE = re.compile(r'href="(/lyrics/\d+)"[^>]*>(.*?)</a>', re.S)
_CANVAS_RE = re.compile(r'<canvas[^>]*id="lyrics"[^>]*>(.*?)</canvas>', re.S)
_TAG_RE = re.compile(r"<[^>]+>")
_HTML_ERR_RE = re.compile(r"<\s*(?:!doctype|html|head|body)\b", re.I)


def _looks_html_error(text: str) -> bool:
    if not text:
        return False
    low = text[:2048].lower()
    if "petitlyrics" in low or "search_lyrics" in low:
        return False
    return ("<html" in low or "<!doctype" in low) and (
        "403" in low or "404" in low or "502" in low or "503" in low or "cloudflare" in low or "error" in low
    )


class PetitLyricsProvider:
    name = "petitlyrics"
    sequence_id = 17
    tiers = frozenset({"plain"})
    regions = ("JP",)
    scripts = ("kana", "han")
    default_rpm = 20
    default_timeout_s = 15.0
    default_concurrency = 4
    proxy_default = True
    credentials: tuple[CredentialSpec, ...] = ()

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        resp = await http.get(
            _SEARCH_URL, params={"title": query.song, "artist": query.artist}, allow_404=True
        )
        if resp.status_code == 404:
            return []
        seen: set[str] = set()
        out: list[Candidate] = []
        for href, title_html in _LINK_RE.findall(resp.text):
            lid = href.rsplit("/", 1)[-1]
            if lid in seen:
                continue
            seen.add(lid)
            title = html.unescape(_TAG_RE.sub("", title_html)).strip()
            out.append(Candidate(id=lid, title=title, artists=()))
            if len(out) >= 5:
                break
        if not out and _looks_html_error(resp.text):
            raise ProviderBadResponse("PetitLyrics returned HTML error page instead of search results")
        if not out and resp.text.strip().startswith("{"):
            raise ProviderBadResponse("PetitLyrics returned unexpected JSON instead of search HTML")
        return out

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        resp = await http.get(_LYRICS_URL.format(id=candidate.id), allow_404=True)
        if resp.status_code == 404:
            return None
        m = _CANVAS_RE.search(resp.text)
        if not m:
            return None
        text = html.unescape(m.group(1)).replace("\r\n", "\n").replace("\r", "\n")
        plain = "\n".join(ln.strip() for ln in text.split("\n") if ln.strip()).strip()
        if not plain:
            return None
        if _HTML_ERR_RE.search(plain[:512]):
            raise ProviderBadResponse("PetitLyrics returned HTML garbage instead of lyrics")
        return RawLyrics(text=plain, tier="plain", source_meta={"song_id": candidate.id})
