"""
Lyrica API — Lyrics Validator
==============================
Validates that a fetcher result actually matches what was requested.

Core principle
--------------
The validator should REJECT obviously wrong results (searching "Nasha" and
getting "Shape of You") while ACCEPTING correct results that have messy
metadata (Punjabi stored in Gurmukhi script, duplicate artist names, feat.
annotations, romanisation variants, etc.)

Architecture
------------
1. Script-mismatch bypass  — If request is Latin but result is Gurmukhi/
   Devanagari/Arabic/Korean etc., SequenceMatcher is meaningless (score=0).
   Trust the fetcher and skip similarity entirely.

2. Length-penalised similarity — Standard SequenceMatcher over-scores when
   a short query matches a longer title ("Hello" vs "Hello Goodbye" = 0.56).
   We penalise when returned string is >1.5x longer.

3. Adaptive threshold — Short names like "Nasha" (5 chars) get a lower
   threshold than long ones like "Bohemian Rhapsody".

4. Artist check — 5 methods (direct sim / substring / feat-in-title /
   reversed-collab / extension-collab). Extension-collab only fires when the
   returned title has a recognised extension suffix (feat./remix/etc.) AND
   the extension keyword itself is the reason the artist name differs — i.e.,
   the requested title is the base of the returned title, not just a substring.
"""

import re
import unicodedata
from src.core.normalizer import strip_punctuation
from src.logger import get_logger

try:  # rapidfuzz is a small wheel and ~5-10x faster than difflib
    from rapidfuzz import fuzz as _rf_fuzz
except ImportError:  # pragma: no cover - optional acceleration
    _rf_fuzz = None  # type: ignore[assignment]

if _rf_fuzz is None:  # pragma: no cover - fallback keeps zero-config installs working
    from difflib import SequenceMatcher

    def _ratio(a: str, b: str) -> float:
        return SequenceMatcher(None, a, b).ratio()
else:
    def _ratio(a: str, b: str) -> float:
        return _rf_fuzz.ratio(a, b) / 100.0

logger = get_logger("validator")

# ─────────────────────────────────────────────────────────────────────────────
# Constants
# ─────────────────────────────────────────────────────────────────────────────

# Regex that matches known title extension suffixes
# Match extension keywords that follow a song title (after normalize strips punctuation/parens)
_EXTENSION_RE = re.compile(
    r'^(?:feat(?:uring|\.?)?|ft\.?|remix|live|acoustic|cover|'
    r'version|edit|radio|official|remastered?|bonus|alt\.?|instrumental|'
    r'extended|deluxe|explicit|clean)\b',
    re.IGNORECASE,
)

# Unicode ranges for non-Latin scripts
_NON_LATIN_RANGES = [
    (0x0600, 0x06FF),   # Arabic
    (0x0900, 0x097F),   # Devanagari (Hindi)
    (0x0A00, 0x0A7F),   # Gurmukhi (Punjabi)
    (0x0A80, 0x0AFF),   # Gujarati
    (0x0B00, 0x0B7F),   # Oriya
    (0x0B80, 0x0BFF),   # Tamil
    (0x0C00, 0x0C7F),   # Telugu
    (0x0C80, 0x0CFF),   # Kannada
    (0x0D00, 0x0D7F),   # Malayalam
    (0x0E00, 0x0E7F),   # Thai
    (0x0F00, 0x0FFF),   # Tibetan
    (0x1100, 0x11FF),   # Hangul Jamo (Korean)
    (0x3000, 0x9FFF),   # CJK (Chinese/Japanese/Korean)
    (0xAC00, 0xD7AF),   # Hangul Syllables
    (0x0400, 0x04FF),   # Cyrillic
    (0x0370, 0x03FF),   # Greek
    (0x0590, 0x05FF),   # Hebrew
]

# ─────────────────────────────────────────────────────────────────────────────
# Helpers
# ─────────────────────────────────────────────────────────────────────────────

