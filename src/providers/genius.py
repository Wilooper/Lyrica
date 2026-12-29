"""Genius provider (plain lyrics, optional API token with public search fallback)."""

from __future__ import annotations

import html as _html
import re
from typing import Any

from src.providers.contract import (
    Candidate,
    CredentialSpec,
    Http,
    ProviderAuthError,
    ProviderBadResponse,
    ProviderHTTPError,
    Query,
    RawLyrics,
)

_API_BASE = "https://api.genius.com"
_PUBLIC_SEARCH_URL = "https://genius.com/api/search/multi"
_BROWSER_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
_CONTAINER_OPEN_RE = re.compile(
    r'<div[^<>]*\bdata-lyrics-container="true"[^<>]*>', re.DOTALL | re.IGNORECASE
)
_BR_RE = re.compile(r"<br\s*/?>", re.IGNORECASE)
_TAG_RE = re.compile(r"<[^<>]+>")
_CONTRIBUTOR_RE = re.compile(r"^\d+\s+Contributors?[^\n]*Lyrics\n")
_EMBED_RE = re.compile(r"\d*\s*Embed\s*$", re.IGNORECASE)


def _remove_excluded(html_text: str) -> str:
    pattern = re.compile(
        r'<([a-zA-Z0-9]+)[^<>]*\bdata-exclude-from-selection=[\"\']true[\"\'][^<>]*>',
        re.IGNORECASE,
    )
    while True:
        m = pattern.search(html_text)
        if not m:
            break
        tag = m.group(1).lower()
        start, pos, depth = m.start(), m.end(), 1
        open_pat = re.compile(rf"<{tag}[\s>/]", re.IGNORECASE)
        close_tag = f"</{tag}>"
        while depth > 0 and pos < len(html_text):
            nxt_close = html_text.lower().find(close_tag, pos)
            if nxt_close == -1:
                pos = len(html_text)
                break
            m_open = open_pat.search(html_text[pos:nxt_close])
            if m_open:
                depth += 1
                pos += m_open.end()
            else:
                depth -= 1
                pos = nxt_close + len(close_tag)
        html_text = html_text[:start] + html_text[pos:]
    return html_text


def _extract_containers(html_text: str) -> list[str]:
    contents: list[str] = []
    for m in _CONTAINER_OPEN_RE.finditer(html_text):
        start, depth, pos = m.end(), 1, m.end()
        while depth > 0 and pos < len(html_text):
            nxt_open = html_text.find("<div", pos)
            nxt_close = html_text.find("</div>", pos)
            if nxt_close == -1:
                break
            if nxt_open != -1 and nxt_open < nxt_close:
                tag_end = html_text.find(">", nxt_open)
                if tag_end != -1 and re.match(r"<div[\s>/]", html_text[nxt_open:tag_end + 1], re.I):
                    depth += 1
                pos = (tag_end + 1) if tag_end != -1 else (nxt_open + 4)
            else:
                depth -= 1
                if depth == 0:
                    contents.append(html_text[start:nxt_close])
                pos = nxt_close + 6
    return contents


def _parse_lyrics_page(html_text: str) -> str | None:
    containers = _extract_containers(html_text)
    if not containers:
        return None
    parts = []
    for chunk in containers:
        txt = _remove_excluded(chunk)
        txt = _BR_RE.sub("\n", txt)
        txt = _TAG_RE.sub("", txt)
        txt = _html.unescape(txt).strip()
        if txt:
            parts.append(txt)
    if not parts:
        return None
    raw = "\n\n".join(parts)
    raw = _CONTRIBUTOR_RE.sub("", raw)
    raw = _EMBED_RE.sub("", raw)
    return raw.strip() or None


class GeniusProvider:
    name = "genius"
    sequence_id = 1
    tiers = frozenset({"plain"})
    regions = ()
    scripts = ()
    default_rpm = 30
    default_timeout_s = 15.0
    default_concurrency = 4
    proxy_default = False
    credentials = (
        CredentialSpec(
            name="genius_token",
            env_vars=("GENIUS_TOKEN",),
            allowed_hosts=("api.genius.com",),
            header="Authorization",
            scheme="Bearer",
            required=False,
        ),
    )

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        hits: list[dict[str, Any]] = []
        # Step 1: Official API (ScopedHttp injects Authorization only if GENIUS_TOKEN is set).
        try:
            resp = await http.get(
                f"{_API_BASE}/search",
                params={"q": f"{query.song} {query.artist}".strip()},
                headers={"User-Agent": "Lyrica/2.0 (https://github.com/Wilooper/Lyrica)"},
                allow_404=True,
            )
            if resp.status_code == 200:
                hits = resp.json().get("response", {}).get("hits", []) or []
        except (ProviderAuthError, ProviderHTTPError):
            # Missing or rejected token -> fall back to public search endpoint.
            hits = []

        # Step 2: Public search fallback
        if not hits:
            pub = await http.get(
                _PUBLIC_SEARCH_URL,
                params={"q": f"{query.song} {query.artist}".strip()},
                headers={**_BROWSER_HEADERS, "Accept": "application/json"},
                allow_404=True,
            )
            if pub.status_code == 404:
                return []
            try:
                sections = pub.json().get("response", {}).get("sections", []) or []
            except Exception as exc:
                raise ProviderBadResponse(f"Genius public search invalid JSON: {exc}") from exc
            for s in sections:
                if s.get("type") == "song":
                    hits = s.get("hits", []) or []
                    break

        out: list[Candidate] = []
        for h in hits:
            if h.get("type") != "song":
                continue
            res = h.get("result") or {}
            page_url = str(res.get("url") or "")
            if not page_url:
                continue
            r_artist = str((res.get("primary_artist") or {}).get("name") or "")
            r_title = str(res.get("title") or "")
            out.append(
                Candidate(
                    id=page_url,
                    title=r_title,
                    artists=(r_artist,) if r_artist else (),
                )
            )
            if len(out) >= 5:
                break
        return out

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        resp = await http.get(candidate.id, headers=_BROWSER_HEADERS, allow_404=True)
        if resp.status_code == 404:
            return None
        text = _parse_lyrics_page(resp.text)
        if not text:
            return None
        return RawLyrics(text=text, tier="plain", source_meta={"url": candidate.id})
