"""Kuwo provider (Chinese, line-synced)."""

from __future__ import annotations

import html
import json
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

_SEARCH_URL = "https://search.kuwo.cn/r.s"
_LYRIC_URL = "https://m.kuwo.cn/newh5/singles/songinfoandlrc"
_HEADERS = {"Referer": "https://m.kuwo.cn/"}
_HTML_ERR_RE = re.compile(r"<\s*(?:!doctype|html|head|body)\b", re.I)


def _clean(text: str) -> str:
    text = html.unescape(text or "").replace("\u00a0", " ")
    text = re.sub(r"\\u([0-9a-fA-F]{4})", lambda m: chr(int(m.group(1), 16)), text)
    text = text.replace("\\&", "&").replace("\\/", "/")
    return re.sub(r"[ \t]+", " ", text).strip()


def _loads_jsonish(text: str) -> Any:
    s = (text or "").strip()
    if _HTML_ERR_RE.search(s[:512]):
        raise ProviderBadResponse("Kuwo returned HTML error page instead of JSON")
    try:
        return json.loads(s)
    except Exception:
        pass
    try:
        return json.loads(re.sub(r"(?<!\\)'", '"', s))
    except Exception as exc:
        raise ProviderBadResponse(f"Kuwo invalid JSON: {exc}") from exc


def _to_ms(value: Any) -> int | None:
    if value is None:
        return None
    try:
        return int(float(value) * 1000)
    except (TypeError, ValueError):
        return None


class KuwoProvider:
    name = "kuwo"
    sequence_id = 16
    tiers = frozenset({"line", "plain"})
    regions = ("CN",)
    scripts = ("han",)
    default_rpm = 20
    default_timeout_s = 15.0
    default_concurrency = 4
    proxy_default = True
    credentials: tuple[CredentialSpec, ...] = ()

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        params = {
            "all": f"{query.song} {query.artist}".strip(),
            "ft": "music",
            "itemset": "web_2013",
            "client": "kt",
            "pn": "0",
            "rn": "10",
            "rformat": "json",
            "encoding": "utf8",
        }
        resp = await http.get(_SEARCH_URL, params=params, headers=_HEADERS, allow_404=True)
        if resp.status_code == 404:
            return []
        data = _loads_jsonish(resp.text)
        out: list[Candidate] = []
        for s in (data.get("abslist", []) if isinstance(data, dict) else []):
            rid = s.get("DC_TARGETID") or str(s.get("MUSICRID", "")).replace("MUSIC_", "")
            if not rid:
                continue
            artist = _clean(s.get("ARTIST", ""))
            out.append(
                Candidate(
                    id=str(rid),
                    title=_clean(s.get("SONGNAME", "")),
                    artists=(artist,) if artist else (),
                    duration_ms=_to_ms(s.get("DURATION")),
                )
            )
        return out

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        resp = await http.get(
            _LYRIC_URL,
            params={"musicId": candidate.id, "httpsStatus": "1"},
            headers=_HEADERS,
            allow_404=True,
        )
        if resp.status_code == 404:
            return None
        try:
            data = resp.json().get("data") or {}
        except Exception:
            return None
        lrclist = data.get("lrclist") or []
        timed: list[dict[str, Any]] = []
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
            return None
        return RawLyrics(
            text="\n".join(t["text"] for t in timed),
            timed_lines=timed,
            tier="line",
            source_meta={"song_id": candidate.id},
        )