def _has_non_latin(text: str) -> bool:
    """True if >20% of chars are from a non-Latin script."""
    if not text:
        return False
    count = sum(1 for c in text if any(lo <= ord(c) <= hi for lo, hi in _NON_LATIN_RANGES))
    return count > max(1, len(text) * 0.2)


_MAX_STR_LEN = 512


def normalize_string(text: str) -> str:
    """NFC-normalize, strip punctuation, collapse whitespace, lowercase."""
    if not text:
        return ""
    text = unicodedata.normalize("NFC", text[:_MAX_STR_LEN])
    text = strip_punctuation(text, "")
    text = re.sub(r"\s+", " ", text)
    return text.lower().strip()


def split_artists(artist_str: str) -> list:
    """
    Split multi-artist string into deduplicated normalised names.
    'Adele, Adele' → ['adele']
    'Talwiinder & Vision' → ['talwiinder', 'vision']
    """
    if not artist_str:
        return []
    bounded = artist_str[:_MAX_STR_LEN]
    s = re.sub(r'\s+(?:feat\.?|ft\.?|featuring|with|and)\s+|\s*&\s*', ', ', bounded, flags=re.I)
    seen, result = set(), []
    for part in re.split(r'[,;/]+', s):
        n = normalize_string(part)
        if n and n not in seen:
            seen.add(n)
            result.append(n)
    return result


_CREDIT_KEYS = (
    "composer", "composers", "music", "credits", "credited_artists",
    "album_artist", "albumArtist", "singer", "performer",
)
_FILM_TITLE_RE = re.compile(r'(?:^|\s|\(|\[|[-–—])\s*from\s+["\']?\S+', re.IGNORECASE)
_FILM_TAIL_RE = re.compile(r'\s*(?:[\(\[]\s*from\s+[^\)\]]+[\)\]]|[-–—]\s*from\s+.+|\bfrom\s+["\']?[^"\']+["\']?)\s*$', re.IGNORECASE)


def _extract_credit_artists(result: dict) -> list[str]:
    """Return deduplicated normalized names from composer/credit fields."""
    seen: set[str] = set()
    out: list[str] = []
    for key in _CREDIT_KEYS:
        val = result.get(key)
        if not val:
            continue
        items = val if isinstance(val, (list, tuple)) else [val]
        for item in items:
            if isinstance(item, dict):
                name = str(item.get("name") or "")
            else:
                name = str(item)
            for part in split_artists(name):
                if part and part not in seen:
                    seen.add(part)
                    out.append(part)
    return out


def _is_film_title(raw_title: str) -> bool:
    return bool(raw_title and _FILM_TITLE_RE.search(raw_title))


def _exact_film_base_match(requested_song: str, raw_returned_title: str) -> bool:
    """True if ``raw_returned_title`` stripped of its ``(From "...")`` suffix equals ``requested_song``."""
    base = _FILM_TAIL_RE.sub("", raw_returned_title or "").strip()
    if not base:
        return False
    return normalize_string(base) == normalize_string(requested_song)


def extract_artist_song_from_result(result: dict) -> tuple:
    """Return (list[str], str) — normalised artist names and song title."""
    artist = (result.get("artist") or result.get("artists") or
              result.get("artist_name") or result.get("artistName") or
              result.get("trackArtist"))
    song = (result.get("song") or result.get("song_title") or
            result.get("title") or result.get("name") or result.get("trackName"))

    if isinstance(artist, list):
        seen, artists = set(), []
        for a in artist:
            n = normalize_string(str(a))
            if n and n not in seen:
                seen.add(n)
                artists.append(n)
    elif isinstance(artist, str):
        artists = split_artists(artist)
    else:
        artists = []

    return artists, normalize_string(str(song or ""))


