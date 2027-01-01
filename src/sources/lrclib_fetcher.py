"""
src/sources/lrclib_fetcher.py

Fetches synced or plain lyrics from LRCLIB (https://lrclib.net).

The hot path is a single ``/api/get`` request against the shared keep-alive
connection pool. ``/api/search`` is only used as a fallback, and its results
are scored so a wrong first hit is never selected blindly.

Sync levels, richest first:
  * word  — from ``lyricsfile`` (Lyricsfile YAML, ``lines[].words``) when the
            record reports ``hasWordSync``; requested with ``word_level=True``.
  * line  — from ``syncedLyrics`` (LRC timestamps).
  * plain — ``plainLyrics`` (unsynced text).
"""

from datetime import datetime, timezone

import httpx

try:  # Lyricsfile YAML needs pyyaml; degrade to line sync if unavailable.
    import yaml as _yaml
except ImportError:  # pragma: no cover - depends on the environment
    _yaml = None

from src.config import LRCLIB_API_URL
from src.core.verifier import score_candidate
from src.logger import get_logger
from .base_fetcher import (
    BaseFetcher,
    ProviderBadResponse,
    ProviderConnectError,
    ProviderError,
    ProviderHTTPError,
    ProviderRateLimited,
    ProviderTimeout,
    _parse_retry_after,
    parse_lrc,
)

logger = get_logger("lrclib_fetcher")

_LRCLIB_SEARCH = LRCLIB_API_URL.rsplit("/", 1)[0] + "/search" if LRCLIB_API_URL.endswith("/get") else "https://lrclib.net/api/search"
_UA = "Lyrica/1.0 (https://github.com/Wilooper/Lyrica)"
_MIN_CANDIDATE_SCORE = 0.45
# Matches the verifier: beyond this a timed result is rejected as a different cut.
_DURATION_TOLERANCE_MS = 10_000


def _parse_lyricsfile_words(lyricsfile: str) -> list[dict]:
    """Parse a Lyricsfile YAML into timed line dicts carrying word timing.

    Returns ``[]`` when pyyaml is unavailable or nothing usable is found, so
    the caller falls back to line-level LRC.
    """
    if not lyricsfile or _yaml is None:
        return []
    try:
        doc = _yaml.safe_load(lyricsfile)
    except Exception as exc:
        logger.warning("LRCLIB: lyricsfile YAML parse error: %s", exc)
        return []
    if not isinstance(doc, dict):
        return []

    out: list[dict] = []
    for i, line in enumerate(doc.get("lines") or []):
        if not isinstance(line, dict):
            continue
        start_raw = line.get("start_ms")
        if start_raw is None:
            continue
        start = int(start_raw)
        end_raw = line.get("end_ms")
        end = int(end_raw) if end_raw is not None else start + 4000

        words_in = line.get("words") or []
        words: list[dict] = []
        for j, w in enumerate(words_in):
            if not isinstance(w, dict) or w.get("start_ms") is None:
                continue
            w_start = int(w["start_ms"])
            if w.get("end_ms") is not None:
                w_end = int(w["end_ms"])
            else:
                nxt = words_in[j + 1].get("start_ms") if j + 1 < len(words_in) and isinstance(words_in[j + 1], dict) else None
                w_end = int(nxt) if nxt is not None else end
            words.append({"text": str(w.get("text") or ""), "start": w_start, "end": w_end})

        text = str(line.get("text") or "").strip() or "".join(w["text"] for w in words).strip()
        if not text and not words:
            continue
        entry = {"text": text, "start_time": start, "end_time": end, "id": f"lrclib_{i}"}
        if words:
            entry["words"] = words
        out.append(entry)
    return out


