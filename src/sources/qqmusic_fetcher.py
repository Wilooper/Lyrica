"""
src/sources/qqmusic_fetcher.py

QQ Music fetcher (Chinese, line-synced LRC).

  Search: POST https://u.y.qq.com/cgi-bin/musicu.fcg  (DoSearchForQQMusicDesktop)
          GET  https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg  (reliable)
  Lyrics: GET  https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg

Self-contained: uses the shared pooled HTTP client, no external service layer.
"""

from __future__ import annotations

import logging

from .base_fetcher import BaseFetcher, ProviderBadResponse, build_result, looks_like_html_garbage, parse_lrc
from .candidate_ranking import rank_candidates

logger = logging.getLogger("qqmusic_fetcher")

_SMARTBOX_URL = "https://c.y.qq.com/splcloud/fcgi-bin/smartbox_new.fcg"
_MUSICU_URL = "https://u.y.qq.com/cgi-bin/musicu.fcg"
_LYRIC_URL = "https://c.y.qq.com/lyric/fcgi-bin/fcg_query_lyric_new.fcg"
_HEADERS = {"Referer": "https://y.qq.com/"}
_MAX_CANDIDATES = 3
_MAX_RESULTS = 5


class QQMusicFetcher(BaseFetcher):
    source_name = "qqmusic"
    tiers = ('line', 'plain')  # best-first native sync tiers (S=syllable W=word L=line P=plain)
    regions = ("CN",)
    scripts = ("han",)

    async def _search_smartbox(self, query: str) -> list[dict]:
        resp = await self.http_get(
            _SMARTBOX_URL, params={"key": query, "format": "json"}, headers=_HEADERS, allow_404=True
        )
        if resp.status_code == 404:
            return []
        if looks_like_html_garbage(resp.text):
            raise ProviderBadResponse("QQMusic smartbox returned HTML error page instead of JSON")
        try:
            items = resp.json().get("data", {}).get("song", {}).get("itemlist", [])
        except Exception as exc:
            raise ProviderBadResponse(f"QQMusic smartbox invalid JSON: {exc}") from exc
        out = []
        for s in items:
            if not s.get("mid"):
                continue
            out.append({"mid": s["mid"], "title": s.get("name", ""), "artist": s.get("singer", ""),
                        "album": "", "duration_ms": None})
        return out[:_MAX_RESULTS]

    async def _search_musicu(self, query: str) -> list[dict]:
        body = {
            "comm": {"ct": 19, "cv": 1859, "uin": "0"},
            "req": {"method": "DoSearchForQQMusicDesktop", "module": "music.search.SearchCgiService",
                    "param": {"num_per_page": _MAX_RESULTS, "page_num": 1, "query": query, "search_type": 0}},
        }
        resp = await self.http_post(_MUSICU_URL, json=body, headers=_HEADERS, allow_404=True)
        if resp.status_code == 404:
            return []
        if looks_like_html_garbage(resp.text):
            raise ProviderBadResponse("QQMusic musicu returned HTML error page instead of JSON")
        try:
            songs = resp.json().get("req", {}).get("data", {}).get("body", {}).get("song", {}).get("list", []) or []
        except Exception as exc:
            raise ProviderBadResponse(f"QQMusic musicu invalid JSON: {exc}") from exc
        out = []
        for s in songs:
            if not s.get("mid"):
                continue
            singers = " / ".join(x.get("name", "") for x in (s.get("singer") or []) if x.get("name"))
            interval = s.get("interval")
            out.append({"mid": s["mid"], "title": s.get("title") or s.get("name") or "", "artist": singers,
                        "album": (s.get("album") or {}).get("name", "") if isinstance(s.get("album"), dict) else "",
                        "duration_ms": int(float(interval) * 1000) if interval else None})
        return out

    async def fetch(self, artist: str, song: str, timestamps: bool = False) -> dict | None:
        """Fetch lyrics for ``artist`` - ``song`` from QQ Music."""
        query = f"{song} {artist}".strip()
        logger.info("[qqmusic_fetcher] searching: %s", query)

        candidates = await self._search_smartbox(query) or await self._search_musicu(query)
        for cand in rank_candidates(artist, song, candidates, limit=_MAX_CANDIDATES):
            resp = await self.http_get(
                _LYRIC_URL,
                params={"songmid": cand["mid"], "format": "json", "nobase64": "1", "g_tk": "5381"},
                headers=_HEADERS,
                allow_404=True,
            )
            if resp.status_code == 404:
                continue
            try:
                data = resp.json()
            except Exception:
                continue
            lrc = data.get("lyric") or ""
            if not lrc:
                continue
            timed = parse_lrc(lrc, cand.get("duration_ms"))
            plain = "\n".join(t["text"] for t in timed) if timed else None
            if not plain:
                continue
            return build_result(
                source="qqmusic", artist=cand.get("artist") or cand.get("artistName") or "", title=cand.get("title") or cand.get("name") or "", lyrics=plain,
                has_timestamps=bool(timed), timed_lyrics=timed or None,
                duration_ms=cand.get("duration_ms"), song_id=cand["mid"],
                album=cand.get("album") or None, strategy="candidate_network",
            )
        return None
