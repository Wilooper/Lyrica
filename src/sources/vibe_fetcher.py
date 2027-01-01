"""
src/sources/vibe_fetcher.py

Naver VIBE fetcher (Korean, line-synced).

  Search: GET https://apis.naver.com/vibeWeb/musicapiweb/v4/search/track  (XML)
  Lyrics: GET https://apis.naver.com/vibeWeb/musicapiweb/lyric/{trackId}   (XML)

The lyrics payload is ``<lyric><![CDATA[ {sec}|{line}#{sec}|{line}#... ]]></lyric>``.

Self-contained: uses the shared pooled HTTP client, no external service layer.
"""

from __future__ import annotations

import logging
import re

from .base_fetcher import BaseFetcher, ProviderBadResponse, build_result, looks_like_html_garbage
from .candidate_ranking import rank_candidates

logger = logging.getLogger("vibe_fetcher")

_SEARCH_URL = "https://apis.naver.com/vibeWeb/musicapiweb/v4/search/track"
_LYRICS_URL = "https://apis.naver.com/vibeWeb/musicapiweb/lyric/{id}"
_MAX_CANDIDATES = 3
_MAX_RESULTS = 5

_CDATA_RE = re.compile(r"<!\[CDATA\[(.*?)\]\]>", re.S)


def _tag_text(xml: str, tag: str) -> list[str]:
    """Extract all <tag> values, unwrapping CDATA."""
    out = []
    for m in re.finditer(rf"<{tag}>(.*?)</{tag}>", xml, re.S):
        val = m.group(1)
        cdata = _CDATA_RE.search(val)
        out.append(cdata.group(1) if cdata else val)
    return out


class VibeFetcher(BaseFetcher):
    source_name = "vibe"
    tiers = ('line', 'plain')  # best-first native sync tiers (S=syllable W=word L=line P=plain)
    regions = ("KR",)
    scripts = ("hangul",)

    async def _search(self, artist: str, song: str) -> list[dict]:
        resp = await self.http_get(
            _SEARCH_URL,
            params={"query": f"{song} {artist}".strip(), "start": "1", "display": str(_MAX_RESULTS)},
            allow_404=True,
        )
        if resp.status_code == 404:
            return []
        # Parse per <track> block so a missing <artistName> never shifts later tracks.
        blocks = re.findall(r"<track>(.*?)</track>", resp.text, re.S)
        out: list[dict] = []
        if blocks:
            for block in blocks:
                ids = _tag_text(block, "trackId")
                if not ids:
                    continue
                titles = _tag_text(block, "trackTitle")
                artists = _tag_text(block, "artistName")
                out.append({
                    "id": ids[0],
                    "title": titles[0] if titles else "",
                    "artist": artists[0] if artists else "",
                })
            return out
        ids = _tag_text(resp.text, "trackId")
        titles = _tag_text(resp.text, "trackTitle")
        artists = _tag_text(resp.text, "artistName")
        if not ids and looks_like_html_garbage(resp.text):
            raise ProviderBadResponse("VIBE returned HTML error page instead of XML search results")
        if not ids and resp.text.strip().startswith("{"):
            raise ProviderBadResponse("VIBE returned unexpected JSON instead of XML search results")
        return [
            {"id": tid, "title": titles[i] if i < len(titles) else "", "artist": artists[i] if i < len(artists) else ""}
            for i, tid in enumerate(ids)
        ]

    async def fetch(self, artist: str, song: str, timestamps: bool = False) -> dict | None:
        """Fetch line-synced lyrics for ``artist`` - ``song`` from Naver VIBE."""
        logger.info("[vibe_fetcher] searching: %s - %s", artist, song)

        candidates = await self._search(artist, song)
        for cand in rank_candidates(artist, song, candidates, limit=_MAX_CANDIDATES):
            resp = await self.http_get(_LYRICS_URL.format(id=cand["id"]), allow_404=True)
            if resp.status_code == 404:
                continue

            raw = ""
            for block in _tag_text(resp.text, "lyric"):
                if "|" in block and ("#" in block or "\n" in block) and len(block) > len(raw):
                    raw = block
            if not raw:
                cdata = _CDATA_RE.findall(resp.text)
                raw = max(cdata, key=len) if cdata else ""
            if not raw:
                continue

            timed: list[dict] = []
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
                timed.append({"text": text, "start_time": start_ms, "end_time": start_ms + 4000,
                              "id": f"vb_{len(timed)}"})
            for i, tl in enumerate(timed):
                if i + 1 < len(timed) and timed[i + 1]["start_time"] > tl["start_time"]:
                    tl["end_time"] = timed[i + 1]["start_time"]

            if not timed:
                continue
            return build_result(
                source="vibe", artist=cand.get("artist") or cand.get("artistName") or "", title=cand.get("title") or cand.get("name") or "",
                lyrics="\n".join(t["text"] for t in timed),
                has_timestamps=True, timed_lyrics=timed,
                song_id=cand["id"], strategy="candidate_network",
            )
        return None
