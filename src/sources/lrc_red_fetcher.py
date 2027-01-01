"""
src/sources/lrc_red_fetcher.py

Lrc.red fetcher (line + word sync).

  Search: GET https://lrc.red/search.json?q=          -> hits[]
  Lyrics: GET https://lrc.red/s/{isrc}.song.json       -> {lines:[{text,begin,end,words}]}

``begin``/``end`` are in seconds; ``words`` is a list of word groups with
per-word timing. Self-contained: uses the shared pooled HTTP client.
"""

from __future__ import annotations

import logging
from urllib.parse import quote

from .base_fetcher import BaseFetcher, ProviderBadResponse, build_result
from .candidate_ranking import rank_candidates

logger = logging.getLogger("lrc_red_fetcher")

_SEARCH_URL = "https://lrc.red/search.json"
_LYRICS_URL = "https://lrc.red/s/{isrc}.song.json"
_MAX_CANDIDATES = 3


class LrcRedFetcher(BaseFetcher):
    source_name = "lrc_red"
    tiers = ('word', 'line', 'plain')  # best-first native sync tiers (S=syllable W=word L=line P=plain)
    not_found_is_404 = True
    cost_per_fetch = 2

    @staticmethod
    def _parse_lines(lyrics_data) -> tuple[list[str], list[dict]]:
        plain_lines: list[str] = []
        timed: list[dict] = []
        if isinstance(lyrics_data, dict) and lyrics_data.get("lines"):
            for i, line in enumerate(lyrics_data["lines"]):
                text = line.get("text", "")
                if not text:
                    continue
                plain_lines.append(text)
                begin = line.get("begin")
                if begin is None:
                    continue
                start_ms = int(float(begin) * 1000)
                end_ms = int(float(line["end"]) * 1000) if line.get("end") is not None else start_ms + 4000

                words = None
                raw_words = line.get("words")
                if raw_words:
                    wl = []
                    for group in raw_words:
                        for w in (group if isinstance(group, list) else [group]):
                            if not isinstance(w, dict) or not w.get("text") or w.get("begin") is None:
                                continue
                            wb = int(float(w["begin"]) * 1000)
                            we = int(float(w["end"]) * 1000) if w.get("end") is not None else wb + 500
                            wl.append({"text": w["text"], "start": wb, "end": we})
                    if wl:
                        words = wl

                entry = {"text": text, "start_time": start_ms, "end_time": end_ms, "id": f"lrc_{i}"}
                if words:
                    entry["words"] = words
                timed.append(entry)
        elif isinstance(lyrics_data, str) and lyrics_data:
            plain_lines = [lyrics_data]
        return plain_lines, timed

    async def fetch(self, artist: str, song: str, timestamps: bool = False) -> dict | None:
        """Fetch lyrics for ``artist`` - ``song`` from Lrc.red."""
        logger.info("[lrc_red_fetcher] searching: %s - %s", artist, song)

        resp = await self.http_get(_SEARCH_URL, params={"q": f"{song} {artist}"})
        if resp.status_code == 404:
            return None
        try:
            hits = resp.json().get("hits", [])
        except Exception as exc:
            raise ProviderBadResponse(f"Lrc.red invalid JSON: {exc}") from exc

        hits = [cand for cand in hits if isinstance(cand, dict) and cand.get("isrc")]
        for cand in rank_candidates(artist, song, hits, limit=_MAX_CANDIDATES):
            isrc = cand.get("isrc")
            if not isrc:
                continue
            lr = await self.http_get(_LYRICS_URL.replace("{isrc}", quote(str(isrc), safe="")), allow_404=True)
            if lr.status_code == 404:
                continue
            try:
                data = lr.json()
            except Exception:
                continue
            lyrics_data = data.get("lyrics") or data.get("text") or ""
            if not lyrics_data:
                continue
            plain_lines, timed = self._parse_lines(lyrics_data)
            plain_text = "\n".join(plain_lines) if plain_lines else None
            if not plain_text:
                continue

            duration_ms = None
            if cand.get("duration") is not None:
                try:
                    duration_ms = int(float(cand["duration"]) * 1000)
                except (TypeError, ValueError):
                    duration_ms = None

            return build_result(
                source="lrc_red", artist=cand.get("artist") or cand.get("artistName") or "", title=cand.get("title") or cand.get("name") or "", lyrics=plain_text,
                has_timestamps=bool(timed), timed_lyrics=timed or None,
                duration_ms=duration_ms, album=cand.get("album"), song_id=isrc,
                strategy="candidate_network",
            )
        return None
