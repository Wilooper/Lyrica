"""Shared candidate ordering for lyric providers.

Search endpoints often return several recordings for the same query.  Fetching
lyrics for the first hit blindly can return a cover, remix or an unrelated song
from the same artist.  Rank search hits by their reported title/artist metadata
before requesting lyrics, and only try plausible hits when at least one is a
real metadata match.
"""

from __future__ import annotations

from typing import Any

from src.core.verifier import score_candidate

# Same metadata-only floor LRCLIB uses to discard unrelated search hits.
_MIN_CANDIDATE_SCORE = 0.45


def _has_metadata(candidate: dict) -> bool:
    """True when a search hit carries any title/artist metadata to check."""
    for key in ("title", "name", "song", "song_title", "trackName"):
        if str(candidate.get(key) or "").strip():
            return True
    for key in ("artist", "artists", "artistName", "artist_name", "trackArtist"):
        value = candidate.get(key)
        if isinstance(value, (list, tuple)):
            if any(str(item).strip() for item in value):
                return True
        elif str(value or "").strip():
            return True
    return False


def rank_candidates(
    artist: str,
    song: str,
    candidates: list[Any],
    *,
    limit: int | None = None,
) -> list[Any]:
    """Return candidates sorted best-first by requested artist/title match.

    When at least one hit clearly matches the request, clearly mismatching
    hits are not attempted.  Unknown-metadata hits (some providers omit artist
    and title) and single-hit responses remain a last-resort fallback so the
    verifier can still judge them.
    """
    scored: list[tuple[float, int, Any]] = []
    for index, candidate in enumerate(candidates):
        if not isinstance(candidate, dict):
            continue
        score = score_candidate(artist, song, candidate)
        scored.append((score, index, candidate))

    # Stable best-first: earlier search results keep their order on ties.
    scored.sort(key=lambda item: (-item[0], item[1]))
    matching = [item for item in scored if item[0] >= _MIN_CANDIDATE_SCORE]
    if matching:
        pool = matching
    elif len(scored) == 1 or not any(_has_metadata(item[2]) for item in scored):
        # Preserve legacy single-hit/unknown-metadata behaviour: the verifier
        # still gets to reject it (or an existing provider test expects it).
        pool = scored
    else:
        # Multiple identifiable hits that all mismatch the request: none are
        # safe to fetch.
        pool = []
    ordered = [item[2] for item in pool]
    if limit is not None:
        ordered = ordered[:limit]
    return ordered
