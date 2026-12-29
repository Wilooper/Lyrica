"""Better Lyrics provider (TTML word/line/plain)."""

from __future__ import annotations

from html.parser import HTMLParser
import re
from typing import Any

from src.providers.contract import (
    Candidate,
    CredentialSpec,
    Http,
    ProviderAuthError,
    ProviderBadResponse,
    Query,
    RawLyrics,
)

_LYRICS_URL = "https://api.betterlyrics.org/getLyrics"
_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json",
    "Accept-Language": "en-US,en;q=0.9",
}
_HTML_RE = re.compile(r"<\s*(?:!doctype|html|head|body)\b", re.I)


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
                entry: dict[str, Any] = {"id": f"bl_{len(self.lines)}", "text": txt}
                if self._p_begin is not None:
                    entry["start_time"] = self._p_begin
                    entry["end_time"] = self._p_end if self._p_end is not None else self._p_begin + 4000
                if self._words:
                    entry["words"] = list(self._words)
                self.lines.append(entry)
            self._in_p = False


def _parse_ttml(raw: str) -> tuple[str | None, list[dict[str, Any]] | None]:
    p = _TTMLParser()
    p.feed(raw[:524288])
    p.close()
    if not p.lines:
        return None, None
    plain = "\n".join(ln["text"] for ln in p.lines)
    timed = [ln for ln in p.lines if "start_time" in ln]
    return plain or None, timed or None


class BetterLyricsProvider:
    name = "better_lyrics"
    sequence_id = 11
    tiers = frozenset({"word", "line", "plain"})
    regions = ()
    scripts = ()
    default_rpm = 30
    default_timeout_s = 15.0
    default_concurrency = 4
    proxy_default = False
    credentials = (
        CredentialSpec(
            name="better_lyrics_api_key",
            env_vars=("BETTER_LYRICS_API_KEY",),
            allowed_hosts=("api.betterlyrics.org",),
            header="X-API-Key",
            required=False,
        ),
    )

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        try:
            resp = await http.get(
                _LYRICS_URL, params={"s": query.song, "a": query.artist}, headers=_HEADERS, allow_404=True
            )
        except ProviderAuthError:
            return []
        if resp.status_code == 404:
            return []
        try:
            data = resp.json()
        except Exception as exc:
            raise ProviderBadResponse(f"BetterLyrics invalid JSON: {exc}") from exc
        raw = data.get("ttml") or data.get("lyrics") or data.get("text") or ""
        if not raw:
            return []
        plain, timed = (None, None)
        if "<tt" in raw:
            plain, timed = _parse_ttml(raw)
            if not plain:
                return []
        elif _HTML_RE.search(raw[:512]):
            raise ProviderBadResponse("BetterLyrics returned HTML garbage instead of lyrics")
        text = plain or raw
        if not text:
            return []
        tier = "word" if (timed and any(t.get("words") for t in timed)) else ("line" if timed else "plain")
        return [
            Candidate(
                id=str(data.get("songId") or f"{query.artist}:{query.song}"),
                title=query.song,
                artists=(query.artist,),
                unverified_metadata=True,
                lyrics=RawLyrics(
                    text=text,
                    timed_lines=timed or [],
                    tier=tier,
                    source_meta={"song_id": data.get("songId")},
                ),
            )
        ]

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        return candidate.lyrics
