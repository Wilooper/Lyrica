"""Lrcmux provider (word/line/plain)."""

from __future__ import annotations

from typing import Any

from src.providers.contract import (
    Candidate,
    CredentialSpec,
    Http,
    ProviderBadResponse,
    Query,
    RawLyrics,
)

_LRCMUX_URL = "https://api.lrcmux.dev/get"
_UA = "Lyrica/2.0 (https://github.com/Wilooper/Lyrica)"


class LrcmuxProvider:
    name = "lrcmux"
    sequence_id = 7
    tiers = frozenset({"word", "line", "plain"})
    regions = ()
    scripts = ()
    default_rpm = 30
    default_timeout_s = 15.0
    default_concurrency = 4
    proxy_default = False
    credentials: tuple[CredentialSpec, ...] = ()

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        params: dict[str, Any] = {
            "artist": query.artist,
            "title": query.song,
            "format": "json",
        }
        if query.want_tier in ("word", "line", "syllable"):
            params["level"] = "word" if query.want_tier in ("word", "syllable") else "line"

        resp = await http.get(_LRCMUX_URL, params=params, headers={"User-Agent": _UA}, allow_404=True)
        if resp.status_code == 404:
            return []
        try:
            data = resp.json()
        except Exception as exc:
            raise ProviderBadResponse(f"Lrcmux invalid JSON: {exc}") from exc

        lines_data = data.get("lines") or []
        if not lines_data:
            return []

        plain_lines: list[str] = []
        timed_lines: list[dict[str, Any]] = []
        for i, line in enumerate(lines_data):
            text = line.get("text") or ""
            plain_lines.append(text)
            start = line.get("start")
            end = line.get("end")
            if start is not None:
                entry: dict[str, Any] = {
                    "text": text,
                    "start_time": start,
                    "end_time": end if end is not None else (start + 4000),
                    "id": f"lrc_{i}",
                }
                if line.get("words") is not None:
                    entry["words"] = line["words"]
                timed_lines.append(entry)

        plain_lyrics = "\n".join(plain_lines)
        if not plain_lyrics.strip():
            return []

        track_info = data.get("track") or {}
        meta = data.get("meta") or {}
        ret_artist = str(track_info.get("artist") or "")
        ret_title = str(track_info.get("title") or "")
        unverified = not ret_artist or not ret_title

        dur = track_info.get("duration")
        dur_ms: int | None = None
        if isinstance(dur, (int, float)) and dur > 0:
            dur_ms = int(dur) if dur > 10000 else int(dur * 1000)

        has_words = bool(timed_lines and any(t.get("words") for t in timed_lines))
        tier = str(meta.get("level") or ("word" if has_words else ("line" if timed_lines else "plain")))

        return [
            Candidate(
                id=str(track_info.get("isrc") or f"{ret_artist}:{ret_title}"),
                title=ret_title or query.song,
                artists=(ret_artist,) if ret_artist else (query.artist,),
                duration_ms=dur_ms,
                unverified_metadata=unverified,
                lyrics=RawLyrics(
                    text=plain_lyrics,
                    timed_lines=timed_lines,
                    tier=tier,
                    source_meta={
                        "album": track_info.get("album"),
                        "isrc": track_info.get("isrc"),
                    },
                ),
            )
        ]

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        return candidate.lyrics
