"""v1-compatible ``/lyrics`` and ``/lyrics/``.

Same parameters, envelope and status codes as Lyrica v1, served by the v2
lookup engine. The compact v2 format lives at ``/v2/lyrics``.
"""
from __future__ import annotations

import asyncio
import copy
import re
from collections import Counter
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from src.api.deps import _client_key, client_country, rate_limit
from src.api.lyrics import _clean_sequence, _get_lookup_semaphore, _sanitize_text
from src.engines import trending_engine
from src.groq_key_manager import get_key_manager
from src.logger import get_logger
from src.lyrics_core import _get_raw_lyrics_async
from src.translation_cache import (
    load_translation_cache,
    make_translation_cache_key,
    save_translation_cache,
)

logger = get_logger("legacy_api")
router = APIRouter()

_REMOVED_SEQUENCE_TOKENS = {
    "3": "youtube (ID 3)",
    "4": "netease (ID 4)",
    "5": "megalobiz (ID 5)",
    "6": "musixmatch (ID 6)",
    "youtube": "youtube (ID 3)",
    "netease": "netease (ID 4)",
    "megalobiz": "megalobiz (ID 5)",
    "musixmatch": "musixmatch (ID 6)",
}

_STOP_WORDS = {
    "the", "and", "for", "that", "this", "with", "you", "your", "yours", "are",
    "was", "were", "have", "has", "had", "not", "but", "what", "all", "can",
    "her", "his", "him", "she", "they", "them", "their", "our", "out", "who",
    "get", "how", "when", "where", "why", "will", "would", "could", "should",
    "been", "being", "from", "into", "about", "like", "just", "know", "only",
    "over", "then", "than", "too", "very", "now", "here", "there", "some",
    "more", "most", "such", "also", "back", "down", "way", "even", "may",
    "its", "it", "one", "two", "let", "got", "don", "ain", "gonna", "wanna",
    "gotta", "yeah", "ooh", "hey", "cause", "til", "and", "off", "does", "did",
}

_POSITIVE_WORDS = {
    "love", "happy", "joy", "joyful", "bright", "smile", "smiling", "good",
    "great", "beautiful", "hope", "hopeful", "peace", "free", "dream", "dreams",
    "sun", "sunshine", "light", "sweet", "wonderful", "amazing",
    "alive", "blessed", "paradise", "heaven", "laugh", "dancing", "gold",
    "warm", "kind", "win", "winning", "strong", "grace", "magic", "glory",
}

_NEGATIVE_WORDS = {
    "hate", "pain", "hurt", "sad", "cry", "crying", "tears", "tear", "broken",
    "dark", "darkness", "dead", "die", "dying", "death", "fear", "afraid",
    "alone", "lonely", "lost", "bad", "worse", "worst", "hell", "cold",
    "empty", "fall", "falling", "burn", "burning", "bleed", "blood", "lies",
    "lie", "anger", "angry", "mad", "sick", "shattered", "regret", "sorrow",
}


def _error(message: str, status: int) -> JSONResponse:
    return JSONResponse(
        {"status": "error", "error": {"message": message,
                                      "timestamp": datetime.now(timezone.utc).isoformat()}},
        status_code=status,
    )


def _find_removed_sequence_providers(sequence: str | None) -> list[str]:
    if not sequence:
        return []
    found: list[str] = []
    for raw in sequence.split(","):
        tok = raw.strip().lower()
        label = _REMOVED_SEQUENCE_TOKENS.get(tok)
        if label and label not in found:
            found.append(label)
    return found


