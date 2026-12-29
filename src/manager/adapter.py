"""TEMPORARY adapter wrapping legacy ``BaseFetcher`` instances as ``Provider``.

Deleted in Step 6 once all providers implement ``src.providers.contract.Provider``.
"""

from __future__ import annotations

from typing import Any

from src.providers.contract import Candidate, CredentialSpec, Http, Query, RawLyrics


class LegacyFetcherAdapter:
    """Adapt an existing ``BaseFetcher`` to the new ``Provider`` protocol."""

    def __init__(
        self,
        fetcher: Any,
        *,
        sequence_id: int = 0,
        default_rpm: int = 30,
        default_timeout_s: float = 20.0,
        default_concurrency: int = 4,
        proxy_default: bool = False,
        credentials: tuple[CredentialSpec, ...] = (),
    ) -> None:
        self._fetcher = fetcher
        self.name = str(getattr(fetcher, "source_name", "unknown"))
        self.sequence_id = sequence_id
        self.tiers = frozenset(getattr(fetcher, "tiers", ("plain",)))
        self.regions = tuple(getattr(fetcher, "regions", ()))
        self.scripts = tuple(getattr(fetcher, "scripts", ()))
        self.default_rpm = default_rpm
        self.default_timeout_s = default_timeout_s
        self.default_concurrency = default_concurrency
        self.proxy_default = proxy_default
        self.credentials = credentials

    async def search(self, query: Query, http: Http) -> list[Candidate]:
        timestamps = query.want_tier in ("line", "word", "syllable")
        result = await self._fetcher.fetch(
            query.artist,
            query.song,
            timestamps=timestamps,
        )
        if not result or not isinstance(result, dict):
            return []

        raw_artist = result.get("artist") or ""
        artists: tuple[str, ...]
        if isinstance(raw_artist, list):
            artists = tuple(str(a) for a in raw_artist if a)
        elif raw_artist:
            artists = (str(raw_artist),)
        else:
            artists = ()

        dur_ms = result.get("duration_ms")
        if dur_ms is None and isinstance(result.get("duration"), (int, float)):
            val = float(result["duration"])
            dur_ms = int(val) if val > 10000 else int(val * 1000)

        timed = result.get("timed_lyrics") or []
        tier = str(result.get("sync_level") or ("line" if timed else "plain"))
        raw = RawLyrics(
            text=str(result.get("lyrics") or ""),
            timed_lines=timed if isinstance(timed, list) else [],
            tier=tier,
            source_meta={
                k: v
                for k, v in result.items()
                if k not in ("lyrics", "timed_lyrics", "source", "artist", "title")
            },
        )
        return [
            Candidate(
                id=str(result.get("id") or result.get("track_id") or ""),
                title=str(result.get("title") or result.get("song") or ""),
                artists=artists,
                duration_ms=int(dur_ms) if dur_ms is not None else None,
                unverified_metadata=bool(result.get("unverified_metadata") or result.get("metadata_echoed")),
                lyrics=raw,
            )
        ]

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None:
        return candidate.lyrics