class LRCLIBFetcher(BaseFetcher):
    source_name = "lrclib"
    tiers = ('word', 'line', 'plain')  # best-first native sync tiers (S=syllable W=word L=line P=plain)
    not_found_is_404 = True

    async def fetch(
        self,
        artist: str,
        song: str,
        timestamps: bool = True,
        proxy: str | None = None,
        duration_ms: int | None = None,
        word_level: bool = False,
    ):
        """Fetch lyrics from LRCLIB.

        ``proxy`` is only used when explicitly supplied; the default path
        reuses the process-wide pooled client. ``duration_ms`` is the caller's
        known track length; it steers selection towards the matching recording
        (the verifier still has the final say). ``word_level`` asks for
        word-timed lyrics from the Lyricsfile when the record has them.
        """
        logger.info("LRCLIB: fetching '%s – %s' (timestamps=%s, word=%s)", artist, song, timestamps, word_level)
        return await self._fetch_with_client(None, artist, song, timestamps, duration_ms=duration_ms, word_level=word_level)

    async def _get(self, client: httpx.AsyncClient | None, params: dict) -> dict | None:
        """GET /api/get with one retry for timeouts, connection errors, and 5xx."""
        last_err: ProviderError | None = None
        for attempt in range(2):
            try:
                response = await self.http_get(
                    LRCLIB_API_URL,
                    params=params,
                    headers={"User-Agent": _UA},
                    allow_404=True,
                )
                if response.status_code == 200:
                    data = response.json()
                    return data if isinstance(data, dict) else None
                if response.status_code in (400, 404):
                    return None
                if response.status_code == 429:
                    raise ProviderRateLimited(_parse_retry_after(response.headers.get("Retry-After")))
                if response.status_code >= 500:
                    last_err = ProviderHTTPError(response.status_code)
                    if attempt == 0:
                        logger.warning("LRCLIB get HTTP %d (attempt %d)", response.status_code, attempt + 1)
                    continue
                raise ProviderHTTPError(response.status_code)
            except ProviderRateLimited:
                raise
            except ProviderHTTPError as exc:
                if exc.status < 500:
                    raise
                last_err = exc
                if attempt == 0:
                    logger.warning("LRCLIB get HTTP %d (attempt %d)", exc.status, attempt + 1)
            except ProviderTimeout as exc:
                last_err = exc
                logger.warning("LRCLIB get timed out (attempt %d)", attempt + 1)
            except ProviderConnectError as exc:
                last_err = exc
                logger.warning("LRCLIB get transport error: %s", exc)
            except ProviderError:
                raise
            except httpx.TimeoutException as exc:
                last_err = ProviderTimeout(str(exc))
                logger.warning("LRCLIB get timed out (attempt %d)", attempt + 1)
            except httpx.TransportError as exc:
                last_err = ProviderConnectError(str(exc))
                logger.warning("LRCLIB get transport error: %s", exc)
            except ValueError as exc:
                raise ProviderBadResponse(f"LRCLIB invalid JSON: {exc}") from exc
        if last_err is not None:
            raise last_err
        return None

    async def _search(self, client: httpx.AsyncClient | None, artist: str, song: str) -> list:
        try:
            response = await self.http_get(
                _LRCLIB_SEARCH,
                params={"track_name": song, "artist_name": artist},
                headers={"User-Agent": _UA},
                allow_404=True,
            )
            if response.status_code in (400, 404):
                return []
            if response.status_code == 429:
                raise ProviderRateLimited(_parse_retry_after(response.headers.get("Retry-After")))
            if response.status_code >= 400:
                raise ProviderHTTPError(response.status_code)
            results = response.json()
            return results if isinstance(results, list) else []
        except ProviderError:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderTimeout(str(exc)) from exc
        except httpx.TransportError as exc:
            raise ProviderConnectError(str(exc)) from exc
        except ValueError as exc:
            raise ProviderBadResponse(f"LRCLIB search invalid JSON: {exc}") from exc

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
        client: httpx.AsyncClient | None,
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
        client: httpx.AsyncClient | None,
        artist: str,
        song: str,
        timestamps: bool,
        duration_ms: int | None = None,
        word_level: bool = False,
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
            lyricsfile = data.get("lyricsfile")

            # ── Pick the richest sync level ─────────────────────────────────
            timed: list = []
            sync_level = None
            if timestamps and word_level and data.get("hasWordSync") and lyricsfile:
                timed = _parse_lyricsfile_words(lyricsfile)
                if timed:
                    sync_level = "word"
            if not timed and timestamps and synced:
                timed = parse_lrc(synced, duration_ms)
                if timed:
                    sync_level = "line"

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
            if data.get("id") is not None:
                result["song_id"] = str(data["id"])
            if timed:
                result["timed_lyrics"] = timed
            if sync_level:
                result["sync_level"] = sync_level

            logger.info("LRCLIB: success (hasTimestamps=%s, sync_level=%s)", result["hasTimestamps"], sync_level)
            return result

        except ProviderError:
            raise
        except Exception as e:
            logger.error("LRCLIB error: %s", e)
            raise ProviderError(f"LRCLIB error: {e}") from e

    async def fetch_by_id(
        self,
        track_id: str,
        artist: str = "",
        song: str = "",
        timestamps: bool = False,
        word_level: bool = False,
        **kwargs,
    ) -> dict | None:
        if not track_id:
            return None
        base_url = LRCLIB_API_URL.rstrip("/")
        resp = await self.http_get(f"{base_url}/{track_id}", allow_404=True)
        if resp.status_code == 404:
            return None
        try:
            data = resp.json()
        except Exception as exc:
            raise ProviderBadResponse(f"LRCLIB fetch_by_id invalid JSON: {exc}") from exc
        if not isinstance(data, dict):
            return None
        duration_ms = int(float(data["duration"]) * 1000) if isinstance(data.get("duration"), (int, float)) else None
        synced = data.get("syncedLyrics")
        plain = data.get("plainLyrics")
        lyricsfile = data.get("lyricsfile")
        timed: list = []
        sync_level = None
        if timestamps and word_level and data.get("hasWordSync") and lyricsfile:
            timed = _parse_lyricsfile_words(lyricsfile)
            if timed:
                sync_level = "word"
        if not timed and timestamps and synced:
            timed = parse_lrc(synced, duration_ms)
            if timed:
                sync_level = "line"
        if timed:
            lyrics = plain or "\n".join(entry["text"] for entry in timed)
        elif plain:
            lyrics = plain
        elif synced:
            parsed = parse_lrc(synced, duration_ms)
            lyrics = "\n".join(entry["text"] for entry in parsed) if parsed else synced
        else:
            return None
        res = {
            "source": "lrclib",
            "song_id": str(data.get("id") or track_id),
            "artist": data.get("artistName") or artist,
            "title": data.get("trackName") or song,
            "album": data.get("albumName"),
            "duration": data.get("duration"),
            "instrumental": data.get("instrumental", False),
            "lyrics": lyrics,
            "hasTimestamps": bool(timed),
            "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
        }
        if timed:
            res["timed_lyrics"] = timed
        if sync_level:
            res["sync_level"] = sync_level
        return res
