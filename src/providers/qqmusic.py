"""QQ Music provider (Chinese, line-synced LRC).

Implements ``src.providers.contract.Provider``: pure search + fetch/parse,
no quota, breaker, cache, proxy, or HTTP client ownership.
"""

from __future__ import annotations

import html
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

_SMARTBOX_URL = "https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg"
_MUSICU_URL = "https://u.y.qq.com/cgi-bin/musicu.fcg"
_LYRIC_URL = "https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg"
_HEADERS = {"Referer": "https://y.qq.com/"}
_MAX_RESULTS = 5
_HTML_RE = re.compile(r"<\s*(?:!doctype|html|head|body)\b", re.I)
_LRC_TS_RE = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")


def _looks_html(text: str) -> bool:
    return bool(text and _HTML_RE.search(text[:512]))


def _parse_lrc(lrc_text: str, duration_ms: int | None = None) -> list[dict[str, Any]]:
    rows: list[tuple[int, str]] = []
    for raw in html.unescape(lrc_text or "").splitlines():
        tags = list(_LRC_TS_RE.finditer(raw))
        if not tags:
            continue
        lyric = _LRC_TS_RE.sub("", raw).strip()
        if not lyric:
            continue
        for m in tags:
            ms = int(m.group(1)) * 60_000 + int(round(float(m.group(2)) * 1000))
            rows.append((ms, lyric))
    rows.sort(key=lambda item: item[0])
    out: list[dict[str, Any]] = []
    for i, (start, text) in enumerate(rows):
        end = rows[i + 1][0] if i + 1 < len(rows) else (duration_ms or start + 4000)
        out.append({"id": f"lrc_{i}", "text": text, "start_time": start, "end_time": max(start, end)})
    return out


def _split_artists(raw: str) -> tuple[str, ...]:
    if not raw:
        return ()
    parts = [p.strip() for p in re.split(r"\s*/\s*", raw) if p.strip()]
    return tuple(parts)


class QQMusicProvider:
    name = "qqmusic"
    sequence_id = 15
    tiers = frozenset({"line", "plain"})
    regions = ("CN",)
    scripts = ("han",)
    default_rpm = 20
    default_timeout_s = 15.0
    default_concurrency = 4
    proxy_default = True
    credentials: tuple[CredentialSpec, ...] = ()

    async def _search_smartbox(self, query_str: str, http: Http) -> list[Candidate]:
        resp = await http.get(
            _SMARTBOX_URL,
            params={"key": query_str, "format": "json"},
            headers=_HEADERS,
            allow_404=True,
        )
        if resp.status_code == 404:
            return []
        if _looks_html(resp.text):
            raise ProviderBadResponse("QQMusic smartbox returned HTML error page instead of JSON")
        try:
            items = resp.json().get("data", {}).get("song", {}).get("itemlist", [])
        except Exception as exc:
            raise ProviderBadResponse(f"QQMusic smartbox invalid JSON: {exc}") from exc
        out: list[Candidate] = []
        for s in items:
            mid = s.get("mid")
            if not mid:
                continue
            out.append(
                Candidate(
                    id=str(mid),
                    title=str(s.get("name") or ""),
                    artists=_split_artists(str(s.get("singer") or "")),
                    duration_ms=None,
                )
            )
        return out[:_MAX_RESULTS]

    async def _search_musicu(self, query_str: str, http: Http) -> list[Candidate]:
        body = {
            "comm": {"ct": 19, "cv": 1859, "uin": "0"},
            "req": {
                "method": "DoSearchForQQMusicDesktop",
                "module": "music.search.SearchCgiService",
                "param": {"num_per_page": _MAX_RESULTS, "page_num": 1, "query": query_str, "search_type": 0},
            },
        }
        resp = await http.post(_MUSICU_URL, json=body, headers=_HEADERS, allow_404=True)
        if resp.status_code == 404:
            return []
        if _looks_html(resp.text):
            raise ProviderBadResponse("QQMusic musicu returned HTML error page instead of JSON")
        try:
            songs = resp.json().get("req", {}).get("data", {}).get("body", {}).get("song", {}).get("list", []) or []
        except Exception as exc:
            raise ProviderBadResponse(f"QQMusic musicu invalid JSON: {exc}") from exc
        out: list[Candidate] = []
        for s in songs:
            mid = s.get("mid")
            if not mid:
                continue
            singers = tuple(str(x.get("name")) for x in (s.get("singer") or []) if x.get("name"))
            interval = s.get("interval")
            out.append(
                Candidate(
                    id=str(mid),
                    title=str(s.get("title") or s.get("name") or ""),
                    artists=singers,
                    duration_ms=int(float(interval) * 1000) if interval else None,
                )
            )
        return out

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        q_str = f"{query.song} {query.artist}".strip()
        return await self._search_smartbox(q_str, http) or await self._search_musicu(q_str, http)

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        resp = await http.get(
            _LYRIC_URL,
            params={"songmid": candidate.id, "format": "json", "nobase64": "1", "g_tk": "5381"},
            headers=_HEADERS,
            allow_404=True,
        )
        if resp.status_code == 404:
            return None
        try:
            data = resp.json()
        except Exception:
            return None
        lrc = data.get("lyric") or ""
        if not lrc:
            return None
        timed = _parse_lrc(lrc, candidate.duration_ms)
        plain = "\n".join(t["text"] for t in timed) if timed else ""
        if not plain:
            return None
        return RawLyrics(
            text=plain,
            timed_lines=timed,
            tier="line" if timed else "plain",
            source_meta={"song_id": candidate.id},
        )