def _analyze_mood(data: dict) -> dict:
    """Lightweight pure-Python sentiment polarity/subjectivity and top-5 word frequency."""
    raw = data.get("lyrics") or ""
    if not raw and isinstance(data.get("timed_lyrics"), list):
        raw = " ".join(str(item.get("text", "")) for item in data["timed_lyrics"])
    cleaned = re.sub(r"\[\d{2}:\d{2}[.:]\d{2,3}\]", "", str(raw))
    tokens = re.findall(r"\b[a-zA-Z]{3,}\b", cleaned.lower())
    content_words = [w for w in tokens if w not in _STOP_WORDS]
    top_words = [[word, count] for word, count in Counter(content_words).most_common(5)]

    if not content_words or len(cleaned.strip()) < 10:
        return {
            "sentiment": {"polarity": 0.0, "subjectivity": 0.0, "mood": "Neutral"},
            "top_words": top_words,
        }

    pos_hits = sum(1 for w in tokens if w in _POSITIVE_WORDS)
    neg_hits = sum(1 for w in tokens if w in _NEGATIVE_WORDS)
    total_hits = pos_hits + neg_hits
    if total_hits == 0:
        polarity = 0.0
        subjectivity = 0.0
    else:
        polarity = max(-1.0, min(1.0, (pos_hits - neg_hits) / total_hits))
        subjectivity = max(0.0, min(1.0, total_hits / max(1, len(content_words))))

    if polarity > 0.1:
        mood = "Positive"
    elif polarity < -0.1:
        mood = "Negative"
    else:
        mood = "Neutral"

    return {
        "sentiment": {
            "polarity": round(polarity, 3),
            "subjectivity": round(subjectivity, 3),
            "mood": mood,
        },
        "top_words": top_words,
    }


def _apply_ai_output(data: dict, out: dict, timed: list | None) -> None:
    for name, values in (("translated", out.get("translated")), ("romanized", out.get("romanized"))):
        if not values:
            continue
        if timed:
            for entry, value in zip(timed, values):
                entry[name] = value
        else:
            data[f"{name}_lyrics"] = "\n".join(values)
    data["translation_metadata"] = dict(out.get("metadata") or {})


def _is_cacheable_ai(out: dict | None, translate: bool, romanize: bool) -> bool:
    if not isinstance(out, dict):
        return False
    if translate and not out.get("translated"):
        return False
    if romanize and not out.get("romanized"):
        return False
    return bool(translate or romanize)


async def _add_ai(
    data: dict,
    artist: str,
    song: str,
    translate: bool,
    romanize: bool,
    language: str,
) -> None:
    """Annotate ``data`` the way v1 did, backed by the multi-tier translation cache."""
    from src.groq_processor import process_lyrics

    timed = data.get("timed_lyrics") if data.get("hasTimestamps") else None
    has_timestamps = bool(timed)
    cache_key = make_translation_cache_key(
        artist=artist,
        song=song,
        source=str(data.get("source") or ""),
        language=language,
        translate=translate,
        romanize=romanize,
        has_timestamps=has_timestamps,
    )

    cached = await asyncio.to_thread(load_translation_cache, cache_key)
    if isinstance(cached, dict) and _is_cacheable_ai(cached, translate, romanize):
        payload = copy.deepcopy(cached)
        meta = dict(payload.get("metadata") or {})
        meta["cached_from"] = "cache"
        payload["metadata"] = meta
        _apply_ai_output(data, payload, timed)
        return

    lines = [e.get("text", "") for e in timed] if timed else (data.get("lyrics") or "").split("\n")
    out = await process_lyrics(lines, language, translate=translate, romanize=romanize)
    _apply_ai_output(data, out, timed)

    if _is_cacheable_ai(out, translate, romanize):
        to_cache = {
            "translated": out.get("translated"),
            "romanized": out.get("romanized"),
            "metadata": dict(out.get("metadata") or {}),
        }
        await asyncio.to_thread(save_translation_cache, cache_key, to_cache)


@router.get("/suggestion", include_in_schema=False, dependencies=[Depends(rate_limit)])
@router.get("/suggestion/", include_in_schema=False, dependencies=[Depends(rate_limit)])
async def removed_suggestion():
    return _error(
        "The /suggestion endpoint has been removed and no longer exists in Lyrica.",
        410,
    )