def get_similarity_ratio(s1: str, s2: str) -> float:
    """
    Length-penalised similarity.
    When the returned string is >1.5× longer than requested, we penalise the
    score to prevent short queries over-matching long titles.
    e.g. 'hello' vs 'hello goodbye': raw=0.56 → penalised=0.38  (below threshold)
    e.g. 'hello' vs 'hello':          raw=1.00 → no penalty=1.00 ✓
    """
    a = normalize_string(s1)
    b = normalize_string(s2)
    if not a or not b:
        return 0.0
    sim = _ratio(a, b)
    if len(b) > len(a) * 1.5:
        sim *= (0.5 + 0.5 * (len(a) / len(b)))
    return sim


def _adaptive_threshold(text: str, base: float, *, min_floor: float = 0.40) -> float:
    """Lower threshold for short strings to avoid unfair rejections."""
    n = len(normalize_string(text))
    if n <= 4:
        return max(min_floor, base - 0.35)
    if n <= 6:
        return max(min_floor, base - 0.20)
    if n <= 10:
        return max(min_floor, base - 0.10)
    return base


_SUBTITLE_SEP_RE = re.compile(r'^\s*(?:[-–—:]|\(|\[)')


_UNREQUESTED_VARIANT_RE = re.compile(
    r'\b(?:lofi|lo[\s-]?fi|remix|slowed|reverb|mashup|nightcore|sped\s+up|karaoke|'
    r'instrumental|cover|tribute|reprise[sd]?|8d|originally\s+by|in\s+the\s+style\s+of|made\s+famous\s+by)\b',
    re.IGNORECASE,
)
_COVER_ATTR_RE = re.compile(
    r'[\(\[]\s*(?:de|by|cover\s+by|tribute\s+to|originally\s+by)\s+["\']?[^"\'\)\]]+',
    re.IGNORECASE,
)
_FEAT_IN_TITLE_RE = re.compile(r'\b(?:feat|ft|featuring|with)\b\.?\s+(.+)', re.IGNORECASE)
_TITLE_STOPWORDS = frozenset({
    "a", "an", "the", "of", "in", "on", "at", "to", "and", "or", "for",
    "feat", "ft", "featuring", "with", "vs", "ver", "version", "edit",
})
_TITLE_SEP_SPACE_RE = re.compile(r'[-–—_/]+')


def _distinctive_words(text: str) -> list[str]:
    """Extract normalized distinctive words from a title.

    Replaces dashes/slashes/underscores with spaces so ``Bling-Bang-Bang-Born``
    matches ``Bling Bang Bang Born``, while stripping apostrophes/periods so
    ``God's`` == ``God’s`` == ``gods`` and ``G.O.A.T.`` == ``goat``.
    """
    if not text:
        return []
    s = unicodedata.normalize("NFC", text[:_MAX_STR_LEN]).lower()
    s = _TITLE_SEP_SPACE_RE.sub(" ", s)
    s = strip_punctuation(s, "")
    tokens = [t for t in s.split() if t]
    if not tokens:
        return []
    distinctive = [t for t in tokens if t not in _TITLE_STOPWORDS]
    return distinctive or tokens


def _word_matches(word: str, candidates: list[str]) -> bool:
    """True if ``word`` matches a candidate word exactly or as a minor spelling variant."""
    if word in candidates:
        return True
    if len(word) < 3:
        return False
    # Allow minor spelling/transliteration variants (e.g. colour/color, favourite/favorite)
    # while rejecting unrelated words (jeene/hone=0.44, we/still=0.00).
    for cand in candidates:
        if len(cand) < 3:
            continue
        if abs(len(word) - len(cand)) <= 2 and _ratio(word, cand) >= 0.80:
            return True
    return False


def _distinctive_words_missing(requested_song: str, raw_returned_title: str) -> str | None:
    """Return the first distinctive word from ``requested_song`` missing in ``raw_returned_title``."""
    req_words = _distinctive_words(requested_song)
    ret_words = _distinctive_words(raw_returned_title)
    if not req_words or not ret_words:
        return None
    # Joined equality handles spacing/hyphenation differences (e.g. "Bling Bang" vs "Blingbang").
    if "".join(req_words) == "".join(ret_words):
        return None
    for rw in req_words:
        if not _word_matches(rw, ret_words):
            return rw
    return None


