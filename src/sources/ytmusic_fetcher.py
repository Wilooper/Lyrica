"""
src/sources/ytmusic_fetcher.py

YouTube Music fetcher (line/plain via the youtubei JSON API).

  Search: POST https://music.youtube.com/youtubei/v1/search
  Watch:  POST https://music.youtube.com/youtubei/v1/next
  Lyrics: POST https://music.youtube.com/youtubei/v1/browse

No browser, no cookies, no auth. Self-contained: uses the shared pooled HTTP
client with the youtubei headers supplied per request.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from .base_fetcher import BaseFetcher, ProviderBadResponse, build_result
from .candidate_ranking import rank_candidates

logger = logging.getLogger("ytmusic_fetcher")

_WS_RE = re.compile(r"[^\S\n]+")  # horizontal whitespace only (keeps newlines)

_SEARCH_URL = "https://music.youtube.com/youtubei/v1/search"
_NEXT_URL = "https://music.youtube.com/youtubei/v1/next"
_BROWSE_URL = "https://music.youtube.com/youtubei/v1/browse"
_MAX_CANDIDATES = 3
_MAX_RESULTS = 5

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
        text = "".join(
            item.get("text", "") if isinstance(item, dict) else item
            for item in text
        )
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


def _extract_lyrics_from_json(json_obj: Any) -> tuple[str | None, list[dict] | None]:
    if json_obj is None:
        return None, None
    # Fast path: the canonical lyrics location (single run, embedded newlines).
    try:
        for section in (json_obj.get("contents", {}) or {}).get("sectionListRenderer", {}).get("contents", []) or []:
            shelf = (section or {}).get("musicDescriptionShelfRenderer") or {}
            fast_text = _clean_text((shelf.get("description") or {}).get("runs") or [])
            if fast_text:
                return fast_text, None
    except (AttributeError, TypeError):
        pass
    return None, None


class YTMusicFetcher(BaseFetcher):
    source_name = "ytmusic"
    tiers = ('plain',)  # best-first native sync tiers (S=syllable W=word L=line P=plain)

    async def _post(self, _client, url: str, body: dict):
        return await self.http_post(url, json=body, headers=_HEADERS, allow_404=True)

    async def _search(self, client, artist: str, song: str) -> list[dict]:
        body = {**_CTX, "query": f"{song} {artist}"}
        resp = await self._post(client, _SEARCH_URL, body)
        if resp is None or resp.status_code != 200:
            return []
        try:
            tabs = resp.json().get("contents", {}).get("tabbedSearchResultsRenderer", {}).get("tabs", [])
            shelf = tabs[0]["tabRenderer"]["content"]["sectionListRenderer"]["contents"]
        except (KeyError, IndexError, TypeError):
            return []

        candidates: list[dict] = []
        for item in shelf:
            mcsr = item.get("musicCardShelfRenderer", {})
            if mcsr:
                video_id = (
                    mcsr.get("videoId")
                    or (mcsr.get("onTap", {}).get("watchEndpoint", {}) or {}).get("videoId")
                )
                if not video_id:
                    for run in mcsr.get("title", {}).get("runs", []):
                        video_id = (run.get("navigationEndpoint", {}).get("watchEndpoint", {}) or {}).get("videoId")
                        if video_id:
                            break
                if not video_id:
                    continue
                title = "".join(r.get("text", "") for r in mcsr.get("title", {}).get("runs", []))
                artist_name = ""
                for run in mcsr.get("subtitle", {}).get("runs", []):
                    rt = run.get("text", "")
                    if rt and rt not in ("Song", " • "):
                        artist_name = rt
                        break
                browse_id = (mcsr.get("navigationEndpoint", {}).get("browseEndpoint", {}) or {}).get("browseId", "")
                candidates.append({"title": _clean_text(title), "artist": _clean_text(artist_name),
                                   "videoId": video_id, "browseId": browse_id})
                continue

            for list_item in item.get("itemSectionRenderer", {}).get("contents", []):
                mrlir = list_item.get("musicResponsiveListItemRenderer", {})
                if not mrlir:
                    continue
                nav = mrlir.get("navigationEndpoint", {})
                video_id = (nav.get("watchEndpoint", {}) or {}).get("videoId")
                if not video_id:
                    continue
                title = artist_name = ""
                for col in mrlir.get("flexColumns", []):
                    for run in col.get("text", {}).get("runs", []):
                        rt = run.get("text", "")
                        if rt:
                            if not title:
                                title = rt
                            elif not artist_name and rt not in ("Song", " • "):
                                artist_name = rt
                browse_id = (nav.get("browseEndpoint", {}) or {}).get("browseId", "")
                candidates.append({"title": _clean_text(title), "artist": _clean_text(artist_name),
                                   "videoId": video_id, "browseId": browse_id})

        seen, unique = set(), []
        for c in candidates:
            if c["videoId"] and c["videoId"] not in seen:
                seen.add(c["videoId"])
                unique.append(c)
        return unique[:_MAX_RESULTS]

    async def _lyrics_browse_id(self, client, video_id: str) -> str | None:
        resp = await self._post(client, _NEXT_URL, {**_CTX, "videoId": video_id})
        if resp is None or resp.status_code != 200:
            return None
        try:
            tabs = (resp.json().get("contents", {})
                    .get("singleColumnMusicWatchNextResultsRenderer", {})
                    .get("tabbedRenderer", {})
                    .get("watchNextTabbedResultsRenderer", {})
                    .get("tabs", []))
        except Exception:
            return None
        for tab in tabs:
            if not isinstance(tab, dict):
                continue
            tr = tab.get("tabRenderer", {})
            title_raw = tr.get("title", {})
            if isinstance(title_raw, dict):
                tab_title = "".join(r.get("text", "") for r in title_raw.get("runs", []) if isinstance(r, dict)).lower()
            else:
                tab_title = str(title_raw).lower()
            if "lyrics" not in tab_title:
                continue
            be = (tr.get("endpoint", {}) or {}).get("browseEndpoint", {})
            if isinstance(be, dict) and be.get("browseId"):
                return be["browseId"]
        return None

    async def fetch(self, artist: str, song: str, timestamps: bool = False) -> dict | None:
        """Fetch lyrics for ``artist`` - ``song`` from YouTube Music."""
        logger.info("[ytmusic_fetcher] searching: %s - %s", artist, song)

        candidates = await self._search(None, artist, song)
        for cand in rank_candidates(artist, song, candidates, limit=_MAX_CANDIDATES):
            browse_id = await self._lyrics_browse_id(None, cand["videoId"])
            if not browse_id:
                continue
            resp = await self._post(None, _BROWSE_URL, {**_CTX, "browseId": browse_id})
            if resp is None or resp.status_code != 200:
                continue
            try:
                data = resp.json()
            except Exception as exc:
                raise ProviderBadResponse(f"YTMusic invalid JSON: {exc}") from exc
            plain, timed = _extract_lyrics_from_json(data)
            if not plain:
                continue
            return build_result(
                source="ytmusic", artist=cand.get("artist") or "", title=cand.get("title") or "", lyrics=plain,
                has_timestamps=bool(timed), timed_lyrics=timed,
                videoId=cand["videoId"], strategy="candidate_network",
            )
        return None
