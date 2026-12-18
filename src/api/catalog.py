"""Native catalog/integration routes: trending, analytics, suggestion (plus 410 JioSaavn stubs)."""

from __future__ import annotations

import asyncio
import inspect
import os
from datetime import datetime, timezone

import httpx
from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from src.logger import get_logger
from src.lyrics_core import _error_details, _sanitize_text
from src.engines import trending_engine
from src.trending_analytics import Country

from .deps import rate_limit

router = APIRouter()
logger = get_logger("api.catalog")

_MUSICBRAINZ_URL = os.getenv("MUSICBRAINZ_API_URL", "https://musicbrainz.org/ws/2/recording/")


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


_COUNTRIES = ", ".join(c.name for c in Country)
_COUNTRY_DOC = f"Country code: {_COUNTRIES}."
# Integers are declared as plain strings on purpose: the handlers clamp or
# default junk values (``limit=abc``) instead of answering 422.
_LIMIT_DOC = "Integer 1-100 (out-of-range values are clamped, junk falls back to the default)."


def _int_q(request: Request, name: str, default: int, lo: int, hi: int) -> int:
    raw = request.query_params.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, value))


# ── Trending ────────────────────────────────────────────────────────────────

@router.get("/trending/", tags=["Catalog"], summary="Trending songs", dependencies=[Depends(rate_limit)])
async def trending(
    request: Request,
    country: str = Query("US", description=_COUNTRY_DOC),
    countries: str | None = Query(None, description="Comma-separated country codes (overrides `country`)."),
    limit: str | None = Query("20", description=_LIMIT_DOC),
):
    country = _sanitize_text(request.query_params.get("country", "US"), 8).upper() or "US"
    countries_param = _sanitize_text(request.query_params.get("countries", ""), 64)
    limit = _int_q(request, "limit", 20, 1, 100)
    try:
        if country and not countries_param:
            try:
                country_enum = Country[country]
                songs = await run_in_threadpool(trending_engine.fetch_trending_songs, country_enum, limit)
                return {"status": "success", "data": {
                    "country": country, "trending": [s.to_dict() for s in songs],
                    "total": len(songs), "timestamp": _now()}}
            except KeyError:
                return JSONResponse({"status": "error", "error": {
                    "message": f"Invalid country code: {country}",
                    "valid_countries": [c.value for c in Country], "timestamp": _now()}}, status_code=400)
        if countries_param:
            country_list = list(dict.fromkeys(c.strip().upper() for c in countries_param.split(",") if c.strip()))
            data = {}
            for c in country_list:
                try:
                    songs = await run_in_threadpool(trending_engine.fetch_trending_songs, Country[c], limit)
                    data[c] = [s.to_dict() for s in songs]
                except KeyError:
                    logger.warning("Invalid country code: %s", c)
                    continue
            return {"status": "success", "data": {"countries": data, "timestamp": _now()}}
    except Exception as exc:
        logger.error("Trending fetch error: %s", exc)
        return JSONResponse({"status": "error", "error": {
            "message": "Failed to fetch trending data", **_error_details(exc), "timestamp": _now()}}, status_code=500)


# ── Analytics ──────────────────────────────────────────────────────────────

@router.get("/analytics/top-queries/", tags=["Catalog"], summary="Top user queries", dependencies=[Depends(rate_limit)])
def top_queries(
    request: Request,
    limit: str | None = Query("20", description=_LIMIT_DOC),
    country: str | None = Query(None, description=_COUNTRY_DOC + " Omit for global."),
    days: str | None = Query(None, description="Only count the last N days (integer, 1-3650). Omit for all time."),
):
    limit = _int_q(request, "limit", 20, 1, 100)
    country = _sanitize_text(request.query_params.get("country", ""), 8).upper()
    days_raw = request.query_params.get("days")
    days = _int_q(request, "days", 0, 0, 3650) if days_raw else None
    if days is not None and days <= 0:
        days = None
    try:
        top_q = trending_engine.get_top_queries(limit=limit, country=country or None, days=days)
        return {"status": "success", "data": {
            "scope": "global" if not country else f"country_{country}",
            "time_window": f"{days} days" if days else "all_time",
            "top_queries": [{"query": q, "count": c} for q, c in top_q],
            "total_unique": len(top_q), "timestamp": _now()}}
    except Exception as exc:
        logger.error("Top queries fetch error: %s", exc)
        return JSONResponse({"status": "error", "error": {
            "message": "Failed to fetch top queries", **_error_details(exc), "timestamp": _now()}}, status_code=500)


@router.get("/analytics/trending-by-country/", tags=["Catalog"], summary="Top queries per country", dependencies=[Depends(rate_limit)])
def trending_by_country(
    request: Request,
    limit: str | None = Query("10", description=_LIMIT_DOC),
):
    limit = _int_q(request, "limit", 10, 1, 100)
    try:
        top_by_country = trending_engine.get_top_queries_by_country(limit=limit)
        return {"status": "success", "data": {
            "countries": {country: [{"query": q, "count": c} for q, c in queries]
                          for country, queries in top_by_country.items()},
            "total_countries": len(top_by_country), "timestamp": _now()}}
    except Exception as exc:
        logger.error("Trending by country error: %s", exc)
        return JSONResponse({"status": "error", "error": {
            "message": "Failed to fetch trending by country", **_error_details(exc), "timestamp": _now()}}, status_code=500)


