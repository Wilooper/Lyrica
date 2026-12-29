"""Lyrics.ovh provider (plain lyrics)."""

from __future__ import annotations

from urllib.parse import quote

from src.providers.contract import (
    Candidate,
    CredentialSpec,
    Http,
    ProviderBadResponse,
    Query,
    RawLyrics,
)

_LYRICS_URL = "https://api.lyrics.ovh/v1/{artist}/{title}"
_SUGGEST_URL = "https://api.lyrics.ovh/suggest/{query}"


class LyricsOvhProvider:
    name = "lyricsovh"
    sequence_id = 19
    tiers = frozenset({"plain"})
    regions = ()
    scripts = ()
    default_rpm = 30
    default_timeout_s = 15.0
    default_concurrency = 4
    proxy_default = False
    credentials: tuple[CredentialSpec, ...] = ()

    async def _direct_lyrics(self, artist: str, title: str, http: Http) -> str | None:
        url = _LYRICS_URL.format(artist=quote(artist, safe=""), title=quote(title, safe=""))
        resp = await http.get(url, allow_404=True)
        if resp.status_code == 404:
            return None
        try:
            text = (resp.json().get("lyrics") or "").strip()
        except Exception as exc:
            raise ProviderBadResponse(f"lyrics.ovh invalid JSON: {exc}") from exc
        return text or None

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        # Direct lookup carries no source metadata -> mark unverified_metadata=True
        text = await self._direct_lyrics(query.artist, query.song, http)
        if text:
            return [
                Candidate(
                    id=f"{query.artist}:{query.song}",
                    title=query.song,
                    artists=(query.artist,),
                    unverified_metadata=True,
                    lyrics=RawLyrics(text=text, tier="plain"),
                )
            ]

        resp = await http.get(
            _SUGGEST_URL.format(query=quote(f"{query.song} {query.artist}", safe="")),
            allow_404=True,
        )
        if resp.status_code == 404:
            return []
        try:
            items = resp.json().get("data") or []
        except Exception as exc:
            raise ProviderBadResponse(f"lyrics.ovh suggest invalid JSON: {exc}") from exc

        out: list[Candidate] = []
        for item in items[:3]:
            title = item.get("title") or item.get("title_short") or ""
            art = (item.get("artist") or {}).get("name") if isinstance(item.get("artist"), dict) else ""
            if not title or not art:
                continue
            out.append(Candidate(id=f"{art}:{title}", title=str(title), artists=(str(art),)))
        return out

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        if candidate.lyrics is not None:
            return candidate.lyrics
        artist = candidate.artists[0] if candidate.artists else ""
        if not artist or not candidate.title:
            return None
        text = await self._direct_lyrics(artist, candidate.title, http)
        if not text:
            return None
        return RawLyrics(text=text, tier="plain")
