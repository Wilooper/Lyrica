"""
src/sources/kuwo_fetcher.py

Kuwo fetcher (Chinese, line-synced).

  Search: GET http://search.kuwo.cn/r.s            -> abslist[]
  Lyrics: GET https://m.kuwo.cn/newh5/singles/songinfoandlrc?musicId=&httpsStatus=1

Self-contained: uses the shared pooled HTTP client, no external service layer.
"""

from __future__ import annotations

import html
import json
import logging
import re
from typing import Any

from .base_fetcher import BaseFetcher, ProviderBadResponse, build_result, looks_like_html_garbage

logger = logging.getLogger("kuwo_fetcher")

_SEARCH_URL = "https://search.kuwo.cn/r.s"
_LYRIC_URL = "https://m.kuwo.cn/newh5/singles/songinfoandlrc"
_HEADERS = {"Referer": "https://m.kuwo.cn/"}
_MAX_RESULTS = 10
_MAX_CANDIDATES = 8

_VARIANT_MARKERS = (
    "remix", "live", "cover", "instrumental", "karaoke", "伴奏", "现场",
    "混音", "完整版", "翻唱", "纯音乐", "dj",
)


def _clean(text: str) -> str:
    text = html.unescape(text or "").replace("\u00a0", " ")
    text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), text)
    text = text.replace("\\&", "&").replace("\\/", "/")
    return re.sub(r"[ \t]+", " ", text).strip()


def _loads_jsonish(text: str) -> Any:
    text = text.strip()
    if looks_like_html_garbage(text):
        raise ProviderBadResponse("Kuwo returned HTML error page instead of JSON")
    try:
        return json.loads(text)
    except Exception:
        pass
    try:
        return json.loads(re.sub(r"(?<!\\)'", '"', text))
    except Exception as exc:
        raise ProviderBadResponse(f"Kuwo invalid JSON: {exc}") from exc


def _to_ms(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(float(value) * 1000)
    except (TypeError, ValueError):
        return None


def _score(cand: dict, artist: str, song: str) -> int:
    title = (cand.get("title") or "").lower()
    singer = (cand.get("artist") or "").lower()
    want = (song or "").lower().strip()
    who = (artist or "").lower().strip()
    score = 100 if title == want else 60 if title.startswith(want) else 30 if want and want in title else 0
    if who and who in singer:
        score += 25
    elif who and singer:
        score -= 10
    return score - 40 * sum(m in title for m in _VARIANT_MARKERS)


class KuwoFetcher(BaseFetcher):
    source_name = "kuwo"
    tiers = ('line', 'plain')  # best-first native sync tiers (S=syllable W=word L=line P=plain)
    regions = ("CN",)
    scripts = ("han",)

    async def _search(self, artist: str, song: str) -> list[dict]:
        params = {"all": f"{song} {artist}".strip(), "ft": "music", "itemset": "web_2013", "client": "kt",
                  "pn": "0", "rn": str(_MAX_RESULTS), "rformat": "json", "encoding": "utf8"}
        resp = await self.http_get(_SEARCH_URL, params=params, headers=_HEADERS, allow_404=True)
        if resp.status_code == 404:
            return []
        data = _loads_jsonish(resp.text)
        out = []
        for s in (data.get("abslist", []) if isinstance(data, dict) else []):
            rid = s.get("DC_TARGETID") or str(s.get("MUSICRID", "")).replace("MUSIC_", "")
            if not rid:
                continue
            out.append({"rid": str(rid), "title": _clean(s.get("SONGNAME", "")),
                        "artist": _clean(s.get("ARTIST", "")), "album": _clean(s.get("ALBUM", "")),
                        "duration_ms": _to_ms(s.get("DURATION"))})
        return out

    async def fetch(self, artist: str, song: str, timestamps: bool = False) -> dict | None:
        """Fetch lyrics for ``artist`` - ``song`` from Kuwo."""
        logger.info("[kuwo_fetcher] searching: %s - %s", artist, song)

        candidates = await self._search(artist, song)
        candidates.sort(key=lambda c: _score(c, artist, song), reverse=True)

        for cand in candidates[:_MAX_CANDIDATES]:
            # httpsStatus=1 is required or the API answers "音乐查询失败".
            resp = await self.http_get(_LYRIC_URL, params={"musicId": cand["rid"], "httpsStatus": "1"},
                                     headers=_HEADERS, allow_404=True)
            if resp.status_code == 404:
                continue
            try:
                data = resp.json().get("data") or {}
            except Exception:
                continue
            lrclist = data.get("lrclist") or []
            timed: list[dict] = []
            for i, ln in enumerate(lrclist):
                text = _clean(ln.get("lineLyric", ""))
                if not text:
                    continue
                start_ms = _to_ms(ln.get("time")) or 0
                timed.append({"text": text, "start_time": start_ms, "end_time": start_ms + 4000, "id": f"kw_{i}"})
            for i, tl in enumerate(timed):
                if i + 1 < len(timed) and timed[i + 1]["start_time"] > tl["start_time"]:
                    tl["end_time"] = timed[i + 1]["start_time"]
            if not timed:
                continue
            return build_result(
                source="kuwo", artist=cand.get("artist") or cand.get("artistName") or "", title=cand.get("title") or cand.get("name") or "",
                lyrics="\n".join(t["text"] for t in timed),
                has_timestamps=True, timed_lyrics=timed,
                duration_ms=cand.get("duration_ms"), song_id=cand["rid"],
                album=cand.get("album") or None, strategy="candidate_network",
            )
        return None
