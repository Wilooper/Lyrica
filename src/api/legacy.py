"""v1-compatible ``/lyrics`` and ``/lyrics/``.

Same parameters, envelope and status codes as Lyrica v1, served by the v2
lookup engine. The compact v2 format lives at ``/v2/lyrics``.
"""
from __future__ import annotations

import copy
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse

from src.api.deps import rate_limit
from src.api.lyrics import _clean_sequence, _get_lookup_semaphore, _sanitize_text
from src.groq_key_manager import get_key_manager
from src.logger import get_logger
from src.lyrics_core import _get_raw_lyrics_async

logger = get_logger("legacy_api")
router = APIRouter()


def _error(message: str, status: int) -> JSONResponse:
    return JSONResponse(
        {"status": "error", "error": {"message": message,
                                      "timestamp": datetime.now(timezone.utc).isoformat()}},
        status_code=status,
    )


async def _add_ai(data: dict, translate: bool, romanize: bool, language: str) -> None:
    """Annotate ``data`` the way v1 did. Failures leave the lyrics untouched."""
    from src.groq_processor import process_lyrics

    timed = data.get("timed_lyrics") if data.get("hasTimestamps") else None
    lines = [e.get("text", "") for e in timed] if timed else (data.get("lyrics") or "").split("\n")
    out = await process_lyrics(lines, language, translate=translate, romanize=romanize)
    for name, values in (("translated", out.get("translated")), ("romanized", out.get("romanized"))):
        if not values:
            continue
        if timed:
            for entry, value in zip(timed, values):
                entry[name] = value
        else:
            data[f"{name}_lyrics"] = "\n".join(values)
    data["translation_metadata"] = out.get("metadata", {})


@router.get("/lyrics", include_in_schema=False, dependencies=[Depends(rate_limit)])
@router.get("/lyrics/", include_in_schema=False, dependencies=[Depends(rate_limit)])
async def legacy_lyrics(request: Request):
    params = request.query_params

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
        result["mood_analysis"] = {"error": "Mood analysis is temporarily unavailable"}
    if flag("metadata"):
        result["metadata_error"] = "Metadata is temporarily unavailable on this endpoint"

    if flag("translate") or flag("romanize"):
        if not get_key_manager().has_keys:
            return _error("Translation/romanization requires a Groq API key. "
                          "Set GROQ_API_KEY in your .env file.", 503)
        try:
            await _add_ai(data, flag("translate"), flag("romanize"),
                          params.get("language", "en").lower() or "en")
        except Exception as exc:
            logger.error("v1 translation failed: %s", type(exc).__name__)
    return result
