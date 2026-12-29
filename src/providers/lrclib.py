"""LRCLIB provider (word/line/plain)."""

from __future__ import annotations

import html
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

try:
    import yaml as _yaml  # type: ignore[import-untyped]
except Exception:  # pragma: no cover - optional
    _yaml = None

_GET_URL = "https://lrclib.net/api/get"
_SEARCH_URL = "https://lrclib.net/api/search"
_UA = "Lyrica/2.0 (https://github.com/Wilooper/Lyrica)"
_LRC_TS_RE = re.compile(r"\[(\d+):(\d+(?:\.\d+)?)\]")


def _parse_lrc(lrc_text: str, duration_ms: int | None = None) -> list[dict[str, Any]]:
    rows: list[tuple[int, str]] = []
    for raw in html.unescape(lrc_text or "").splitlines():
        tags = list(_LRC_TS_RE.finditer(raw))
        if not tags:
            continue
        lyric = _LRC_TS_RE.sub("", raw).strip()
        if not lyric:
            continue
        for m in tags:
            ms = int(m.group(1)) * 60_000 + int(round(float(m.group(2)) * 1000))
            rows.append((ms, lyric))
    rows.sort(key=lambda item: item[0])
    out: list[dict[str, Any]] = []
    for i, (start, text) in enumerate(rows):
        end = rows[i + 1][0] if i + 1 < len(rows) else (duration_ms or start + 4000)
        out.append({"id": f"lrc_{i}", "text": text, "start_time": start, "end_time": max(start, end)})
    return out


def _parse_lyricsfile_words(lyricsfile: str) -> list[dict[str, Any]]:
    if not lyricsfile or _yaml is None:
        return []
    try:
        doc = _yaml.safe_load(lyricsfile)
    except Exception:
        return []
    if not isinstance(doc, dict):
        return []
    out: list[dict[str, Any]] = []
    for i, line in enumerate(doc.get("lines") or []):
        if not isinstance(line, dict) or line.get("start_ms") is None:
            continue
        start = int(line["start_ms"])
        end = int(line["end_ms"]) if line.get("end_ms") is not None else start + 4000
        words_in = line.get("words") or []
        words: list[dict[str, Any]] = []
        for j, w in enumerate(words_in):
            if not isinstance(w, dict) or w.get("start_ms") is None:
                continue
            w_start = int(w["start_ms"])
            if w.get("end_ms") is not None:
                w_end = int(w["end_ms"])
            else:
                nxt = (
                    words_in[j + 1].get("start_ms")
                    if j + 1 < len(words_in) and isinstance(words_in[j + 1], dict)
                    else None
                )
                w_end = int(nxt) if nxt is not None else end
            words.append({"text": str(w.get("text") or ""), "start": w_start, "end": w_end})
        text = str(line.get("text") or "").strip() or "".join(w["text"] for w in words).strip()
        if not text and not words:
            continue
        entry: dict[str, Any] = {"text": text, "start_time": start, "end_time": end, "id": f"lrclib_{i}"}
        if words:
            entry["words"] = words
        out.append(entry)
    return out


def _to_candidate(data: dict[str, Any], want_tier: str) -> Candidate | None:
    dur_ms = int(float(data["duration"]) * 1000) if isinstance(data.get("duration"), (int, float)) else None
    synced = data.get("syncedLyrics")
    plain = data.get("plainLyrics")
    lyricsfile = data.get("lyricsfile")
    want_ts = want_tier in ("word", "line", "syllable")
    want_word = want_tier in ("word", "syllable")

    timed: list[dict[str, Any]] = []
    tier = "plain"
    if want_ts and want_word and data.get("hasWordSync") and lyricsfile:
        timed = _parse_lyricsfile_words(lyricsfile)
        if timed:
            tier = "word"
    if not timed and want_ts and synced:
        timed = _parse_lrc(synced, dur_ms)
        if timed:
            tier = "line"

    if timed:
        lyrics = plain or "\n".join(e["text"] for e in timed)
    elif plain:
        lyrics = plain
    elif synced:
        parsed = _parse_lrc(synced, dur_ms)
        lyrics = "\n".join(e["text"] for e in parsed) if parsed else synced
    else:
        return None

    artist_name = str(data.get("artistName") or "")
    track_name = str(data.get("trackName") or "")
    return Candidate(
        id=str(data.get("id") or f"{artist_name}:{track_name}"),
        title=track_name,
        artists=(artist_name,) if artist_name else (),
        duration_ms=dur_ms,
        lyrics=RawLyrics(
            text=lyrics,
            timed_lines=timed,
            tier=tier,
            source_meta={"album": data.get("albumName"), "instrumental": data.get("instrumental", False)},
        ),
    )


class LRCLIBProvider:
    name = "lrclib"
    sequence_id = 2
    tiers = frozenset({"word", "line", "plain"})
    regions = ()
    scripts = ()
    default_rpm = 15
    default_timeout_s = 15.0
    default_concurrency = 4
    proxy_default = False
    credentials: tuple[CredentialSpec, ...] = ()

    async def _get_record(self, params: dict[str, Any], http: Http) -> dict[str, Any] | None:
        resp = await http.get(_GET_URL, params=params, headers={"User-Agent": _UA}, allow_404=True)
        if resp.status_code == 404:
            return None
        try:
            data = resp.json()
            return data if isinstance(data, dict) else None
        except Exception as exc:
            raise ProviderBadResponse(f"LRCLIB invalid JSON: {exc}") from exc

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        base: dict[str, Any] = {"track_name": query.song, "artist_name": query.artist}
        if query.duration_ms:
            rec = await self._get_record({**base, "duration": round(query.duration_ms / 1000)}, http)
            if rec:
                cand = _to_candidate(rec, query.want_tier)
                if cand:
                    return [cand]
        rec = await self._get_record(base, http)
        if rec:
            cand = _to_candidate(rec, query.want_tier)
            if cand:
                return [cand]

        resp = await http.get(
            _SEARCH_URL,
            params={"q": f"{query.artist} {query.song}".strip()},
            headers={"User-Agent": _UA},
            allow_404=True,
        )
        if resp.status_code == 404:
            return []
        try:
            items = resp.json()
        except Exception as exc:
            raise ProviderBadResponse(f"LRCLIB search invalid JSON: {exc}") from exc
        if not isinstance(items, list):
            return []
        out: list[Candidate] = []
        for item in items[:5]:
            if not isinstance(item, dict):
                continue
            cand = _to_candidate(item, query.want_tier)
            if cand:
                out.append(cand)
        return out

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        return candidate.lyrics
