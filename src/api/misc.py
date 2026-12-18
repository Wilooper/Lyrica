"""Misc native routes: metadata lookup, web app page, favicon."""

from __future__ import annotations

import inspect
import os
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse, JSONResponse, Response

from src.logger import get_logger
from src.metadata_extractor import get_metadata_only
from src.lyrics_core import _MAX_TEXT_LEN, _error_details, _sanitize_text

from .deps import rate_limit

router = APIRouter()
logger = get_logger("api.misc")

_TEMPLATES_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "templates",
)
_STATIC_DIR = os.path.join(
    os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
    "static",
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@router.get("/metadata", tags=["Metadata"], summary="Song metadata (no lyrics)", dependencies=[Depends(rate_limit)])
@router.get("/metadata/", include_in_schema=False, dependencies=[Depends(rate_limit)])
async def metadata(
    artist: str = Query(..., description="Artist name.", examples=["The Beatles"]),
    song: str = Query(..., description="Song title.", examples=["Imagine"]),
):
    """Get song metadata only (cover art, duration, genre...), without lyrics."""
    raw_artist = artist
    raw_song = song
    artist = _sanitize_text(raw_artist)
    song = _sanitize_text(raw_song)

    if len(raw_artist.strip()) > _MAX_TEXT_LEN or len(raw_song.strip()) > _MAX_TEXT_LEN:
        return JSONResponse(
            {"status": "error", "error": {
                "message": f"artist and song must each be at most {_MAX_TEXT_LEN} characters",
                "timestamp": _now()}},
            status_code=400,
        )
    if not artist or not song:
        return JSONResponse(
            {"status": "error", "error": {"message": "Artist and song name are required", "timestamp": _now()}},
            status_code=400,
        )

    logger.info("Metadata request for %s - %s", artist, song)
    try:
        result = get_metadata_only(artist, song)
        if inspect.iscoroutine(result):
            result = await result
    except TimeoutError:
        return JSONResponse(
            {"status": "error", "error": {
                "message": "Request timed out", "details": "Metadata fetch took too long",
                "timestamp": _now()}},
            status_code=504,
        )
    except Exception as exc:
        logger.error("Metadata fetch error: %s", exc)
        return JSONResponse(
            {"status": "error", "error": {
                "message": "Failed to fetch metadata", **_error_details(exc), "timestamp": _now()}},
            status_code=500,
        )
    return result


@router.get("/app", include_in_schema=False, dependencies=[Depends(rate_limit)])
async def app_page():
    """Serve the web-based music application."""
    index_path = os.path.join(_TEMPLATES_DIR, "index.html")
    if not os.path.isfile(index_path):
        return JSONResponse(
            {"status": "error", "error": {"message": "Failed to load application", "timestamp": _now()}},
            status_code=500,
        )
    return FileResponse(index_path, media_type="text/html")


@router.get("/favicon.ico", include_in_schema=False)
def favicon():
    """Favicon endpoint (empty 204, matching the Flask route)."""
    return Response(status_code=204)


@router.get("/static/{filename:path}", name="static", include_in_schema=False)
def static_file(filename: str):
    """Serve static assets.

    The path parameter is deliberately named ``filename`` so templates using
    Flask-style ``url_for('static', filename=...)`` keep working under FastAPI.
    """
    base = os.path.realpath(_STATIC_DIR)
    path = os.path.realpath(os.path.join(base, filename))
    try:
        in_base = os.path.commonpath([base, path]) == base
    except ValueError:
        in_base = False
    if not in_base or path == base or not os.path.isfile(path):
        return Response(status_code=404)
    return FileResponse(path)
