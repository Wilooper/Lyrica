"""Canonical request normalization.

Lyrics are immutable, so one song should be fetched once and reused for every
flag combination. To make that possible the cache key must be built from a
stable identity instead of the raw query string.

Normalization rules (from the Lyrica v2 design):

* Unicode NFKC + case folding.
* Drop ``feat.`` / ``ft.`` collaborators and their trailing text.
* Drop edition noise that does not change the recording, such as
  ``(Remastered)``, ``(Deluxe Edition)``, ``(Official Video)``, ``(Explicit)``.
* Strip punctuation, collapse whitespace.

Cache identity (:func:`normalize_identity`) additionally keeps *recording
variants* apart. Live, acoustic, instrumental, remix, and radio-edit versions
share a title but not their timestamps (or even their vocals), so serving the
studio entry for them would return wrong sync. :func:`normalize_text` stays
aggressive and is the right tool for fuzzy matching and search queries.
"""

from __future__ import annotations

import math
from functools import lru_cache
import re
import unicodedata

# Bracketed edition/attribution segments are removed only when they actually
# contain a noise keyword. This keeps legitimate titles like "Live Forever".
_BRACKET_RE = re.compile(r"[\(\[\{][^\)\]\}]*[\)\]\}]")
_BRACKET_KEYWORDS_RE = re.compile(
    r"\b(?:feat|ft|remaster(?:ed|ing)?|live|version|edit|deluxe|bonus|explicit|clean|acoustic|instrumental"
    r"|official|video|audio|lyrics?|visuali[sz]er)\b",
    re.IGNORECASE,
)
# "Song feat. X" / "Song ft. X" tails.
_FEAT_TAIL_RE = re.compile(r"\b(?:feat(?:uring)?|ft)\.?\s+.*$", re.IGNORECASE)
# "Song - Remastered", "Song - Live at Wembley", "Song - Radio Edit", ...
_EDITION_TAIL_RE = re.compile(
    r"""
    \s*[-–—]\s*
    (?:
        (?:(?:19|20)\d{2}\s+)?(?:re)?master(?:ed|ing)?(?:\s+(?:version|(?:19|20)\d{2}))?
      | live(?:\s+(?:version|at|from|in)\b.*)?
      | radio\s+edit
      | deluxe(?:\s+edition)?
      | bonus\s+track
      | clean\s+version
      | (?:official\s+)?(?:music\s+)?(?:video|audio|lyric\s+video)
      | lyric\s+video
      | visuali[sz]er
    )
    \s*$
    """,
    re.IGNORECASE | re.VERBOSE,
)

_APOSTROPHE_RE = re.compile(r"[\u2018\u2019\u02bc`´]")
def strip_punctuation(text: str, repl: str = " ") -> str:
    """Remove punctuation and symbols but keep combining marks.

    ``\\w`` does not match Indic vowel signs, so a regex such as ``[^\\w\\s]``
    turns different words (दिल, दाल) into the same text.
    """
    return "".join(
        ch if ch.isspace() or unicodedata.category(ch)[0] in "LMN" else repl
        for ch in text
    )
_WS_RE = re.compile(r"\s+", re.UNICODE)
_AND_RE = re.compile(r"\s*&\s*")

# Derived dynamically from the live source registry; kept as a fallback constant
# only when fetch_controller is not yet imported.
def get_default_sequence_ids() -> str:
    try:
        from src.fetch_controller import _SOURCE_BY_ID, _SOURCE_ORDER
        id_by_name = {name: sid for sid, name in _SOURCE_BY_ID.items()}
        return ",".join(str(id_by_name[n]) for n in _SOURCE_ORDER if n in id_by_name)
    except Exception:
        return "2,7,12,1,14,4,5,9,10,11,15,16,17,18,20,19,21"


def _strip_bracket_noise(text: str) -> str:
    def _replace(match: re.Match) -> str:
        return " " if _BRACKET_KEYWORDS_RE.search(match.group(0)) else match.group(0)

    return _BRACKET_RE.sub(_replace, text)


_MAX_NORMALIZE_LEN = 512


def normalize_text(value: str | None) -> str:
    """Return the canonical form of an artist/title string."""
    if not value:
        return ""
    text = unicodedata.normalize("NFKC", str(value)[:_MAX_NORMALIZE_LEN]).casefold()
    text = _APOSTROPHE_RE.sub("", text)
    text = _AND_RE.sub(" and ", text)
    text = _strip_bracket_noise(text)
    text = _FEAT_TAIL_RE.sub(" ", text)
    text = _EDITION_TAIL_RE.sub(" ", text)
    text = strip_punctuation(text)
    text = _WS_RE.sub(" ", text)
    return text.strip()


