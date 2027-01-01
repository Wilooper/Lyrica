"""Kugou Music provider (Chinese, word-synced KRC).

Implements ``src.providers.contract.Provider``: pure search + fetch/decode/parse.
Zero quota, breaker, cache, proxy, or HTTP client ownership.
"""

from __future__ import annotations

import base64
import json
import re
import zlib
from typing import Any

from src.providers.contract import (
    Candidate,
    CredentialSpec,
    Http,
    ProviderBadResponse,
    Query,
    RawLyrics,
)

_WS_RE = re.compile(r"\s+")
_KRC_HEADER = b"krc1"
_KRC_XOR_KEY = bytes(
    [0x40, 0x47, 0x61, 0x77, 0x5E, 0x32, 0x74, 0x47, 0x51, 0x36, 0x31, 0x2D, 0xCE, 0xD2, 0x6E, 0x69]
)
_LRC_TAG_RE = re.compile(r"^\[(\d+),(\d+)\](.*)$")
_KRC_WORD_RE = re.compile(r"<(\d+),(\d+),0>(.*?)(?=<|$)")
_KG_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.kugou.com/",
}


def _clean_text(text: str) -> str:
    return _WS_RE.sub(" ", text or "").strip()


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


def _parse_json_response(resp: Any) -> Any:
    text = (resp.text or "").strip()
    for marker_s, marker_e in (("<!--KG_TAG_RES_START-->", "<!--KG_TAG_RES_END-->"),):
        if text.startswith(marker_s):
            text = text[len(marker_s):]
        if text.endswith(marker_e):
            text = text[:-len(marker_e)]
    try:
        return json.loads(text.strip())
    except Exception as exc:
        raise ProviderBadResponse(f"Kugou invalid JSON: {exc}") from exc


def _decrypt_krc(content_b64: str) -> str:
    try:
        cleaned = "".join(content_b64.split())
        pad = (-len(cleaned)) % 4
        if pad:
            cleaned += "=" * pad
        raw = base64.b64decode(cleaned)
        if raw[:4] == _KRC_HEADER:
            raw = raw[4:]
        xored = bytes(b ^ _KRC_XOR_KEY[i % len(_KRC_XOR_KEY)] for i, b in enumerate(raw))
        return zlib.decompress(xored).decode("utf-8", errors="replace")
    except Exception as exc:
        raise ProviderBadResponse(f"Kugou invalid KRC payload: {exc}") from exc


def _parse_krc(krc_text: str) -> tuple[str | None, list[dict[str, Any]] | None]:
    if not krc_text:
        return None, None
    timed_lines: list[dict[str, Any]] = []
    plain_lines: list[str] = []
    for raw_line in krc_text.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        line_m = _LRC_TAG_RE.match(line)
        if not line_m:
            continue
        line_start_ms = int(line_m.group(1))
        line_end_ms = line_start_ms + int(line_m.group(2))
        remaining = line_m.group(3)
        words: list[dict[str, Any]] = []
        plain_parts: list[str] = []
        for wm in _KRC_WORD_RE.finditer(remaining):
            w_start = line_start_ms + int(wm.group(1))
            w_dur = int(wm.group(2))
            w_text = wm.group(3)
            if w_text:
                words.append({"text": w_text, "start": w_start, "end": w_start + w_dur})
                plain_parts.append(w_text)
        plain_line = "".join(plain_parts)
        if not plain_line.strip():
            continue
        plain_lines.append(plain_line)
        timed_lines.append(
            {
                "text": plain_line,
                "start_time": line_start_ms,
                "end_time": line_end_ms,
                "id": f"kg_{len(timed_lines)}",
                "words": words or None,
            }
        )
    plain_text = "\n".join(plain_lines) if plain_lines else None
    return plain_text, (timed_lines or None)


class KugouProvider:
    name = "kugou"
    sequence_id = 9
    tiers = frozenset({"word", "line", "plain"})
    regions = ("CN",)
    scripts = ("han",)
    default_rpm = 20
    default_timeout_s = 15.0
    default_concurrency = 4
    proxy_default = True
    credentials: tuple[CredentialSpec, ...] = ()

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        q_str = f"{query.song} {query.artist}".strip()
        params = {
            "version": "9108",
            "highlight": "1",
            "keyword": q_str,
            "plat": "0",
            "pagesize": "20",
            "area_code": "1",
            "page": "1",
            "with_res_tag": "1",
        }
        resp = await http.get(
            "https://mobileservice.kugou.com/api/v3/lyric/search",
            params=params,
            headers=_KG_HEADERS,
            allow_404=True,
        )
        if resp.status_code == 404:
            return []
        data = _parse_json_response(resp)
        info_list = data.get("data", {}).get("info", [])
        if not info_list:
            return []
        seen: set[str] = set()
        out: list[Candidate] = []
        for item in info_list:
            file_hash = item.get("hash") or item.get("filehash")
            title = _clean_text(item.get("filename") or item.get("songname") or "")
            singer = _clean_text(item.get("singername") or item.get("artist") or "")
            if not file_hash or not title or file_hash in seen:
                continue
            seen.add(file_hash)
            out.append(
                Candidate(
                    id=str(file_hash),
                    title=title,
                    artists=(singer,) if singer else (),
                    duration_ms=_ms_from_optional(item.get("duration")),
                )
            )
            if len(out) >= 3:
                break
        return out

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        resp = await http.get(
            "https://krcs.kugou.com/search",
            params={
                "ver": "1",
                "man": "yes",
                "client": "mobi",
                "keyword": "",
                "duration": "",
                "hash": candidate.id,
                "album_audio_id": "",
            },
            headers=_KG_HEADERS,
            allow_404=True,
        )
        if resp.status_code == 404:
            return None
        data = _parse_json_response(resp)
        for cand_item in (data.get("candidates") or [])[:3]:
            lyric_id = cand_item.get("id")
            accesskey = cand_item.get("accesskey")
            if not lyric_id or not accesskey:
                continue
            dl = await http.get(
                "https://lyrics.kugou.com/download",
                params={
                    "ver": "1",
                    "client": "pc",
                    "id": lyric_id,
                    "accesskey": accesskey,
                    "fmt": "krc",
                    "charset": "utf8",
                },
                headers=_KG_HEADERS,
                allow_404=True,
            )
            if dl.status_code == 404:
                continue
            content_b64 = ""
            try:
                body_json = dl.json()
                if isinstance(body_json, dict) and isinstance(body_json.get("content"), str):
                    content_b64 = body_json["content"].strip()
            except Exception:
                pass
            if not content_b64:
                content_b64 = (dl.text or "").strip()
            if not content_b64:
                continue
            krc_text = _decrypt_krc(content_b64)
            plain_text, timed_lines = _parse_krc(krc_text)
            if not plain_text:
                continue
            has_words = bool(timed_lines and any(t.get("words") for t in timed_lines))
            detected = "word" if has_words else ("line" if timed_lines else "plain")
            return RawLyrics(
                text=plain_text,
                timed_lines=timed_lines or [],
                tier=detected,
                source_meta={"song_id": candidate.id},
            )
        return None
