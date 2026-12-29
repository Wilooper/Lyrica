"""Naver VIBE provider (Korean, line-synced XML)."""

from __future__ import annotations

import re
from typing import Any

from src.providers.contract import (
    Candidate,
    CredentialSpec,
    Http,
    ProviderBadResponse,
    Query,
    RawLyrics,
)

_SEARCH_URL = "https://apis.naver.com/vibeWeb/musicapiweb/v4/search/track"
_LYRICS_URL = "https://apis.naver.com/vibeWeb/musicapiweb/lyric/{id}"
_CDATA_RE = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.S)
_HTML_ERR_RE = re.compile(r"<\s*(?:!doctype|html|head|body)\b", re.I)


def _tag_text(xml: str, tag: str) -> list[str]:
    out = []
    for m in re.finditer(rf"<{tag}>(.*?)</{tag}>", xml, re.S):
        val = m.group(1)
        cdata = _CDATA_RE.search(val)
        out.append(cdata.group(1) if cdata else val)
    return out


class VibeProvider:
    name = "vibe"
    sequence_id = 18
    tiers = frozenset({"line", "plain"})
    regions = ("KR",)
    scripts = ("hangul",)
    default_rpm = 20
    default_timeout_s = 15.0
    default_concurrency = 4
    proxy_default = True
    credentials: tuple[CredentialSpec, ...] = ()

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        resp = await http.get(
            _SEARCH_URL,
            params={"query": f"{query.song} {query.artist}".strip(), "start": "1", "display": "5"},
            allow_404=True,
        )
        if resp.status_code == 404:
            return []
        blocks = re.findall(r"<track>(.*?)</track>", resp.text, re.S)
        out: list[Candidate] = []
        if blocks:
            for block in blocks:
                ids = _tag_text(block, "trackId")
                if not ids:
                    continue
                titles = _tag_text(block, "trackTitle")
                artists = _tag_text(block, "artistName")
                out.append(
                    Candidate(
                        id=ids[0],
                        title=titles[0] if titles else "",
                        artists=(artists[0],) if artists and artists[0] else (),
                    )
                )
            return out

        ids = _tag_text(resp.text, "trackId")
        titles = _tag_text(resp.text, "trackTitle")
        artists = _tag_text(resp.text, "artistName")
        if not ids and _HTML_ERR_RE.search(resp.text[:512]):
            raise ProviderBadResponse("VIBE returned HTML error page instead of XML search results")
        if not ids and resp.text.strip().startswith("{"):
            raise ProviderBadResponse("VIBE returned unexpected JSON instead of XML search results")
        return [
            Candidate(
                id=tid,
                title=titles[i] if i < len(titles) else "",
                artists=(artists[i],) if i < len(artists) and artists[i] else (),
            )
            for i, tid in enumerate(ids)
        ]

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        resp = await http.get(_LYRICS_URL.format(id=candidate.id), allow_404=True)
        if resp.status_code == 404:
            return None

        raw = ""
        for block in _tag_text(resp.text, "lyric"):
            if "|" in block and ("#" in block or "\n" in block) and len(block) > len(raw):
                raw = block
        if not raw:
            cdata = _CDATA_RE.findall(resp.text)
            raw = max(cdata, key=len) if cdata else ""
        if not raw:
            return None

        timed: list[dict[str, Any]] = []
        for entry in raw.split("#"):
            entry = entry.strip()
            if not entry or "|" not in entry:
                continue
            ts, _, text = entry.partition("|")
            text = text.strip()
            if not text:
                continue
            try:
                start_ms = int(float(ts) * 1000)
            except ValueError:
                continue
            timed.append({"text": text, "start_time": start_ms, "end_time": start_ms + 4000, "id": f"vb_{len(timed)}"})
        for i, tl in enumerate(timed):
            if i + 1 < len(timed) and timed[i + 1]["start_time"] > tl["start_time"]:
                tl["end_time"] = timed[i + 1]["start_time"]

        if not timed:
            return None
        return RawLyrics(
            text="\n".join(t["text"] for t in timed),
            timed_lines=timed,
            tier="line",
            source_meta={"song_id": candidate.id},
        )
