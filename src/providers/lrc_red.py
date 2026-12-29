"""Lrc.red provider (word/line/plain)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from src.providers.contract import (
    Candidate,
    CredentialSpec,
    Http,
    ProviderBadResponse,
    Query,
    RawLyrics,
)

_SEARCH_URL = "https://lrc.red/search.json"
_LYRICS_URL = "https://lrc.red/s/{isrc}.song.json"


def _parse_lines(lyrics_data: Any) -> tuple[list[str], list[dict[str, Any]]]:
    plain_lines: list[str] = []
    timed: list[dict[str, Any]] = []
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
            entry: dict[str, Any] = {"text": text, "start_time": start_ms, "end_time": end_ms, "id": f"lrc_{i}"}
            if words:
                entry["words"] = words
            timed.append(entry)
    elif isinstance(lyrics_data, str) and lyrics_data:
        plain_lines = [lyrics_data]
    return plain_lines, timed


class LrcRedProvider:
    name = "lrc_red"
    sequence_id = 12
    tiers = frozenset({"word", "line", "plain"})
    regions = ()
    scripts = ()
    default_rpm = 30
    default_timeout_s = 15.0
    default_concurrency = 4
    proxy_default = True
    credentials: tuple[CredentialSpec, ...] = ()

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        resp = await http.get(_SEARCH_URL, params={"q": f"{query.song} {query.artist}".strip()}, allow_404=True)
        if resp.status_code == 404:
            return []
        try:
            hits = resp.json().get("hits", [])
        except Exception as exc:
            raise ProviderBadResponse(f"Lrc.red invalid JSON: {exc}") from exc
        out: list[Candidate] = []
        for cand in hits[:3]:
            isrc = cand.get("isrc")
            if not isrc:
                continue
            dur_ms = None
            if cand.get("duration") is not None:
                try:
                    dur_ms = int(float(cand["duration"]) * 1000)
                except (TypeError, ValueError):
                    dur_ms = None
            artist = str(cand.get("artist") or cand.get("artistName") or "")
            title = str(cand.get("title") or cand.get("name") or "")
            out.append(
                Candidate(
                    id=str(isrc),
                    title=title,
                    artists=(artist,) if artist else (),
                    duration_ms=dur_ms,
                )
            )
        return out

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        url = _LYRICS_URL.replace("{isrc}", quote(candidate.id, safe=""))
        lr = await http.get(url, allow_404=True)
        if lr.status_code == 404:
            return None
        try:
            data = lr.json()
        except Exception:
            return None
        lyrics_data = data.get("lyrics") or data.get("text") or ""
        if not lyrics_data:
            return None
        plain_lines, timed = _parse_lines(lyrics_data)
        plain_text = "\n".join(plain_lines) if plain_lines else ""
        if not plain_text:
            return None
        has_words = any(t.get("words") for t in timed)
        detected = "word" if has_words else ("line" if timed else "plain")
        return RawLyrics(
            text=plain_text,
            timed_lines=timed,
            tier=detected,
            source_meta={"song_id": candidate.id},
        )
