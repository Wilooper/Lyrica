"""
src/sources/kugou_fetcher.py

Kugou Music lyrics fetcher — standalone service.

Reverse-engineered from Kugou Music's public API. Uses httpx — no browser,
no cookies, fully unauthenticated. Fast, lightweight, concurrent-friendly.

Endpoints (reverse-engineered from community sources):

1. Search:  GET https://mobileservice.kugou.com/api/v3/lyric/search
   Params: version=9108, highlight=1, keyword={query}, plat=0, pagesize=20,
           area_code=1, page=1, with_res_tag=1
   Returns JSON with data.info[] containing hash, filename, singername,
   album_name, duration.

2. Lyric search: GET https://krcs.kugou.com/search
   Params: ver=1, man=yes, client=mobi, keyword=, duration=, hash={hash},
           album_audio_id=
   Returns JSON with candidates[] containing id, accesskey.

3. Lyric download: GET https://lyrics.kugou.com/download
   Params: ver=1, client=pc, id={candidate_id}, accesskey={accesskey},
           fmt=krc, charset=utf8
   Returns base64-encoded KRC content (4-byte "krc1" header + zlib-compressed,
   then XOR-encrypted with 16-byte key).

No user cookies required. Works in fully unauthenticated mode.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import zlib
from typing import Any

import httpx

from .base_fetcher import BaseFetcher, ProviderBadResponse, build_result
from .candidate_ranking import rank_candidates

logger = logging.getLogger("kugou_fetcher")

_WS_RE = re.compile(r"\s+")

_KRC_HEADER = b"krc1"
_KRC_XOR_KEY = bytes([0x40, 0x47, 0x61, 0x77, 0x5E, 0x32, 0x74, 0x47, 0x51, 0x36, 0x31, 0x2D, 0xCE, 0xD2, 0x6E, 0x69])


def _clean_text(text: str) -> str:
    return _WS_RE.sub(" ", text or "").strip()


def _xor_decrypt(data: bytes, key: bytes) -> bytes:
    return bytes(b ^ key[i % len(key)] for i, b in enumerate(data))


def _decrypt_krc(content_b64: str) -> str:
    try:
        cleaned = "".join(content_b64.split())
        pad = (-len(cleaned)) % 4
        if pad:
            cleaned += "=" * pad
        raw = base64.b64decode(cleaned)
        if raw[:4] == _KRC_HEADER:
            raw = raw[4:]
        raw = _xor_decrypt(raw, _KRC_XOR_KEY)
        return zlib.decompress(raw).decode("utf-8", errors="replace")
    except Exception as exc:
        raise ProviderBadResponse(f"Kugou invalid KRC payload: {exc}") from exc


def _kugou_match_title(filename: str, singer: str) -> str:
    """Extract the song title from Kugou's ``filename`` for matching.

    Kugou search rows usually set ``filename`` to ``"Artist - Title"`` (and
    sometimes ``"Title - Artist"``), while the output result title keeps the
    original filename.  Matching only on the title portion avoids comparing
    the requested song against the artist prefix.
    """
    title = _clean_text(filename)
    artist = _clean_text(singer)
    if not title or not artist:
        return title
    prefix = artist + " - "
    if title.lower().startswith(prefix.lower()):
        extracted = title[len(prefix):].strip()
        return extracted or title
    suffix = " - " + artist
    if title.lower().endswith(suffix.lower()):
        extracted = title[:-len(suffix)].strip()
        return extracted or title
    return title


def _rank_kugou_candidates(
    artist: str, song: str, candidates: list[dict[str, Any]], *, limit: int = 3
) -> list[dict[str, Any]]:
    if not candidates:
        return []
    proxies: list[dict[str, Any]] = []
    for cand in candidates:
        proxy = dict(cand)
        title = _kugou_match_title(str(cand.get("title") or ""), str(cand.get("artist") or ""))
        if title:
            proxy["song"] = title
        proxies.append(proxy)
    ranked = rank_candidates(artist, song, proxies, limit=limit)
    if not ranked:
        # Search metadata can be incomplete for Kugou; preserve the old
        # first-hit behaviour so the verifier can still judge it.
        ranked = [dict(cand) for cand in candidates[:limit]]
    for cand in ranked:
        cand.pop("song", None)
    return ranked


def _parse_krc(krc_text: str) -> tuple[str | None, list[dict[str, Any]] | None]:
    """Parse KRC-format lyric text into (plain_text, timed_lines).

    KRC format: [start_ms,duration_ms]<word_start_ms,word_dur_ms,0>word_text...
    """
    if not krc_text:
        return None, None

    timed_lines: list[dict[str, Any]] = []
    plain_lines: list[str] = []

    _LRC_TAG_RE = re.compile(r"^\[(\d+),(\d+)\](.*)$")
    _KRC_WORD_RE = re.compile(r"<(\d+),(\d+),0>(.*?)(?=<|$)")

    for raw_line in krc_text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue

        line_m = _LRC_TAG_RE.match(line)
        if not line_m:
            continue

        line_start_ms = int(line_m.group(1))
        line_duration_ms = int(line_m.group(2))
        line_end_ms = line_start_ms + line_duration_ms
        remaining = line_m.group(3)

        words: list[dict[str, Any]] = []
        plain_parts: list[str] = []

        for wm in _KRC_WORD_RE.finditer(remaining):
            word_start = line_start_ms + int(wm.group(1))
            word_dur = int(wm.group(2))
            word_text = wm.group(3)
            word_end = word_start + word_dur

            if word_text:
                words.append({"text": word_text, "start": word_start, "end": word_end})
                plain_parts.append(word_text)

        plain_text_line = "".join(plain_parts)
        if not plain_text_line.strip():
            continue

        plain_lines.append(plain_text_line)
        timed_lines.append({
            "text": plain_text_line,
            "start_time": line_start_ms,
            "end_time": line_end_ms,
            "id": f"kg_{len(timed_lines)}",
            "words": words if words else None,
        })

    plain_text = "\n".join(plain_lines) if plain_lines else None
    if plain_text is None and timed_lines:
        plain_text = "\n".join(t["text"] for t in timed_lines)

    return plain_text, (timed_lines if timed_lines else None)


class KugouFetcher(BaseFetcher):
    source_name = "kugou"
    tiers = ('word', 'line', 'plain')  # best-first native sync tiers (S=syllable W=word L=line P=plain)
    regions = ("CN",)
    scripts = ("han",)

    def __init__(self, timeout: float = 15.0):
        self.timeout = timeout

    @staticmethod
    def _kg_headers() -> dict[str, str]:
        return {
            "User-Agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
            "Referer": "https://www.kugou.com/",
            "Origin": "https://www.kugou.com",
            "Accept": "application/json, text/plain, */*",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }

    async def fetch(self, artist: str, song: str, timestamps: bool = False) -> dict | None:
        """Fetch lyrics for ``artist`` - ``song`` from Kugou Music."""
        candidates = _rank_kugou_candidates(artist, song, await self._search(artist, song))
        if not candidates:
            return None

        for cand in candidates[:3]:
            result = await self._try_candidate(cand, artist, song)
            if result:
                return result

        return None

    async def _search(self, artist: str, song: str) -> list[dict[str, Any]]:
        query = f"{song} {artist}".strip()
        params = {
            "version": "9108",
            "highlight": "1",
            "keyword": query,
            "plat": "0",
            "pagesize": "20",
            "area_code": "1",
            "page": "1",
            "with_res_tag": "1",
        }
        logger.info("[kugou_fetcher] searching: %s", query)

        resp = await self.http_get(
            "https://mobileservice.kugou.com/api/v3/lyric/search",
            params=params,
            headers=self._kg_headers(),
            allow_404=True,
        )
        if resp.status_code == 404:
            return []
        data = _parse_json_response(resp)

        info_list = data.get("data", {}).get("info", [])
        if not info_list:
            return []

        candidates: list[dict[str, Any]] = []
        for item in info_list:
            file_hash = item.get("hash") or item.get("filehash")
            title = item.get("filename") or item.get("songname") or ""
            singer = item.get("singername") or item.get("artist") or ""
            album = item.get("album_name") or item.get("albumname") or ""
            duration = item.get("duration")

            if not file_hash or not title:
                continue

            candidates.append({
                "title": _clean_text(title),
                "artist": _clean_text(singer),
                "songId": file_hash,
                "album": _clean_text(album),
                "duration_ms": _ms_from_optional(duration),
                "url": f"https://www.kugou.com/song/#/hash/{file_hash}",
            })

        seen: set[str] = set()
        unique: list[dict[str, Any]] = []
        for c in candidates:
            if c["songId"] not in seen:
                seen.add(c["songId"])
                unique.append(c)
        return _rank_kugou_candidates(artist, song, unique, limit=3)

    async def _try_candidate(
        self, cand: dict[str, Any], artist: str, song: str
    ) -> dict | None:
        song_hash = cand.get("songId")
        if not song_hash:
            return None

        logger.info("[kugou_fetcher] trying candidate: %s (hash=%s)", cand.get("title"), song_hash)

        params = {
            "ver": "1",
            "man": "yes",
            "client": "mobi",
            "keyword": "",
            "duration": "",
            "hash": song_hash,
            "album_audio_id": "",
        }
        resp = await self.http_get(
            "https://krcs.kugou.com/search",
            params=params,
            headers=self._kg_headers(),
            allow_404=True,
        )
        if resp.status_code == 404:
            return None

        data = _parse_json_response(resp)
        candidates_list = data.get("candidates", [])
        if not candidates_list:
            return None

        for cand_item in candidates_list[:3]:
            lyric_id = cand_item.get("id")
            accesskey = cand_item.get("accesskey")
            if not lyric_id or not accesskey:
                continue

            result = await self._download_lyrics(lyric_id, accesskey, artist, song, cand)
            if result:
                return result

        return None

    async def _download_lyrics(
        self,
        lyric_id: str,
        accesskey: str,
        artist: str,
        song: str,
        cand: dict[str, str],
    ) -> dict | None:
        params = {
            "ver": "1",
            "client": "pc",
            "id": lyric_id,
            "accesskey": accesskey,
            "fmt": "krc",
            "charset": "utf8",
        }
        resp = await self.http_get(
            "https://lyrics.kugou.com/download",
            params=params,
            headers=self._kg_headers(),
            allow_404=True,
        )
        if resp.status_code == 404:
            return None

        content_b64 = ""
        try:
            body_json = resp.json()
            if isinstance(body_json, dict) and isinstance(body_json.get("content"), str):
                content_b64 = body_json["content"].strip()
        except Exception:
            pass
        if not content_b64:
            content_b64 = resp.text.strip()
        if not content_b64:
            return None

        krc_text = _decrypt_krc(content_b64)
        plain_text, timed_lines = _parse_krc(krc_text)
        if not plain_text:
            return None

        return build_result(
            source="kugou",
            artist=str(cand.get("artist") or ""),
            title=str(cand.get("title") or ""),
            lyrics=plain_text,
            has_timestamps=bool(timed_lines),
            timed_lyrics=[
                {
                    "text": t["text"],
                    "start_time": t["start_time"],
                    "end_time": t["end_time"],
                    "id": t["id"],
                    "words": t.get("words"),
                }
                for t in (timed_lines or [])
            ] if timed_lines else None,
            song_id=cand.get("songId"),
            album=cand.get("album"),
            duration_ms=cand.get("duration_ms"),
            strategy="candidate_network",
        )


def _ms_from_optional(value: Any) -> int | None:
    if value is None:
        return None
    try:
        n = float(value)
        if n <= 0:
            return None
        return int(n) if n >= 10_000 else int(n * 1000)
    except (TypeError, ValueError):
        return None


def _parse_json_response(resp: httpx.Response) -> Any:
    text = resp.text.strip()
    start_marker = "<!--KG_TAG_RES_START-->"
    end_marker = "<!--KG_TAG_RES_END-->"
    if text.startswith(start_marker):
        text = text[len(start_marker):]
    if text.endswith(end_marker):
        text = text[: -len(end_marker)]
    try:
        return json.loads(text.strip())
    except Exception as exc:
        raise ProviderBadResponse(f"Kugou invalid JSON: {exc}") from exc
