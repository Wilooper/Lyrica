"""YouTube Music provider (line/plain via youtubei JSON API)."""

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

_WS_RE = re.compile(r"[^\S\n]+")
_SEARCH_URL = "https://music.youtube.com/youtubei/v1/search"
_NEXT_URL = "https://music.youtube.com/youtubei/v1/next"
_BROWSE_URL = "https://music.youtube.com/youtubei/v1/browse"
_HEADERS = {
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
    "Origin": "https://music.youtube.com",
    "Referer": "https://music.youtube.com/",
    "Content-Type": "application/json",
    "X-YouTube-Client-Name": "67",
    "X-YouTube-Client-Version": "1.20231204.01.00",
}
_CTX = {
    "context": {
        "client": {"clientName": "WEB_REMIX", "clientVersion": "1.20231204.01.00"},
        "user": {},
    }
}


def _clean_text(text: Any) -> str:
    if isinstance(text, list):
        text = "".join(item.get("text", "") if isinstance(item, dict) else str(item) for item in text)
    elif not isinstance(text, str):
        text = str(text)
    text = _WS_RE.sub(" ", text or "")
    out: list[str] = []
    for line in text.split("\n"):
        line = line.strip()
        if line == "" and (not out or out[-1] == ""):
            continue
        out.append(line)
    return "\n".join(out).strip()


def _extract_lyrics_from_json(json_obj: Any) -> str | None:
    if json_obj is None:
        return None
    try:
        for section in (json_obj.get("contents", {}) or {}).get("sectionListRenderer", {}).get("contents", []) or []:
            shelf = (section or {}).get("musicDescriptionShelfRenderer") or {}
            fast_text = _clean_text((shelf.get("description") or {}).get("runs") or [])
            if fast_text:
                return fast_text
    except (AttributeError, TypeError):
        pass
    return None


class YTMusicProvider:
    name = "ytmusic"
    sequence_id = 14
    tiers = frozenset({"line", "plain"})
    regions = ()
    scripts = ()
    default_rpm = 30
    default_timeout_s = 15.0
    default_concurrency = 4
    proxy_default = True
    credentials: tuple[CredentialSpec, ...] = ()

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        resp = await http.post(
            _SEARCH_URL, json={**_CTX, "query": f"{query.song} {query.artist}".strip()}, headers=_HEADERS, allow_404=True
        )
        if resp.status_code != 200:
            return []
        try:
            tabs = resp.json().get("contents", {}).get("tabbedSearchResultsRenderer", {}).get("tabs", [])
            shelf = tabs[0]["tabRenderer"]["content"]["sectionListRenderer"]["contents"]
        except (KeyError, IndexError, TypeError):
            return []

        seen: set[str] = set()
        out: list[Candidate] = []
        for item in shelf:
            mcsr = item.get("musicCardShelfRenderer", {})
            if mcsr:
                vid = mcsr.get("videoId") or (mcsr.get("onTap", {}).get("watchEndpoint", {}) or {}).get("videoId")
                if not vid:
                    for run in mcsr.get("title", {}).get("runs", []):
                        vid = (run.get("navigationEndpoint", {}).get("watchEndpoint", {}) or {}).get("videoId")
                        if vid:
                            break
                if vid and vid not in seen:
                    seen.add(vid)
                    title = _clean_text("".join(r.get("text", "") for r in mcsr.get("title", {}).get("runs", [])))
                    art = ""
                    for run in mcsr.get("subtitle", {}).get("runs", []):
                        rt = run.get("text", "")
                        if rt and rt not in ("Song", " • "):
                            art = _clean_text(rt)
                            break
                    out.append(Candidate(id=vid, title=title, artists=(art,) if art else ()))
                continue

            for list_item in item.get("itemSectionRenderer", {}).get("contents", []):
                mrlir = list_item.get("musicResponsiveListItemRenderer", {})
                if not mrlir:
                    continue
                nav = mrlir.get("navigationEndpoint", {})
                vid = (nav.get("watchEndpoint", {}) or {}).get("videoId")
                if not vid or vid in seen:
                    continue
                seen.add(vid)
                title = art = ""
                for col in mrlir.get("flexColumns", []):
                    for run in col.get("text", {}).get("runs", []):
                        rt = run.get("text", "")
                        if rt:
                            if not title:
                                title = _clean_text(rt)
                            elif not art and rt not in ("Song", " • "):
                                art = _clean_text(rt)
                out.append(Candidate(id=vid, title=title, artists=(art,) if art else ()))
        return out[:5]

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        resp_next = await http.post(
            _NEXT_URL, json={**_CTX, "videoId": candidate.id}, headers=_HEADERS, allow_404=True
        )
        if resp_next.status_code != 200:
            return None
        try:
            tabs = (
                resp_next.json()
                .get("contents", {})
                .get("singleColumnMusicWatchNextResultsRenderer", {})
                .get("tabbedRenderer", {})
                .get("watchNextTabbedResultsRenderer", {})
                .get("tabs", [])
            )
        except Exception:
            return None

        browse_id = None
        for tab in tabs:
            if not isinstance(tab, dict):
                continue
            tr = tab.get("tabRenderer", {})
            title_raw = tr.get("title", {})
            tab_title = (
                "".join(r.get("text", "") for r in title_raw.get("runs", []) if isinstance(r, dict)).lower()
                if isinstance(title_raw, dict)
                else str(title_raw).lower()
            )
            if "lyrics" not in tab_title:
                continue
            be = (tr.get("endpoint", {}) or {}).get("browseEndpoint", {})
            if isinstance(be, dict) and be.get("browseId"):
                browse_id = be["browseId"]
                break
        if not browse_id:
            return None

        resp_browse = await http.post(
            _BROWSE_URL, json={**_CTX, "browseId": browse_id}, headers=_HEADERS, allow_404=True
        )
        if resp_browse.status_code != 200:
            return None
        try:
            data = resp_browse.json()
        except Exception as exc:
            raise ProviderBadResponse(f"YTMusic invalid JSON: {exc}") from exc
        plain = _extract_lyrics_from_json(data)
        if not plain:
            return None
        return RawLyrics(text=plain, tier="plain", source_meta={"videoId": candidate.id})
