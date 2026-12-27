"""Result verification with a confidence score.

Every provider response is untrusted input. ``verify_result`` combines the
existing title/artist matcher with duration, content, and LRC sanity checks and
returns a single 0..1 confidence value.

Routing (Lyrica v2 design, section 8):

* ``>= 0.85``  accept
* ``0.60-0.85`` accept, but log as suspicious (a future revision can escalate
  to a quality provider)
* ``< 0.60``   reject
"""

from __future__ import annotations

import re
from typing import Any

from src.logger import get_logger
from src.validator import (
    extract_artist_song_from_result,
    get_similarity_ratio,
    normalize_string,
    validate_lyrics_match,
)

logger = get_logger("verifier")

ACCEPT_CONFIDENCE = 0.85
MIN_CONFIDENCE = 0.60
DURATION_TOLERANCE_MS = 10_000

# When the caller knows the track length but the provider does not report one,
# the LRC itself must still fit inside that length.
_RANGE_OVERFLOW_LIMIT = 0.10

# Weights are starting values from the design and are easy to tune here.
_W_TITLE = 0.35
_W_ARTIST = 0.25
_W_DURATION = 0.20
_W_CONTENT = 0.10
_W_LRC = 0.10

_HTML_RE = re.compile(r"<\s*(?:html|body|head|div|!doctype)", re.IGNORECASE)
_BOILERPLATE = (
    "lyrics not available",
    "no lyrics found",
    "lyrics are not available",
    "couldn't find lyrics",
    "could not find lyrics",
    "sorry, we don't have",
    "instrumental",
    "this song is instrumental",
)
_MAX_CONTENT_BYTES = 1_000_000


def _timed_lines(result: dict) -> list:
    timed = result.get("timed_lyrics") or result.get("timedLyrics") or []
    return timed if isinstance(timed, list) else []


def _result_text(result: dict) -> str:
    lyrics = result.get("lyrics") or result.get("plain_lyrics") or result.get("lyrics_text")
    if isinstance(lyrics, str) and lyrics.strip():
        return lyrics
    parts = []
    for line in _timed_lines(result):
        if isinstance(line, dict):
            parts.append(str(line.get("text") or line.get("line") or ""))
        elif isinstance(line, str):
            parts.append(line)
    return "\n".join(parts)


def _duration_ms(result: dict) -> int | None:
    for key in ("duration_ms", "durationMs", "trackDurationMs"):
        value = result.get(key)
        if isinstance(value, (int, float)) and value > 0:
            return int(value)
    value = result.get("duration")
    if isinstance(value, (int, float)) and value > 0:
        # LRCLIB and most sources report seconds; very large values are ms.
        return int(value) if value > 10000 else int(value * 1000)
    return None


def _content_score(result: dict) -> tuple[float, str]:
    text = _result_text(result)
    if not text or not text.strip():
        return 0.0, "empty lyrics"
    if len(text.encode("utf-8", "ignore")) > _MAX_CONTENT_BYTES:
        return 0.0, "lyrics payload too large"
    lowered = text.casefold()
    if _HTML_RE.search(text):
        return 0.0, "HTML error page"
    for marker in _BOILERPLATE:
        if marker in lowered and len(lowered) < 400:
            return 0.0, f"boilerplate content: {marker}"
    stripped = text.strip()
    non_empty_lines = [ln for ln in stripped.splitlines() if ln.strip()]
    if len(stripped) < 15 or (len(non_empty_lines) < 2 and len(stripped) < 35):
        return 0.0, "lyrics too short (stub)"
    return 1.0, "ok"