def _has_unrequested_variant(raw_returned_title: str, raw_requested_song: str) -> str | None:
    """Return the matched unrequested variant/cover keyword if present in returned title."""
    ret = (raw_returned_title or "").lower()
    req = (raw_requested_song or "").lower()
    # Explicit cover/attribution wrapper like `(De "Lisa")` or `(Cover by X)`
    cover_m = _COVER_ATTR_RE.search(ret)
    if cover_m and not _COVER_ATTR_RE.search(req):
        return cover_m.group(0).strip()
    for m in _UNREQUESTED_VARIANT_RE.finditer(ret):
        word = m.group(0).lower()
        norm_word = re.sub(r'\s+', ' ', word)
        if norm_word not in re.sub(r'\s+', ' ', req) and norm_word.replace(' ', '') not in req.replace(' ', '').replace('-', ''):
            return word
    return None


def _has_explicit_feat_in_title(req_artist: str, raw_returned_title: str) -> bool:
    """True only when ``req_artist`` appears after an explicit feat./ft./featuring/with marker."""
    m = _FEAT_IN_TITLE_RE.search(raw_returned_title or "")
    if not m:
        return False
    return req_artist in normalize_string(m.group(1))


def _is_subtitle_prefix(raw_returned: str, raw_requested: str) -> bool:
    """True if ``raw_returned`` is ``raw_requested`` followed by a subtitle separator
    like ``' - '``, ``' ('``, ``' ['``, or ``' : '`` (common in soundtrack/Bollywood titles,
    e.g. ``'Palat - Tera Hero Idhar Hai'`` or ``'Palat (Tera Hero Idhar Hai)'``)."""
    req = normalize_string(raw_requested)
    if len(req) < 3 or not raw_returned:
        return False
    raw_ret = raw_returned.strip().lower()
    # Compare prefix in normalized space while verifying the raw boundary is a separator.
    ret_norm = normalize_string(raw_ret)
    if not ret_norm.startswith(req) or len(ret_norm) <= len(req):
        return False
    # Check raw title right after the matched prefix characters.
    prefix_match = re.match(r'^' + re.escape(req).replace(r'\ ', r'\s+'), raw_ret)
    if not prefix_match:
        return False
    tail = raw_ret[prefix_match.end():]
    return bool(_SUBTITLE_SEP_RE.match(tail))


def _is_extension_suffix(returned: str, requested: str) -> bool:
    """
    True if `returned` title is `requested` title + a recognised extension.
    e.g. 'rockstar feat 21 savage' starts with 'rockstar' and then has a feat.
    This is strict: requested must be a prefix (with possible whitespace/paren).
    """
    req = normalize_string(requested)
    ret = normalize_string(returned)
    if not ret.startswith(req):
        return False
    suffix = ret[len(req):].strip()
    # Empty suffix = exact match (not an "extension")
    if not suffix:
        return False
    # Match known extension keywords
    return bool(_EXTENSION_RE.match(suffix))


# ─────────────────────────────────────────────────────────────────────────────
# Core validator
# ─────────────────────────────────────────────────────────────────────────────

