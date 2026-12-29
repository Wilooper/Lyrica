"""Manager result type and candidate/lyric verification helpers."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from src.core.tiers import detect_tier
from src.core.verifier import verify_result
from src.providers.contract import Candidate, RawLyrics


@dataclass(frozen=True)
class ManagerResult:
    """Typed outcome returned by the manager.

    Only ``status == "not_found"`` may be negative-cached. ``"incomplete"`` means
    at least one provider errored, timed out, was skipped/held, or returned a
    rejected wrong-song result.
    """

    status: Literal["found", "not_found", "incomplete"]
    data: dict[str, Any] | None = None
    tier: str | None = None
    source: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


def candidate_and_lyrics_to_dict(
    provider_name: str, candidate: Candidate, lyrics: RawLyrics
) -> dict[str, Any]:
    """Convert typed ``Candidate`` + ``RawLyrics`` into canonical internal dict."""
    meta = dict(lyrics.source_meta or {})
    has_ts = bool(lyrics.timed_lines) or lyrics.tier in ("line", "word", "syllable")
    out: dict[str, Any] = {
        **meta,
        "source": provider_name,
        "title": candidate.title,
        "artist": ", ".join(candidate.artists),
        "artists": list(candidate.artists),
        "lyrics": lyrics.text,
        "hasTimestamps": has_ts,
        "sync_level": lyrics.tier,
    }
    if candidate.duration_ms is not None:
        out["duration_ms"] = candidate.duration_ms
        out["duration"] = round(candidate.duration_ms / 1000)
    if candidate.unverified_metadata:
        out["unverified_metadata"] = True
    if lyrics.timed_lines:
        out["timed_lyrics"] = lyrics.timed_lines
    return out


def verify_candidate_lyrics(
    requested_artist: str,
    requested_song: str,
    result_dict: dict[str, Any],
    *,
    expected_duration_ms: int | None = None,
) -> tuple[bool, dict[str, Any], str]:
    """Verify parsed lyrics using existing matching/verifier rules."""
    verdict = verify_result(
        requested_artist,
        requested_song,
        result_dict,
        expected_duration_ms=expected_duration_ms,
    )
    tier = detect_tier(result_dict)
    return bool(verdict.get("accepted")), verdict, tier
