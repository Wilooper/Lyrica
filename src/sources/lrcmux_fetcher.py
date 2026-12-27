"""
src/sources/lrcmux_fetcher.py

Fetches Musixmatch lyrics from the lrcmux API (https://api.lrcmux.dev).
Utilizes lrcmux's aggregate interface to retrieve high-quality, synchronized
lyrics from Musixmatch without requiring a developer/user token.

Sync levels:
  - timestamps=True, word_level=False (default) → requests line-level sync (level=line)
  - timestamps=True, word_level=True            → requests word-level sync  (level=word)
  - timestamps=False                            → plain text only (no level restriction)
"""

from src.config import LRCMUX_API_URL
from src.logger import get_logger
from .base_fetcher import (
    BaseFetcher,
    ProviderBadResponse,
    build_result,
)

logger = get_logger("lrcmux_fetcher")

_UA = "Lyrica/1.0 (https://github.com/Wilooper/Lyrica)"


class LrcmuxFetcher(BaseFetcher):
    source_name = "lrcmux"
    tiers = ('word', 'line', 'plain')  # best-first native sync tiers (S=syllable W=word L=line P=plain)
    not_found_is_404 = True

    async def fetch(self, artist: str, song: str, timestamps: bool = False, word_level: bool = False, syllabus: bool = False):
        """
        Fetch lyrics from lrcmux (targeting the musixmatch source).

        Args:
            artist:     Artist name
            song:       Song title
            timestamps: If True, include synchronized timed lyrics
            word_level: If True (and timestamps=True), request word-level sync.
                        If False (default), request line-level sync.
        """
        url = f"{LRCMUX_API_URL.rstrip('/')}/get"

        params: dict = {
            "artist": artist,
            "title": song,
            "format": "json",
        }

        # Only restrict sync level when timestamps are requested
        if timestamps:
            params["level"] = "word" if word_level else "line"

        sync_label = ("word" if word_level else "line") if timestamps else "none"

        logger.info(f"Lrcmux: fetching '{artist} \u2013 {song}' (sync={sync_label})")
        resp = await self.http_get(url, params=params, headers={"User-Agent": _UA})
        if resp.status_code == 404:
            return None

        try:
            data = resp.json()
        except Exception as exc:
            raise ProviderBadResponse(f"Lrcmux invalid JSON: {exc}") from exc

        lines_data = data.get("lines") or []
        if not lines_data:
            logger.info("Lrcmux: no lyrics content in response")
            return None

        # ── Extract plain text + timed lyrics ────────────────────────
        plain_lines = []
        timed_lines = []

        for i, line in enumerate(lines_data):
            text = line.get("text") or ""
            plain_lines.append(text)

            start = line.get("start")
            end = line.get("end")

            if start is not None:
                timed_line = {
                    "text": text,
                    "start_time": start,
                    "end_time": end if end is not None else (start + 4000),
                    "id": f"lrc_{i}",
                }
                if line.get("words") is not None:
                    timed_line["words"] = line["words"]
                timed_lines.append(timed_line)

        plain_lyrics = "\n".join(plain_lines)
        if not plain_lyrics.strip():
            logger.info("Lrcmux: parsed lyrics content is empty")
            return None

        use_timed = timed_lines if (timestamps and timed_lines) else None

        track_info = data.get("track") or {}
        meta = data.get("meta") or {}
        metadata_echoed = not bool(track_info.get("artist")) or not bool(track_info.get("title"))

        extra: dict = {}
        if metadata_echoed:
            extra["metadata_echoed"] = True
            extra["unverified_metadata"] = True

        result = build_result(
            source="lrcmux",
            artist=track_info.get("artist") or artist,
            title=track_info.get("title") or song,
            lyrics=plain_lyrics,
            timed_lyrics=use_timed,
            has_timestamps=bool(use_timed),
            album=track_info.get("album"),
            duration=track_info.get("duration"),
            isrc=track_info.get("isrc"),
            sync_level=meta.get("level"),
            **extra,
        )

        logger.info(
            f"Lrcmux: success (hasTimestamps={result['hasTimestamps']}, "
            f"sync_level={meta.get('level', 'unknown')})"
        )
        return result