def _lrc_score(result: dict) -> tuple[float | None, str]:
    lines = _timed_lines(result)
    if not lines:
        return None, "no timed lyrics"

    starts: list[int] = []
    for line in lines:
        if not isinstance(line, dict):
            continue
        raw = line.get("start_time", line.get("start", line.get("time")))
        if raw is None:
            return 0.0, "non-numeric timestamp"
        try:
            starts.append(int(float(raw)))
        except (TypeError, ValueError, OverflowError):
            return 0.0, "non-numeric timestamp"

    if not starts:
        return 0.0, "no usable timestamps"

    non_monotonic = sum(1 for a, b in zip(starts, starts[1:]) if b < a)
    duration = _duration_ms(result)
    out_of_range = 0
    if duration:
        limit = duration + 10_000  # tolerate trailing silence / rounding
        out_of_range = sum(1 for value in starts if value < 0 or value > limit)

    bad = non_monotonic + out_of_range
    if bad == 0:
        return 1.0, "ok"
    return max(0.0, 1.0 - (bad / max(1, len(starts)))), "timestamps out of order or range"


def _range_overflow(result: dict, expected_ms: int) -> float:
    """Fraction of timed lines that start after the requested track ended."""
    starts = []
    for line in _timed_lines(result):
        if not isinstance(line, dict):
            continue
        raw_start = line.get("start_time", line.get("start", line.get("time")))
        if raw_start is None:
            continue
        try:
            starts.append(int(float(raw_start)))
        except (TypeError, ValueError):
            continue
    if not starts:
        return 0.0
    limit = expected_ms + 10_000  # tolerate trailing silence / rounding
    return sum(1 for value in starts if value > limit) / len(starts)


def _duration_score(result: dict, expected_ms: int | None) -> tuple[float | None, str]:
    if not expected_ms:
        return None, "request duration unknown"
    actual = _duration_ms(result)
    if not actual:
        return None, "result duration unknown"
    delta = abs(actual - expected_ms)
    if delta <= 3000:
        return 1.0, "ok"
    if delta <= DURATION_TOLERANCE_MS:
        return 0.5, f"duration delta {delta}ms"
    return 0.0, f"duration mismatch {delta}ms"


