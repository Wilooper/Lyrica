"""Apple Music provider (syllable/word/line TTML, token-gated)."""

from __future__ import annotations

from html.parser import HTMLParser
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

_AMP_BASE = "https://amp-api.music.apple.com"
_STOREFRONT = "us"
_COMMON_HEADERS = {
    "Origin": "https://music.apple.com",
    "Referer": "https://music.apple.com/",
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


class _AppleTTMLParser(HTMLParser):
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
                entry: dict[str, Any] = {"id": f"am_{len(self.lines)}", "text": txt}
                if self._p_begin is not None:
                    entry["start_time"] = self._p_begin
                    entry["end_time"] = self._p_end if self._p_end is not None else self._p_begin + 4000
                if self._words:
                    entry["words"] = list(self._words)
                self.lines.append(entry)
            self._in_p = False


def _extract_ttml(body: dict[str, Any]) -> str | None:
    for item in (body.get("data") or []):
        attrs = (item or {}).get("attributes") or {}
        if isinstance(attrs.get("ttml"), str) and attrs["ttml"].strip():
            return attrs["ttml"]
        if isinstance(attrs.get("ttmlLocalizations"), str) and attrs["ttmlLocalizations"].strip():
            return attrs["ttmlLocalizations"]
    return None


class AppleMusicProvider:
    name = "apple_music"
    sequence_id = 8
    tiers = frozenset({"syllable", "word", "line"})
    regions = ()
    scripts = ()
    default_rpm = 30
    default_timeout_s = 15.0
    default_concurrency = 4
    proxy_default = False
    credentials = (
        CredentialSpec(
            name="apple_music_dev_token",
            env_vars=("APPLE_MUSIC_DEVELOPER_TOKEN",),
            allowed_hosts=("amp-api.music.apple.com",),
            header="Authorization",
            scheme="Bearer",
            required=True,
        ),
        CredentialSpec(
            name="apple_music_user_token",
            env_vars=("APPLE_MUSIC_USER_TOKEN", "APPLE_MUSIC_MEDIA_USER_TOKEN"),
            allowed_hosts=("amp-api.music.apple.com",),
            header="Music-User-Token",
            required=False,
        ),
    )

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        resp = await http.get(
            f"{_AMP_BASE}/v1/catalog/{_STOREFRONT}/search",
            params={"term": f"{query.song} {query.artist}".strip(), "types": "songs", "limit": "5"},
            headers=_COMMON_HEADERS,
            allow_404=True,
        )
        if resp.status_code == 404:
            return []
        try:
            songs = ((resp.json().get("results") or {}).get("songs") or {}).get("data") or []
        except Exception as exc:
            raise ProviderBadResponse(f"Apple Music search invalid JSON: {exc}") from exc
        out: list[Candidate] = []
        for s in songs:
            sid = s.get("id")
            attrs = s.get("attributes") or {}
            if not sid:
                continue
            art = str(attrs.get("artistName") or "")
            dur_ms = attrs.get("durationInMillis")
            out.append(
                Candidate(
                    id=str(sid),
                    title=str(attrs.get("name") or ""),
                    artists=(art,) if art else (),
                    duration_ms=int(dur_ms) if isinstance(dur_ms, (int, float)) else None,
                )
            )
        return out

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        endpoint = "syllable-lyrics" if tier in ("syllable", "word") else "lyrics"
        resp = await http.get(
            f"{_AMP_BASE}/v1/catalog/{_STOREFRONT}/songs/{candidate.id}/{endpoint}",
            headers=_COMMON_HEADERS,
            allow_404=True,
        )
        if resp.status_code == 404 and endpoint == "syllable-lyrics":
            resp = await http.get(
                f"{_AMP_BASE}/v1/catalog/{_STOREFRONT}/songs/{candidate.id}/lyrics",
                headers=_COMMON_HEADERS,
                allow_404=True,
            )
        if resp.status_code == 404:
            return None
        try:
            ttml = _extract_ttml(resp.json())
        except Exception as exc:
            raise ProviderBadResponse(f"Apple Music lyrics invalid JSON: {exc}") from exc
        if not ttml:
            return None
        parser = _AppleTTMLParser()
        parser.feed(ttml[:524288])
        parser.close()
        if not parser.lines:
            return None
        plain = "\n".join(ln["text"] for ln in parser.lines)
        timed = [ln for ln in parser.lines if "start_time" in ln]
        has_words = any(ln.get("words") for ln in timed)
        detected = "syllable" if (has_words and endpoint == "syllable-lyrics") else ("word" if has_words else "line")
        return RawLyrics(
            text=plain,
            timed_lines=timed,
            tier=detected,
            source_meta={"song_id": candidate.id},
        )
