"""
src/sources/lrclib_fetcher.py

Fetches synced or plain lyrics from LRCLIB (https://lrclib.net).

The hot path is a single ``/api/get`` request against the shared keep-alive
connection pool. ``/api/search`` is only used as a fallback, and its results
are scored so a wrong first hit is never selected blindly.
"""

from datetime import datetime, timezone

import httpx

from src.config import LRCLIB_API_URL
from src.core.verifier import score_candidate
from src.logger import get_logger
from .base_fetcher import BaseFetcher, get_http_client, parse_lrc

logger = get_logger("lrclib_fetcher")

_LRCLIB_SEARCH = LRCLIB_API_URL.rsplit("/", 1)[0] + "/search" if LRCLIB_API_URL.endswith("/get") else "https://lrclib.net/api/search"
_UA = "Lyrica/1.0 (https://github.com/Wilooper/Lyrica)"
_MIN_CANDIDATE_SCORE = 0.45
# Matches the verifier: beyond this a timed result is rejected as a different cut.
_DURATION_TOLERANCE_MS = 10_000


class LRCLIBFetcher(BaseFetcher):
    source_name = "lrclib"

    async def fetch(
        self,
        artist: str,
        song: str,
        timestamps: bool = True,
        proxy: str | None = None,
        duration_ms: int | None = None,
    ):
        """Fetch lyrics from LRCLIB.

        ``proxy`` is only used when explicitly supplied; the default path
        reuses the process-wide pooled client. ``duration_ms`` is the caller's
        known track length; it steers selection towards the matching recording
        (the verifier still has the final say).
        """
        logger.info("LRCLIB: fetching '%s – %s' (timestamps=%s)", artist, song, timestamps)
        if proxy:
            async with httpx.AsyncClient(
                proxy=proxy,
                timeout=httpx.Timeout(connect=5.0, read=15.0, write=5.0, pool=2.0),
                headers={"User-Agent": _UA},
                follow_redirects=True,
            ) as client:
                return await self._fetch_with_client(client, artist, song, timestamps, duration_ms=duration_ms)
        return await self._fetch_with_client(get_http_client(), artist, song, timestamps, duration_ms=duration_ms)

    async def _get(self, client: httpx.AsyncClient, params: dict) -> dict | None:
        """GET /api/get with one cheap retry for flaky keep-alive connections."""
        for attempt in range(2):
            try:
                response = await client.get(LRCLIB_API_URL, params=params)
                if response.status_code == 200:
                    data = response.json()
                    return data if isinstance(data, dict) else None
                if response.status_code in (400, 404):
                    return None
                logger.warning("LRCLIB get returned %s", response.status_code)
            except httpx.TimeoutException:
                logger.warning("LRCLIB get timed out (attempt %d)", attempt + 1)
            except httpx.HTTPError as exc:
                logger.warning("LRCLIB get transport error: %s", exc)
            except ValueError:
                return None
        return None

    async def _search(self, client: httpx.AsyncClient, artist: str, song: str) -> list:
        try:
            response = await client.get(
                _LRCLIB_SEARCH,
                params={"track_name": song, "artist_name": artist},
            )
            if response.status_code != 200:
                logger.warning("LRCLIB search returned %s", response.status_code)
                return []
            results = response.json()
            return results if isinstance(results, list) else []
        except (httpx.HTTPError, ValueError) as exc:
            logger.warning("LRCLIB search failed: %s", exc)
            return []

    @staticmethod
    def _delta_ms(record, expected_ms: int | None) -> int | None:
        """Distance between a record's duration (seconds) and the expected length."""
        if not expected_ms or not isinstance(record, dict):
            return None
        value = record.get("duration")
        if not isinstance(value, (int, float)) or value <= 0:
            return None
        return abs(int(float(value) * 1000) - expected_ms)

    def _rank(self, artist: str, song: str, candidates: list, duration_ms: int | None) -> list:
        """Return ``(score, candidate)`` best-first.

        The metadata score decides eligibility; the duration only breaks ties
        between versions of the same song, so a close recording wins.
        """
        ranked = []
        for candidate in candidates:
            if not isinstance(candidate, dict):
                continue
            score = score_candidate(artist, song, candidate)
            delta = self._delta_ms(candidate, duration_ms)
            penalty = 0.2 * min(delta, 30_000) / 30_000 if delta is not None else 0.0
            ranked.append((score - penalty, score, candidate))
        ranked.sort(key=lambda item: item[0], reverse=True)
        return [(score, candidate) for _adjusted, score, candidate in ranked]

    async def _from_search(
        self,
        client: httpx.AsyncClient,
        artist: str,
        song: str,
        duration_ms: int | None,
        *,
        only_close: bool = False,
    ) -> dict | None:
        """Search, rank, and return the best candidate's record.

        With ``only_close`` a candidate must be within the duration tolerance,
        which is how a wrong-length default pick gets replaced.
        """
        candidates = await self._search(client, artist, song)
        if not candidates:
            logger.info("LRCLIB: no results found")
            return None
        for score, candidate in self._rank(artist, song, candidates, duration_ms)[:3]:
            if score < _MIN_CANDIDATE_SCORE:
                break
            if only_close:
                delta = self._delta_ms(candidate, duration_ms)
                if delta is None or delta > _DURATION_TOLERANCE_MS:
                    continue
                if candidate.get("syncedLyrics") or candidate.get("plainLyrics"):
                    return candidate  # search results already carry the lyrics
            data = await self._get(
                client,
                {
                    "track_name": candidate.get("trackName") or song,
                    "artist_name": candidate.get("artistName") or artist,
                    "album_name": candidate.get("albumName"),
                    "duration": candidate.get("duration"),
                },
            )
            if data is not None:
                return data
        return None

    async def _fetch_with_client(
        self,
        client: httpx.AsyncClient,
        artist: str,
        song: str,
        timestamps: bool,
        duration_ms: int | None = None,
    ) -> dict | None:
        try:
            # ── Fast path: exact metadata lookup (one request) ───────────────
            base = {"track_name": song, "artist_name": artist}
            data = None
            if duration_ms:
                # LRCLIB matches the recording within a couple of seconds.
                data = await self._get(client, {**base, "duration": round(duration_ms / 1000)})
            if data is None:
                data = await self._get(client, base)

            # ── Fallback: search, score candidates, then fetch the best one ──
            if data is None:
                data = await self._from_search(client, artist, song, duration_ms)
            elif (self._delta_ms(data, duration_ms) or 0) > _DURATION_TOLERANCE_MS:
                # The default pick is a different cut. Look for a closer one;
                # if none exists keep it and let the verifier decide.
                data = await self._from_search(client, artist, song, duration_ms, only_close=True) or data

            if data is None:
                return None

            duration_ms = None
            if isinstance(data.get("duration"), (int, float)):
                duration_ms = int(float(data["duration"]) * 1000)

            synced = data.get("syncedLyrics")
            plain = data.get("plainLyrics")
            timed = parse_lrc(synced, duration_ms) if timestamps and synced else []

            if timed:
                # Keep the clean text alongside the timing data.
                lyrics = plain or "\n".join(entry["text"] for entry in timed)
            elif plain:
                lyrics = plain
            elif synced:
                # Plain request or unparseable LRC: strip the timestamp tags.
                parsed = parse_lrc(synced, duration_ms)
                lyrics = "\n".join(entry["text"] for entry in parsed) if parsed else synced
            else:
                logger.info("LRCLIB: no lyrics content in response")
                return None

            result = {
                "source": "lrclib",
                "artist": data.get("artistName"),
                "title": data.get("trackName"),
                "album": data.get("albumName"),
                "duration": data.get("duration"),
                "instrumental": data.get("instrumental", False),
                "lyrics": lyrics,
                "hasTimestamps": bool(timed),
                "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
            }
            if timed:
                result["timed_lyrics"] = timed

            logger.info("LRCLIB: success (hasTimestamps=%s)", result["hasTimestamps"])
            return result

        except Exception as e:
            logger.error("LRCLIB error: %s", e)
            return None