@router.get("/lyrics", include_in_schema=False, dependencies=[Depends(rate_limit)])
@router.get("/lyrics/", include_in_schema=False, dependencies=[Depends(rate_limit)])
async def legacy_lyrics(request: Request):
    params = request.query_params

    if "key" in params:
        return _error(
            "Query parameter 'key' is not accepted for security reasons. "
            "Send admin keys via Authorization: Bearer <key> or X-ADMIN-KEY headers.",
            400,
        )
    if "proxy" in params:
        return _error(
            "Query parameter 'proxy' has been removed. "
            "Configure PROXY_URL on the server or use the admin proxy API instead.",
            400,
        )

    def flag(name: str) -> bool:
        return params.get(name, "false").lower() == "true"

    raw_artist, raw_song = params.get("artist", ""), params.get("song", "")
    artist, song = _sanitize_text(raw_artist), _sanitize_text(raw_song)
    if len(raw_artist.strip()) > 200 or len(raw_song.strip()) > 200:
        return _error("artist and song must each be at most 200 characters", 400)
    if not artist or not song:
        return _error("Artist and song name are required", 400)

    timestamps = flag("timestamps") or flag("timestamp")
    pass_param = flag("pass")
    sequence = params.get("sequence")
    if sequence and len(sequence) > 500:
        return _error("sequence parameter is too long", 400)
    if pass_param and not sequence:
        return _error("Sequence parameter is required when pass=true", 400)
    removed_providers = _find_removed_sequence_providers(sequence)
    if removed_providers:
        names = ", ".join(removed_providers)
        return _error(
            f"Requested provider(s) no longer exist in Lyrica and were removed: {names}.",
            400,
        )

    try:
        trending_engine.record_user_query(
            _client_key(request),
            f"{artist} - {song}",
            client_country(request),
        )
    except Exception:
        pass

    try:
        async with _get_lookup_semaphore():
            result, _tier, _key, _meta = await _get_raw_lyrics_async(
                artist, song,
                timestamps=timestamps,
                pass_param=pass_param,
                sequence=_clean_sequence(_sanitize_text(sequence or "", 500)),
                fast_mode=flag("fast"),
                fast_timeout=20,
                word_level=flag("word") and timestamps,
                syllabus=flag("syllabus") and timestamps,
            )
    except TimeoutError:
        return _error("Request timed out", 504)
    except Exception:
        logger.exception("v1 lyrics lookup failed")
        return _error("Failed to fetch lyrics", 500)

    if not result:
        return {"status": "error", "error": {
            "message": "No lyrics found", "details": "All enabled fetchers returned no result"}}

    result = copy.deepcopy(result)  # cached records are shared
    data = result.get("data", {})
    if not timestamps:
        data.pop("timed_lyrics", None)
        data["hasTimestamps"] = False

    if flag("mood"):
        result["mood_analysis"] = _analyze_mood(data)

    if flag("metadata"):
        try:
            from src.metadata_extractor import format_metadata, get_song_metadata_async

            meta_res = await get_song_metadata_async(artist, song)
            if isinstance(meta_res, dict) and meta_res.get("success"):
                result["metadata"] = format_metadata(meta_res.get("metadata", {}))
            else:
                err_msg = (
                    meta_res.get("error", "Metadata fetch failed")
                    if isinstance(meta_res, dict)
                    else "Metadata fetch failed"
                )
                result["metadata_error"] = err_msg
        except Exception as exc:
            logger.error("v1 metadata fetch failed: %s", type(exc).__name__)
            result["metadata_error"] = "Failed to fetch metadata"

    if flag("translate") or flag("romanize"):
        if not get_key_manager().has_keys:
            return _error("Translation/romanization requires a Groq API key. "
                          "Set GROQ_API_KEY in your .env file.", 503)
        try:
            await _add_ai(
                data,
                artist,
                song,
                flag("translate"),
                flag("romanize"),
                params.get("language", "en").lower() or "en",
            )
        except Exception as exc:
            logger.error("v1 translation failed: %s", type(exc).__name__)
    return result
