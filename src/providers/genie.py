"""Genie provider (Korean, plain lyrics)."""

from __future__ import annotations

import html as _html
import re

from src.providers.contract import (
    Candidate,
    CredentialSpec,
    Http,
    ProviderBadResponse,
    Query,
    RawLyrics,
)

_SEARCH_URL = "https://www.genie.co.kr/search/searchSong"
_SONGINFO_URL = "https://www.genie.co.kr/detail/songInfo?xgnm={id}"
_ROW_RE = re.compile(r'<tr class="list" songid="(\d+)">(.*?)</tr>', re.S)
_TITLE_RE = re.compile(r'class="title ellipsis"[^>]*title="([^"]*)"', re.S)
_ARTIST_RE = re.compile(r'class="artist ellipsis"[^>]*>(.*?)</a>', re.S)
_PRE_RE = re.compile(r'<pre id="pLyrics">(.*?)</pre>', re.S)
_P_RE = re.compile(r"<p>(.*?)</p>", re.S)
_TAG_RE = re.compile(r"<[^>]+>")


def _clean(text: str) -> str:
    return re.sub(r"[ \t]+", " ", _html.unescape(_TAG_RE.sub("", text or ""))).strip()


def _looks_html_error(text: str) -> bool:
    if not text:
        return False
    low = text[:2048].lower()
    if "genie.co.kr" in low or "searchsong" in low:
        return False
    return ("<html" in low or "<!doctype" in low) and (
        "403" in low or "404" in low or "502" in low or "503" in low or "cloudflare" in low or "error" in low
    )


class GenieProvider:
    name = "genie"
    sequence_id = 20
    tiers = frozenset({"plain"})
    regions = ("KR",)
    scripts = ("hangul",)
    default_rpm = 20
    default_timeout_s = 15.0
    default_concurrency = 4
    proxy_default = True
    credentials: tuple[CredentialSpec, ...] = ()

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        resp = await http.get(
            _SEARCH_URL, params={"query": f"{query.song} {query.artist}".strip()}, allow_404=True
        )
        if resp.status_code == 404:
            return []
        out: list[Candidate] = []
        for sid, row in _ROW_RE.findall(resp.text):
            title_m = _TITLE_RE.search(row)
            artist_m = _ARTIST_RE.search(row)
            title = _clean(title_m.group(1)) if title_m else ""
            artist = _clean(artist_m.group(1)) if artist_m else ""
            out.append(
                Candidate(
                    id=sid,
                    title=title,
                    artists=(artist,) if artist else (),
                )
            )
            if len(out) >= 5:
                break
        if not out and _looks_html_error(resp.text):
            raise ProviderBadResponse("Genie returned HTML error page instead of search results")
        if not out and resp.text.strip().startswith("{"):
            raise ProviderBadResponse("Genie returned unexpected JSON instead of search HTML")
        return out

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        resp = await http.get(_SONGINFO_URL.format(id=candidate.id), allow_404=True)
        if resp.status_code == 404:
            return None
        pre = _PRE_RE.search(resp.text)
        if not pre:
            return None
        paragraphs = _P_RE.findall(pre.group(1))
        text = (
            "\n".join(_clean(p) for p in paragraphs if _clean(p))
            if paragraphs
            else _clean(pre.group(1))
        ).strip()
        if not text:
            return None
        return RawLyrics(text=text, tier="plain", source_meta={"song_id": candidate.id})