def verify_result(
    requested_artist: str,
    requested_song: str,
    result: dict | None,
    *,
    expected_duration_ms: int | None = None,
    threshold: float = 0.75,
) -> dict:
    """Verify ``result`` against the request and return a confidence verdict.

    The return value is a superset of :func:`validate_lyrics_match` so existing
    callers keep working; ``valid`` means "safe to accept" here.
    """
    if not isinstance(result, dict):
        return {
            "valid": False,
            "accepted": False,
            "confidence": 0.0,
            "reason": "no result",
            "artist_match": 0.0,
            "song_match": 0.0,
            "returned_artists": [],
            "returned_song": "",
            "script_mismatch": False,
        }

    match = validate_lyrics_match(requested_artist, requested_song, result, threshold)
    content, content_reason = _content_score(result)
    lrc, lrc_reason = _lrc_score(result)
    duration, duration_reason = _duration_score(result, expected_duration_ms)

    # Script-mismatched names cannot be compared with edit distance. The
    # matcher already bypassed similarity for that case.
    if match.get("script_mismatch"):
        title_score = 1.0
        artist_score = 1.0
    else:
        raw_song_match = float(match.get("song_match", 0.0))
        title_score = max(raw_song_match, 0.90) if match.get("extension_match") else raw_song_match
        artist_score = float(match.get("artist_match", 0.0))

    weighted: list[tuple[float, float]] = [
        (_W_TITLE, title_score),
        (_W_ARTIST, artist_score),
        (_W_CONTENT, content),
    ]
    if duration is not None:
        weighted.append((_W_DURATION, duration))
    if lrc is not None:
        weighted.append((_W_LRC, lrc))

    # A timed result for a recording of the wrong length has wrong timestamps no
    # matter how well the title matches, so it is rejected outright. Plain lyrics
    # for a different cut are still usable and only lose confidence.
    duration_fail = ""
    if expected_duration_ms and lrc is not None:
        if duration is not None and duration == 0.0:
            duration_fail = duration_reason
        elif duration is None and _range_overflow(result, expected_duration_ms) > _RANGE_OVERFLOW_LIMIT:
            duration_fail = "timestamps run past the requested duration"

    # Issue 3: Echoed / unverified provider metadata cannot prove the song matches.
    unverified_metadata = bool(result.get("unverified_metadata") or result.get("metadata_echoed"))

    # Issue 4: Cross-script results require artist match AND either a matching
    # duration or a known title alias (never accept solely on artist similarity).
    cross_script_fail = ""
    if match.get("script_mismatch") and match.get("valid"):
        raw_aliases = result.get("aliases") or result.get("alt_titles") or []
        req_norm = normalize_string(requested_song)
        has_alias = isinstance(raw_aliases, (list, tuple)) and any(
            isinstance(a, str) and normalize_string(a) == req_norm for a in raw_aliases
        )
        has_dur_match = duration is not None and duration > 0.0
        if not (has_dur_match or has_alias):
            cross_script_fail = "cross-script title requires matching duration or known alias"

    total_weight = sum(weight for weight, _ in weighted) or 1.0
    confidence = sum(weight * score for weight, score in weighted) / total_weight
    confidence = round(max(0.0, min(1.0, confidence)), 4)

    reasons = []
    if not match.get("valid"):
        reasons.append(match.get("reason") or "metadata mismatch")
    if unverified_metadata:
        reasons.append("unverified echoed metadata")
        confidence = 0.0
    if cross_script_fail:
        reasons.append(cross_script_fail)
    if content < 1.0:
        reasons.append(content_reason)
    if lrc is not None and lrc < 1.0:
        reasons.append(lrc_reason)
    if duration is not None and duration < 1.0:
        reasons.append(duration_reason)
    if duration_fail and duration_fail not in reasons:
        reasons.append(duration_fail)

    # Film songs without a credit match may pass ONLY with exact base title AND matching duration.
    film_dur_ok = (
        not match.get("valid")
        and bool(match.get("film_duration_fallback"))
        and duration is not None
        and duration > 0.0
        and not duration_fail
    )

    accepted = (
        (bool(match.get("valid")) or film_dur_ok)
        and not unverified_metadata
        and not cross_script_fail
        and content > 0.0
        and (film_dur_ok or confidence >= MIN_CONFIDENCE)
        and not duration_fail
    )
    if film_dur_ok and accepted:
        reasons = [r for r in reasons if r != match.get("reason")]
        reasons.insert(0, "film song exact title + matching duration")

    if accepted and confidence < ACCEPT_CONFIDENCE:
        logger.info(
            "Suspicious but accepted (%.2f): %r - %r via %r",
            confidence,
            requested_artist,
            requested_song,
            result.get("source"),
        )

    return {
        **match,
        "valid": accepted,
        "accepted": accepted,
        "confidence": confidence,
        "reason": " | ".join(reasons) if reasons else "ok",
        "content_score": round(content, 3),
        "lrc_score": None if lrc is None else round(lrc, 3),
        "duration_score": None if duration is None else round(duration, 3),
        "duration_mismatch": bool(duration_fail),
    }


def score_candidate(requested_artist: str, requested_song: str, candidate: dict) -> float:
    """Cheap metadata-only score used to pick the best search hit.

    No content checks run here because search results often omit lyrics.
    """
    if not isinstance(candidate, dict):
        return 0.0
    ret_artists, ret_song = extract_artist_song_from_result(candidate)
    req_artists, _ = extract_artist_song_from_result(
        {"artist": requested_artist, "title": requested_song}
    )
    title = get_similarity_ratio(requested_song, ret_song) if ret_song else 0.0
    artist = 0.0
    for req in req_artists:
        for ret in ret_artists:
            artist = max(artist, get_similarity_ratio(req, ret))
    return round(0.6 * title + 0.4 * artist, 4)


def verdict_summary(verdict: dict) -> dict[str, Any]:
    """Small, log-safe projection (never contains lyrics or secrets)."""
    return {
        "valid": verdict.get("valid", False),
        "confidence": verdict.get("confidence", 0.0),
        "reason": verdict.get("reason", ""),
        "song_match": verdict.get("song_match", 0.0),
        "artist_match": verdict.get("artist_match", 0.0),
    }