# Markers that change the recording itself (timing, vocals), not just its label.
_VARIANT_RE = re.compile(
    r"\b(live|acoustic|instrumental|karaoke|demo|remix|radio\s+edit"
    r"|(?:extended|club|dub)\s+mix|sped\s+up|slowed|reverb|a\s+cappella|acapella)\b"
)
_SAME_RECORDING_RE = re.compile(r"\b(remaster(?:ed)?|album|original|explicit|clean|single|deluxe)\b")
_DASH_SPLIT_RE = re.compile(r"\s[-\u2013\u2014]\s")


def variant_tags(value: str | None) -> tuple[str, ...]:
    """Return sorted recording-variant tags found in a title's decorations.

    Only bracketed segments and `` - suffix`` tails are inspected, so a title
    word such as ``Live Forever`` is not mistaken for a live version.
    """
    if not value:
        return ()
    text = unicodedata.normalize("NFKC", str(value)[:_MAX_NORMALIZE_LEN]).casefold()
    segments = [match.group(0) for match in _BRACKET_RE.finditer(text)]
    segments.extend(_DASH_SPLIT_RE.split(text)[1:])
    tags = {
        _WS_RE.sub(" ", match.group(1))
        for segment in segments
        for match in _VARIANT_RE.finditer(segment)
    }
    # Language versions and re-recordings have different lyrics or timing, so
    # they must not share a cache entry.
    for segment in segments:
        label = _WS_RE.sub(" ", strip_punctuation(segment)).strip()
        if "version" in label.split() and not _SAME_RECORDING_RE.search(label):
            tags.add(label)
    return tuple(sorted(tags))


def _identity_text(value: str | None) -> str:
    """Canonical text that never collapses a non-empty input to ``""``."""
    normalized = normalize_text(value)
    if normalized or not value:
        return normalized
    # Punctuation-only or decoration-only input ("!!!", "(Live)"): keep the
    # folded raw text so distinct titles do not share one cache entry.
    raw = _WS_RE.sub(" ", unicodedata.normalize("NFKC", str(value)).casefold()).strip()
    return f"raw:{raw}" if raw else ""


@lru_cache(maxsize=10000)
def normalize_identity(artist: str | None, song: str | None) -> tuple[str, str]:
    """Return the ``(artist, title)`` cache identity.

    The title carries a ``|tag,tag`` suffix when it names a recording variant.
    ``|`` cannot occur in normalized text (punctuation is stripped), so the
    suffix can never collide with a real title.
    """
    title = _identity_text(song)
    tags = variant_tags(song)
    if tags:
        title = f"{title}|{','.join(tags)}"
    return _identity_text(artist), title


def normalize_sequence(sequence) -> str:
    """Collapse every accepted sequence representation to canonical comma-separated IDs.

    ``None`` and the configured default order map to ``""`` so they share a key.
    """
    if sequence is None:
        return ""
    try:
        from src.fetch_controller import _SOURCE_BY_ID, _normalize_sequence
        names = _normalize_sequence(sequence)
        id_by_name = {name: str(sid) for sid, name in _SOURCE_BY_ID.items()}
        ids = [id_by_name[n] for n in names if n in id_by_name]
        value = ",".join(ids)
        return "" if value == get_default_sequence_ids() else value
    except Exception:
        if isinstance(sequence, (list, tuple)):
            parts = [str(part).strip() for part in sequence if str(part).strip()]
        else:
            parts = [part.strip() for part in str(sequence).split(",") if part.strip()]
        value = ",".join(parts)
        return "" if value == get_default_sequence_ids() else value


def duration_bucket(duration_ms: int | float | None) -> str:
    """Bucket a duration so tiny metadata differences still share a key.

    Lyrics are effectively immutable per recording; a 5-second bucket is wide
    enough to absorb source-specific rounding without merging different songs.
    """
    if not duration_ms:
        return ""
    try:
        seconds = float(duration_ms)
    except (TypeError, ValueError):
        return ""
    if seconds > 10000:  # already milliseconds
        seconds = seconds / 1000.0
    if seconds <= 0:
        return ""
    return str(int(seconds // 5))


_MIN_DURATION_MS = 5_000
_MAX_DURATION_MS = 7_200_000  # two hours


def parse_duration_ms(value) -> int | None:
    """Parse a client-supplied track length into milliseconds.

    Values are seconds; anything above 10000 is read as milliseconds, the same
    convention the verifier and :func:`duration_bucket` use. Blank input means
    "not supplied" (``None``). Garbage or implausible lengths raise
    :class:`ValueError` so the route can answer 400 instead of silently
    skipping a verification the caller asked for.
    """
    if value is None:
        return None
    text = str(value).strip()
    if not text:
        return None
    try:
        number = float(text)
    except ValueError:
        raise ValueError("duration must be a number") from None
    if not math.isfinite(number):
        raise ValueError("duration must be a finite number")
    millis = int(round(number if number > 10000 else number * 1000))
    if not _MIN_DURATION_MS <= millis <= _MAX_DURATION_MS:
        raise ValueError("duration must be between 5 and 7200 seconds")
    return millis
