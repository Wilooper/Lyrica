"""Unison provider (community TTML word/line/plain)."""

from __future__ import annotations

from html.parser import HTMLParser
import re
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

_SEARCH_URL = "https://unison.betterlyrics.org/lyrics/search"
_LYRICS_URL = "https://unison.betterlyrics.org/lyrics/{id}"
_HEADERS = {
    "User-Agent": "Lyrica/2.0 (https://github.com/Wilooper/Lyrica)",
    "Accept": "application/json",
}


def _ttml_ts_ms(raw: str | None) -> int | None:
    if not raw:
        return None
    s = raw.strip()
    if s.endswith("ms"):
        try:
            return int(round(float(s[:-2])))
        except ValueError:
            return None
    if s.endswith("s"):
        try:
            return int(round(float(s[:-1]) * 1000))
        except ValueError:
            return None
    parts = s.split(":")
    try:
        if len(parts) == 3:
            return int(round((int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])) * 1000))
        if len(parts) == 2:
            return int(round((int(parts[0]) * 60 + float(parts[1])) * 1000))
        return int(round(float(s) * 1000))
    except ValueError:
        return None


class _TTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.lines: list[dict[str, Any]] = []
        self._in_p = False
        self._p_begin: int | None = None
        self._p_end: int | None = None
        self._p_buf: list[str] = []
        self._in_span = False
        self._span_begin: int | None = None
        self._span_end: int | None = None
        self._span_buf: list[str] = []
        self._words: list[dict[str, Any]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        t = tag.lower().rsplit(":", 1)[-1]
        amap = {k.lower(): (v or "") for k, v in attrs}
        if t == "p":
            self._in_p = True
            self._p_begin = _ttml_ts_ms(amap.get("begin"))
            self._p_end = _ttml_ts_ms(amap.get("end"))
            self._p_buf = []
            self._words = []
        elif t == "span" and self._in_p:
            self._in_span = True
            self._span_begin = _ttml_ts_ms(amap.get("begin"))
            self._span_end = _ttml_ts_ms(amap.get("end"))
            self._span_buf = []

    def handle_data(self, data: str) -> None:
        if self._in_span:
            self._span_buf.append(data)
        elif self._in_p:
            self._p_buf.append(data)

    def handle_endtag(self, tag: str) -> None:
        t = tag.lower().rsplit(":", 1)[-1]
        if t == "span" and self._in_span:
            w_txt = "".join(self._span_buf)
            self._p_buf.append(w_txt)
            if w_txt.strip() and self._span_begin is not None:
                self._words.append(
                    {
                        "text": w_txt.strip(),
                        "start": self._span_begin,
                        "end": self._span_end if self._span_end is not None else self._span_begin + 300,
                    }
                )
            self._in_span = False
        elif t == "p" and self._in_p:
            txt = re.sub(r"\s+", " ", "".join(self._p_buf)).strip()
            if txt:
                entry: dict[str, Any] = {"id": f"un_{len(self.lines)}", "text": txt}
                if self._p_begin is not None:
                    entry["start_time"] = self._p_begin
                    entry["end_time"] = self._p_end if self._p_end is not None else self._p_begin + 4000
                if self._words:
                    entry["words"] = list(self._words)
                self.lines.append(entry)
            self._in_p = False


def _parse_ttml(raw: str) -> tuple[str | None, list[dict[str, Any]] | None]:
    p = _TTMLParser()
    p.feed((raw or "")[:524288])
    p.close()
    if not p.lines:
        return None, None
    plain = "\n".join(ln["text"] for ln in p.lines)
    timed = [ln for ln in p.lines if "start_time" in ln]
    return plain or None, timed or None


class UnisonProvider:
    name = "unison"
    sequence_id = 21
    tiers = frozenset({"word", "line", "plain"})
    regions = ()
    scripts = ()
    default_rpm = 20
    default_timeout_s = 15.0
    default_concurrency = 4
    proxy_default = False
    credentials: tuple[CredentialSpec, ...] = ()

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        resp = await http.get(
            _SEARCH_URL, params={"q": f"{query.song} {query.artist}".strip()}, headers=_HEADERS, allow_404=True
        )
        if resp.status_code == 404:
            return []
        try:
            candidates = resp.json().get("data") or []
        except Exception as exc:
            raise ProviderBadResponse(f"Unison invalid search JSON: {exc}") from exc
        out: list[Candidate] = []
        for cand in candidates[:10]:
            tid = cand.get("id")
            if tid is None:
                continue
            dur_ms = None
            if cand.get("duration"):
                try:
                    dur_ms = int(float(cand["duration"]) * 1000)
                except (TypeError, ValueError):
                    dur_ms = None
            artist = str(cand.get("artist") or "")
            title = str(cand.get("song") or cand.get("title") or "")
            out.append(
                Candidate(
                    id=str(tid),
                    title=title,
                    artists=(artist,) if artist else (),
                    duration_ms=dur_ms,
                )
            )
        return out

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        lr = await http.get(
            _LYRICS_URL.replace("{id}", quote(candidate.id, safe="")),
            headers=_HEADERS,
            allow_404=True,
        )
        if lr.status_code == 404:
            return None
        try:
            payload = lr.json()
        except Exception:
            return None
        if not payload.get("success", True):
            return None
        pdata = payload.get("data")
        if not isinstance(pdata, dict):
            return None
        ttml = pdata.get("lyrics") or ""
        plain, timed = _parse_ttml(ttml)
        if not plain:
            return None
        has_words = bool(timed and any(t.get("words") for t in timed))
        detected = "word" if has_words else ("line" if timed else "plain")
        return RawLyrics(
            text=plain,
            timed_lines=timed or [],
            tier=detected,
            source_meta={"song_id": candidate.id, "album": pdata.get("album")},
        )