@router.get("/analytics/trending-vs-queries/", tags=["Catalog"], summary="Trending vs user queries", dependencies=[Depends(rate_limit)])
async def trending_vs_queries(
    request: Request,
    country: str = Query("US", description=_COUNTRY_DOC),
    limit: str | None = Query("10", description=_LIMIT_DOC),
):
    country = _sanitize_text(request.query_params.get("country", "US"), 8).upper() or "US"
    limit = _int_q(request, "limit", 10, 1, 100)
    try:
        country_enum = Country[country]
        comparison = await run_in_threadpool(trending_engine.get_trending_vs_user_queries, country_enum, limit)
        return {"status": "success", "data": comparison}
    except KeyError:
        return JSONResponse({"status": "error", "error": {
            "message": f"Invalid country code: {country}",
            "valid_countries": [c.value for c in Country], "timestamp": _now()}}, status_code=400)
    except Exception as exc:
        logger.error("Trending vs queries error: %s", exc)
        return JSONResponse({"status": "error", "error": {
            "message": "Failed to fetch trending vs queries", **_error_details(exc), "timestamp": _now()}}, status_code=500)


@router.get("/analytics/trending-intersection/", tags=["Catalog"], summary="Queries that match trending songs", dependencies=[Depends(rate_limit)])
async def trending_intersection(
    request: Request,
    country: str = Query("US", description=_COUNTRY_DOC),
    limit: str | None = Query("10", description=_LIMIT_DOC),
):
    country = _sanitize_text(request.query_params.get("country", "US"), 8).upper() or "US"
    limit = _int_q(request, "limit", 10, 1, 100)
    try:
        country_enum = Country[country]
        matches = await run_in_threadpool(trending_engine.get_trending_intersection, country_enum, limit)
        return {"status": "success", "data": {
            "country": country, "matches": matches,
            "total_matches": len(matches), "timestamp": _now()}}
    except KeyError:
        return JSONResponse({"status": "error", "error": {
            "message": f"Invalid country code: {country}",
            "valid_countries": [c.value for c in Country], "timestamp": _now()}}, status_code=400)
    except Exception as exc:
        logger.error("Trending intersection error: %s", exc)
        return JSONResponse({"status": "error", "error": {
            "message": "Failed to fetch trending intersection", **_error_details(exc), "timestamp": _now()}}, status_code=500)


# ── JioSaavn (Removed — 410 Gone stubs for one release) ──────────────────────

_JIOSAAVN_GONE_MSG = "JioSaavn endpoints were removed because Lyrica is a lyrics-only API"


@router.get("/api/jiosaavn/search", include_in_schema=False, dependencies=[Depends(rate_limit)])
async def jiosaavn_search():
    return JSONResponse(
        {"status": "error", "error": {"message": _JIOSAAVN_GONE_MSG, "timestamp": _now()}},
        status_code=410,
    )


@router.get("/api/jiosaavn/play", include_in_schema=False, dependencies=[Depends(rate_limit)])
async def jiosaavn_play():
    return JSONResponse(
        {"status": "error", "error": {"message": _JIOSAAVN_GONE_MSG, "timestamp": _now()}},
        status_code=410,
    )


# ── Suggestion (MusicBrainz) ────────────────────────────────────────────────

@router.get("/suggestion", tags=["Catalog"], summary="Song title suggestions (MusicBrainz)", dependencies=[Depends(rate_limit)])
async def suggestion(
    request: Request,
    q: str = Query(..., description="Search text.", examples=["Imagine"]),
    limit: str | None = Query("10", description=_LIMIT_DOC),
):
    query = _sanitize_text(request.query_params.get("q", ""))
    limit = _int_q(request, "limit", 10, 1, 100)
    if not query:
        return JSONResponse({"status": "error", "error": {
            "message": "Query parameter 'q' is required", "timestamp": _now()}}, status_code=400)
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(7.0, connect=3.0),
                                    headers={"User-Agent": "Lyrica/2.0 (https://github.com/Wilooper/Lyrica)"}) as client:
            resp = await client.get(_MUSICBRAINZ_URL, params={"query": query, "fmt": "json", "limit": limit})
            resp.raise_for_status()
            data = resp.json()
    except httpx.TimeoutException:
        return JSONResponse({"status": "error", "error": {
            "message": "Request timed out while contacting MusicBrainz", "timestamp": _now()}}, status_code=504)
    except Exception as exc:
        logger.error("MusicBrainz suggestion error: %s", exc)
        return JSONResponse({"status": "error", "error": {
            "message": "Suggestion service is temporarily unavailable", "timestamp": _now()}}, status_code=502)

    results = []
    for rec in data.get("recordings", []):
        artist_parts = []
        for credit in rec.get("artist-credit", []):
            if isinstance(credit, dict) and "artist" in credit:
                artist_parts.append(credit["artist"].get("name", ""))
                artist_parts.append(credit.get("joinphrase", ""))
            elif isinstance(credit, str):
                artist_parts.append(credit)
        results.append({
            "title": rec.get("title", ""),
            "artist": "".join(artist_parts).strip() or "Unknown Artist",
        })
    return {"status": "success", "query": query, "limit": limit, "total": len(results), "results": results}