def validate_lyrics_match(
    requested_artist: str,
    requested_song: str,
    result: dict,
    threshold: float = 0.75,
    *,
    quiet: bool = False,
) -> dict:
    """
    Returns dict:
        valid            bool
        reason           str
        artist_match     float (0–1)
        song_match       float (0–1)
        returned_artists list[str]
        returned_song    str
        script_mismatch  bool
    """
    req_artists          = split_artists(requested_artist)
    norm_req_song        = normalize_string(requested_song)
    ret_artists, ret_song = extract_artist_song_from_result(result)
    raw_ret_song = str(
        result.get("song") or result.get("song_title") or result.get("title")
        or result.get("name") or result.get("trackName") or ""
    )

    # ── Guard: unverifiable results are rejected ─────────────────────────────
    if not ret_song or not ret_artists:
        return _reject("Result has no title or artist to verify", ret_artists, ret_song)

    # ── Guard: unrequested covers / lofi / remix / slowed versions ───────────
    unreq = _has_unrequested_variant(raw_ret_song, requested_song)
    if unreq:
        if not quiet:
            logger.warning(f"✗ Rejected unrequested variant {unreq!r}: '{requested_artist}-{requested_song}' vs '{raw_ret_song}'")
        return _reject(f"Unrequested variant/cover: {unreq}", ret_artists, ret_song)

    # ── Slash-separated bilingual titles (e.g. "真夜中のドア/Stay With Me") ──
    # If a slash-separated part matches the requested title in the same script,
    # compare against that part (artist check below is still mandatory).
    if ("/" in raw_ret_song or "／" in raw_ret_song) and "/" not in requested_song and "／" not in requested_song:
        slash_parts = [p.strip() for p in re.split(r"[/／]+", raw_ret_song) if p.strip()]
        if len(slash_parts) >= 2:
            req_non_latin = _has_non_latin(norm_req_song)
            for part in slash_parts:
                norm_part = normalize_string(part)
                if not norm_part or _has_non_latin(norm_part) != req_non_latin:
                    continue
                part_sim = get_similarity_ratio(norm_req_song, norm_part)
                part_ext = _is_extension_suffix(norm_part, norm_req_song) or _is_subtitle_prefix(part, requested_song)
                part_thresh = _adaptive_threshold(requested_song, threshold)
                if (part_sim >= part_thresh or part_ext) and (
                    part_ext or norm_req_song == norm_part or not _distinctive_words_missing(requested_song, part)
                ):
                    raw_ret_song = part
                    ret_song = norm_part
                    break

    # ── Cross-script ──────────────────────────────────────────────────────────
    # Titles in different scripts cannot be compared, so the artist must match.
    if _has_non_latin(norm_req_song) != _has_non_latin(ret_song):
        artist_min = _adaptive_threshold(requested_artist, threshold, min_floor=0.60)
        best = max(
            (get_similarity_ratio(req, ret) for req in req_artists for ret in ret_artists),
            default=0.0,
        )
        if best >= artist_min:
            return _ok("Cross-script title, artist confirmed", best, 1.0,
                       ret_artists, ret_song, True)
        return _reject("Cross-script title and artist does not match", ret_artists, ret_song)

    # ── Adaptive thresholds ───────────────────────────────────────────────────
    song_thresh   = _adaptive_threshold(requested_song,   threshold, min_floor=0.40)
    artist_thresh = _adaptive_threshold(requested_artist, threshold, min_floor=0.60)

    # ── Song check ────────────────────────────────────────────────────────────
    song_sim  = get_similarity_ratio(norm_req_song, ret_song)
    # If it's a recognised extension (feat./remix/etc.), the song title IS
    # correct by definition — the requested title is the base of the returned.
    # Extension flag: returned title is requested title + feat./remix/etc.
    # If True, the song IS the requested song — just with extra attribution info.
    is_known_ext = _is_extension_suffix(ret_song, norm_req_song)
    is_subtitle = _is_subtitle_prefix(raw_ret_song, requested_song)
    is_extension = is_known_ext or is_subtitle

    song_ok = song_sim >= song_thresh or is_extension
    if song_ok and not is_extension and norm_req_song != ret_song:
        missing_word = _distinctive_words_missing(requested_song, raw_ret_song)
        if missing_word:
            if not quiet:
                logger.warning(
                    f"✗ Rejected missing distinctive word {missing_word!r}: "
                    f"'{requested_artist}-{requested_song}' vs '{raw_ret_song}'"
                )
            return _reject(f"Missing distinctive title word: {missing_word}", ret_artists, ret_song)

    # ── Artist check (all credited artists & composers) ──────────────────────
    credit_artists = _extract_credit_artists(result)
    all_ret_artists = list(dict.fromkeys([*ret_artists, *credit_artists]))
    best_artist = 0.0
    found       = False
    method      = "None"
    raw_ret_str = " ".join(all_ret_artists)

    if not all_ret_artists:
        # No artist metadata → song similarity alone decides
        found  = True
        method = "No artist metadata — song-only"
    else:
        for req in req_artists:
            for ret in all_ret_artists:
                best_artist = max(best_artist, get_similarity_ratio(req, ret))

            # A: direct similarity
            if any(get_similarity_ratio(req, ret) >= artist_thresh for ret in all_ret_artists):
                found = True
                method = "Direct similarity"
                break

            # B: requested artist is a whole-word match inside returned artist/credit string
            if len(req) >= 3 and re.search(rf'\b{re.escape(req)}\b', raw_ret_str):
                found = True
                method = "Substring match"
                break

            # C: requested artist appears in the song title after explicit feat./ft./featuring/with
            #    (never accept cover attributions like '(De "Lisa")').
            if len(req) >= 3 and _has_explicit_feat_in_title(req, raw_ret_song):
                found = True
                method = "Featured in title"
                break

            # D: returned artist/credit is a whole-word match inside the requested artist
            #    (reversed collab: "21 Savage" in "21 Savage & Post Malone")
            norm_req_full = normalize_string(requested_artist)
            if any(len(r) >= 3 and re.search(rf'\b{re.escape(r)}\b', norm_req_full) for r in all_ret_artists):
                found = True
                method = "Reversed collab"
                break

            # E: extension collab — returned title is requested title + feat./remix
            #    e.g. search "Rockstar" by "Post Malone", get title
            #    "Rockstar (feat. 21 Savage)" attributed to "21 Savage" only.
            if is_known_ext and best_artist >= 0.20:
                found = True
                method = "Extension collab accepted"
                break

    # ── Decision ─────────────────────────────────────────────────────────────
    if found and song_ok:
        logger.info(f"✓ {method}: '{requested_artist}'-'{requested_song}' "
                    f"[a={best_artist:.2f} s={song_sim:.2f}]")
        out = _ok(f"Matched via {method}", best_artist, song_sim,
                  ret_artists, ret_song, False)
        if is_extension and song_sim < song_thresh:
            out["extension_match"] = True
        return out

    parts = []
    if not found:
        parts.append(f"artist score={best_artist:.2f} < {artist_thresh:.2f}")
    if not song_ok:
        parts.append(f"song score={song_sim:.2f} < {song_thresh:.2f}")
    reason = " | ".join(parts)
    if not quiet:
        logger.warning(f"✗ Rejected '{requested_artist}-{requested_song}' vs "
                       f"'{raw_ret_str}-{ret_song}': {reason}")
    return {
        "valid":            False,
        "reason":           reason,
        "artist_match":     round(best_artist, 3),
        "song_match":       round(song_sim, 3),
        "returned_artists": ret_artists,
        "returned_song":    ret_song,
        "script_mismatch":  False,
        "film_duration_fallback": (
            not found
            and song_ok
            and _is_film_title(raw_ret_song)
            and _exact_film_base_match(requested_song, raw_ret_song)
        ),
    }


def _reject(reason, ret_artists, ret_song):
    return {
        "valid": False, "reason": reason, "artist_match": 0.0, "song_match": 0.0,
        "returned_artists": ret_artists, "returned_song": ret_song,
        "script_mismatch": False,
    }


def _ok(reason, artist, song, ret_artists, ret_song, script):
    return {
        "valid":            True,
        "reason":           reason,
        "artist_match":     round(float(artist), 3),
        "song_match":       round(float(song), 3),
        "returned_artists": ret_artists,
        "returned_song":    ret_song,
        "script_mismatch":  script,
    }
