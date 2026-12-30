"""Native FastAPI lyrics routes (v2 semantics) with `config=true` support.

`config=true` lets a client send only ``artist`` and ``song`` and inherit every
other option (tier, language, translate, romanize, fast) from the developer's
``.lyrica.config`` file, instead of repeating the parameters on every request.
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import re
import weakref
from datetime import datetime, timezone

from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, Query, Request
from pydantic import BeforeValidator
from fastapi.responses import JSONResponse, Response

from src.cache import load_view_async, make_view_cache_key, save_view_async
from src.core.jsonx import dumps_bytes
from src.core.normalizer import parse_duration_ms
from src.core.tiers import (
    TIERS,
    VALID_LEAN_FIELDS,
    derive_view,
    detect_tier,
    normalize_tier,
    requested_tier,
    tier_rank,
    to_lean,
)
from src.groq_key_manager import get_key_manager
from src.groq_processor import SUPPORTED_LANGUAGES, normalize_language
from src.logger import get_logger
from src.lyrics_core import (
    _get_raw_lyrics_async,
    _run_ai_lines_async,
    _sanitize_text,
    _view_is_cacheable,
    _MAX_TEXT_LEN,
)

from .deps import _client_key, _is_trusted_proxy, rate_limit

router = APIRouter()
logger = get_logger("api.lyrics")

def _default_lookup_concurrency() -> int:
    try:
        from src.core.profiles import resolve_profile
        return resolve_profile().lookup_concurrency
    except Exception:
        return 30


_MAX_CONCURRENT_LOOKUPS = max(1, int(os.getenv("LYRICA_MAX_CONCURRENT_LOOKUPS", str(_default_lookup_concurrency()))))
_LOOKUP_QUEUE_TIMEOUT = max(0.0, float(os.getenv("LYRICA_LOOKUP_QUEUE_TIMEOUT", "2.0")))


class _BoundedSemaphore:
    """Async semaphore wrapper that applies a bounded queue wait in ``__aenter__``.

    Both ``/v2/lyrics`` and ``/lyrics/`` acquire this semaphore via ``async with``;
    timing out raises :class:`TimeoutError` so callers never hang indefinitely.
    """

    def __init__(self, value: int, timeout: float | None = None):
        self._sem = asyncio.Semaphore(value)
        self._timeout = timeout

    def locked(self) -> bool:
        return self._sem.locked()

    async def acquire(self) -> bool:
        return await self._sem.acquire()

    def release(self) -> None:
        self._sem.release()

    async def __aenter__(self) -> "_BoundedSemaphore":
        timeout = _LOOKUP_QUEUE_TIMEOUT if self._timeout is None else self._timeout
        try:
            await asyncio.wait_for(self._sem.acquire(), timeout=timeout)
        except asyncio.TimeoutError as exc:
            raise TimeoutError("Server busy, too many concurrent lookups") from exc
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        self._sem.release()


_LOOKUP_SEMAPHORES: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, _BoundedSemaphore]" = weakref.WeakKeyDictionary()
_BG_TASKS: set[asyncio.Task] = set()


def _get_lookup_semaphore() -> _BoundedSemaphore:
    loop = asyncio.get_running_loop()
    sem = _LOOKUP_SEMAPHORES.get(loop)
    if sem is None:
        sem = _BoundedSemaphore(_MAX_CONCURRENT_LOOKUPS)
        _LOOKUP_SEMAPHORES[loop] = sem
    return sem


def _as_bool(value, default: bool = False) -> bool:
    if value is None:
        return default
    return str(value).strip().lower() == "true"


def _true_only(value):
    """Mirror the historical contract: only the literal ``true`` is truthy.

    Blank -> unset (None); anything else that is not ``true`` -> ``"false"``.
    Normalising here lets OpenAPI show a clean true/false dropdown without
    turning junk input (``translate=yes``) into a 422.
    """
    if value is None or str(value).strip() == "":
        return None
    return "true" if str(value).strip().lower() == "true" else "false"


def _unless_false(value):
    """For default-on flags: only the literal ``false`` switches them off."""
    if value is None or str(value).strip() == "":
        return None
    return "false" if str(value).strip().lower() == "false" else "true"


# Query-parameter types: enum dropdown in /docs, lenient parsing at runtime.
Flag = Annotated[Literal["true", "false"] | None, BeforeValidator(_true_only)]
DefaultOnFlag = Annotated[Literal["true", "false"] | None, BeforeValidator(_unless_false)]


def _flag(value, cfg, config_attr: str) -> bool:
    """Explicit query value wins; otherwise the .lyrica.config default (if any)."""
    if value is not None:
        return _as_bool(value)
    return bool(getattr(cfg, config_attr, False)) if cfg is not None else False


_MAX_SEQUENCE_PROVIDERS = 6


def _clean_sequence(raw: str | None) -> str | None:
    """Canonicalise a client ``sequence`` so it cannot fragment the cache.

    Resolves names/ids exactly like the controller, drops unknown tokens and
    duplicates, caps the length, and returns ``None`` when the result is the
    default order. Otherwise ``sequence=junk1`` and ``sequence=junk2`` would
    behave like the default but get their own cache entries and upstream calls.
    """
    if not raw:
        return None
    from src.fetch_controller import _SOURCE_ORDER, _normalize_sequence
    from src.sources import ALL_FETCHERS

    resolved = _normalize_sequence(raw)
    if resolved == [name for name in _SOURCE_ORDER if name in ALL_FETCHERS]:
        return None
    return ",".join(resolved[:_MAX_SEQUENCE_PROVIDERS])


def _lower_or_none(value):
    """Tolerate case/whitespace in enum-style query values (``tier=Word``)."""
    if isinstance(value, str):
        value = value.strip().lower()
        return value or None
    return value


def _json_bytes(obj) -> bytes:
    return dumps_bytes(obj)


def _etag_response(
    request: Request,
    body,
    cache_label: str,
    cache_tier: str | None = None,
    etag: str | None = None,
    cache_control: str = "public, max-age=3600",
) -> Response:
    """Return a JSON response with precomputed ETag, X-Cache, X-Cache-Tier, and 304 support."""
    body_bytes = body.encode("utf-8") if isinstance(body, str) else body
    if etag is None:
        etag = '"' + hashlib.sha256(body_bytes).hexdigest()[:32] + '"'
    inm = request.headers.get("if-none-match", "")
    # RFC 9110 weak comparison: CDNs/proxies (e.g. Render edge) often convert strong
    # ETags to weak W/"..." validators, so strip the W/ prefix when matching.
    norm_etag = etag[2:] if etag.startswith("W/") else etag
    candidates = {
        (part.strip()[2:] if part.strip().startswith("W/") else part.strip())
        for part in inm.split(",")
        if part.strip()
    }
    headers = {
        "ETag": etag,
        "X-Cache": cache_label,
        "Cache-Control": cache_control,
    }
    if cache_tier:
        headers["X-Cache-Tier"] = cache_tier
    if "*" in candidates or norm_etag in candidates:
        return Response(status_code=304, headers=headers)
    return Response(content=body_bytes, media_type="application/json", headers=headers)


def _load_config():
    try:
        from src.user_config import get_user_config

        return get_user_config()
    except Exception as exc:  # pragma: no cover - config is best-effort
        logger.warning("could not load user config: %s", exc)
        return None


def _tier_from_config(cfg) -> str:
    explicit = getattr(cfg, "default_tier", None)
    if explicit:
        return str(explicit).strip().lower()
    ts = bool(getattr(cfg, "default_timestamps", False))
    wl = bool(getattr(cfg, "default_word", False))
    sy = bool(getattr(cfg, "default_syllabus", False))
    if ts and sy:
        return "syllable"
    if ts and wl:
        return "word"
    if ts:
        return "line"
    return "plain"


def _view_source_matches(body_bytes: bytes, sequence_value: str) -> bool:
    """Return True if a cached v2 view body's ``src`` is allowed by ``sequence_value``."""
    try:
        from src.core.jsonx import loads as _loads
        from src.fetch_controller import _normalize_sequence

        obj = _loads(body_bytes)
        if not isinstance(obj, dict):
            return False
        src = str(obj.get("src") or "").strip().lower()
        if not src:
            return False
        return src in set(_normalize_sequence(sequence_value))
    except Exception:
        return False


_LYRICS_RESPONSES: dict[int | str, dict[str, Any]] = {
    400: {"description": "Missing/oversized artist or song, bad tier or bad duration."},
    404: {"description": "No provider had the song (`not_found` / `no_match` / `tier_unavailable`)."},
    503: {"description": "All providers unavailable, or AI not configured for translate/romanize."},
}


# ``/lyrics/`` and ``/v2/lyrics`` are kept as hidden aliases of ``/lyrics`` so
# existing clients keep working while /docs lists the endpoint once.
@router.get(
    "/lyrics",
    tags=["Lyrics"],
    summary="Fetch lyrics",
    responses=_LYRICS_RESPONSES,
    dependencies=[Depends(rate_limit)],
)
@router.get("/lyrics/", include_in_schema=False, dependencies=[Depends(rate_limit)])
@router.get("/v2/lyrics", include_in_schema=False, dependencies=[Depends(rate_limit)])
async def v2_lyrics(
    request: Request,
    background_tasks: BackgroundTasks,
    artist: str = Query(..., description="Artist name.", examples=["The Beatles"]),
    song: str = Query(..., description="Song title.", examples=["Imagine"]),
    tier: Annotated[
        Literal["plain", "line", "word", "syllable"] | None,
        BeforeValidator(_lower_or_none),  # keep accepting `TIER=Line`
        Query(description="Sync level wanted. Default `line`. Overrides the legacy flags below."),
    ] = None,
    allow_lower: Annotated[
        DefaultOnFlag,
        Query(description="If the requested tier is unavailable, return the best lower tier instead of 404."),
    ] = None,
    lite: Annotated[Flag, Query(description="Compact payload (drops src/artist/title/dur).")] = None,
    fields: str | None = Query(None, description="Comma-separated response fields to keep (`v` and `tier` always stay)."),
    translate: Annotated[Flag, Query(description="Translate lyrics (needs a Groq key).")] = None,
    romanize: Annotated[Flag, Query(description="Romanize lyrics (needs a Groq key).")] = None,
    lang: str | None = Query(None, description="Target language for translate/romanize (e.g. `en`, `hindi`)."),
    language: str | None = Query(None, description="Alias of `lang`."),
    fast: Annotated[Flag, Query(description="Query providers in parallel (lower latency, more quota).")] = None,
    duration: str | None = Query(None, description="Expected track length in seconds, used to reject wrong versions."),
    sequence: str | None = Query(
        None, description="Provider order: comma-separated names or ids, e.g. `lrclib,netease` or `2,4`."
    ),
    pass_param: Annotated[
        Flag,
        Query(alias="pass", description="Only use providers in `sequence`, with no fallback."),
    ] = None,
    config: Annotated[Flag, Query(description="Inherit unset options from the server's `.lyrica.config`.")] = None,
    timestamps: Annotated[Flag, Query(description="Legacy v1 flag: line sync. Ignored when `tier` is set.")] = None,
):
    """Lyrics in the lean v2 format (also served at the legacy `/lyrics` and `/lyrics/`).

    `tier` picks the sync level: `plain` < `line` < `word` < `syllable`.
    Add `config=true` to inherit defaults from `.lyrica.config`.
    """
    config_mode = _as_bool(config)
    cfg = _load_config() if config_mode else None

    raw_artist = artist
    raw_song = song
    artist = _sanitize_text(raw_artist)
    song = _sanitize_text(raw_song)
    if len(raw_artist.strip()) > _MAX_TEXT_LEN or len(raw_song.strip()) > _MAX_TEXT_LEN:
        return JSONResponse(
            {"status": "error", "error": {
                "message": f"artist and song must each be at most {_MAX_TEXT_LEN} characters",
                "timestamp": datetime.now(timezone.utc).isoformat()}},
            status_code=400,
        )
    if not artist or not song:
        return JSONResponse({"err": "missing_artist_or_song"}, status_code=400)
    # Fast-reject obvious HTML/script tags and path traversal instead of stalling upstream providers.
    for val in (raw_artist, raw_song):
        if "../" in val or "..\\" in val or re.search(r"<\s*/?\s*[a-zA-Z]", val):
            return JSONResponse({"err": "invalid_input"}, status_code=400)

    # Precedence: explicit tier > legacy timestamps flag > .lyrica.config > "line".
    tier_raw: str | None = tier
    if tier_raw is None and timestamps is not None:
        tier_raw = requested_tier(_as_bool(timestamps), False, False)
    if tier_raw is None and cfg is not None:
        tier_raw = _tier_from_config(cfg)
    resolved_tier = normalize_tier(tier_raw if tier_raw is not None else "line")
    if resolved_tier is None:
        return JSONResponse({"err": "bad_tier", "allowed": list(TIERS)}, status_code=400)
    tier_name: str = resolved_tier

    lite_mode = _as_bool(lite)
    if allow_lower is not None:
        allow_lower_tier = allow_lower != "false"
    elif cfg is not None:
        cfg_allow = getattr(cfg, "allow_lower_tier", None)
        allow_lower_tier = True if cfg_allow is None else bool(cfg_allow)
    else:
        allow_lower_tier = True
    cfg_meta = getattr(cfg, "include_metadata", None) if cfg is not None else None
    if cfg is not None and cfg_meta is None:
        cfg_meta = getattr(cfg, "default_metadata", False)
    include_metadata = bool(cfg_meta) if cfg is not None else False
    raw_fields = {part.strip() for part in (fields or "").split(",") if part.strip()}
    if raw_fields:
        if raw_fields - VALID_LEAN_FIELDS:
            return JSONResponse(
                {"err": "bad_fields", "allowed": sorted(VALID_LEAN_FIELDS)},
                status_code=400,
            )
        fields_set = raw_fields
    else:
        fields_set = None
    do_translate = _flag(translate, cfg, "default_translate")
    do_romanize = _flag(romanize, cfg, "default_romanize")
    lang_default = getattr(cfg, "default_language", "en") if cfg else "en"
    raw_lang = _sanitize_text(lang or language or lang_default, 40).lower() or "en"
    target_language = normalize_language(raw_lang)
    if target_language is None:
        return JSONResponse(
            {"err": "bad_language", "allowed": sorted(set(SUPPORTED_LANGUAGES.values()))},
            status_code=400,
        )
    fast_mode = _flag(fast, cfg, "default_fast")
    do_pass = _as_bool(pass_param)
    raw_sequence = _sanitize_text(sequence or "", 120)
    sequence_value = _clean_sequence(raw_sequence)
    if do_pass and raw_sequence.strip():
        from src.core import providers
        from src.fetch_controller import _SOURCE_BY_ID
        from src.sources import ALL_FETCHERS

        matched_names: list[str] = []
        for part in raw_sequence.split(","):
            tok = part.strip()
            if not tok:
                continue
            try:
                name = _SOURCE_BY_ID[int(tok)]
            except (ValueError, KeyError):
                name = tok.lower()
            if name in ALL_FETCHERS:
                matched_names.append(name)
        if not matched_names:
            return JSONResponse({"err": "bad_sequence"}, status_code=400)
        if all(providers.get_state(name).state == "disabled" for name in matched_names):
            return JSONResponse({"err": "provider_disabled"}, status_code=503)

    want_ts = tier_name != "plain"
    word_level = tier_name in ("word", "syllable")
    syllabus_level = tier_name == "syllable"
    try:
        expected_duration_ms = parse_duration_ms(duration)
    except ValueError:
        return JSONResponse({"err": "bad_duration"}, status_code=400)

    view_key = make_view_cache_key(
        artist,
        song,
        timestamps=want_ts,
        mood=False,
        metadata=include_metadata,
        translate=do_translate,
        romanize=do_romanize,
        language=target_language,
        word_level=word_level,
        syllabus=syllabus_level,
        sequence=sequence_value,
        duration_ms=expected_duration_ms,
        extra={
            "v2": 1,
            "tier": tier_name,
            "lite": lite_mode,
            "fields": sorted(fields_set) if fields_set else [],
        },
    )
    try:
        from src.engines import trending_engine
        trust_proxy = os.getenv("TRUST_PROXY", "0").strip().lower() in ("1", "true", "yes")
        peer = (request.client.host if request.client else "") or ""
        country_hdr = (request.headers.get("cf-ipcountry") or "US").strip().upper() if (trust_proxy and _is_trusted_proxy(peer)) else "US"
        country_code = country_hdr if len(country_hdr) == 2 and country_hdr.isalpha() else "US"
        trending_engine.record_user_query(_client_key(request), f"{artist} - {song}", country_code)
    except Exception:
        pass

    view_hit = None if do_pass else await load_view_async(view_key)
    if view_hit:
        from src.core.verifier import DURATION_TOLERANCE_MS

        body_bytes, hit_etag, hit_tier, hit_dur, is_stale = view_hit
        dur_ok = (
            not expected_duration_ms
            or not hit_dur
            or abs(int(hit_dur) - int(expected_duration_ms)) <= DURATION_TOLERANCE_MS
        )
        src_ok = True if not sequence_value else _view_source_matches(body_bytes, sequence_value)
        if dur_ok and src_ok:
            if not allow_lower_tier and tier_rank(hit_tier) < tier_rank(tier_name):
                return JSONResponse({"err": "tier_unavailable", "tier": hit_tier}, status_code=404)
            if is_stale:
                async def _swr_refresh() -> None:
                    from src.lyrics_core import _bg_refresh_sem
                    from src.core.singleflight import singleflight as _sf
                    sem = _bg_refresh_sem()
                    if sem.locked():
                        return
                    async with sem:
                        async with _sf.run_async(f"swr:{view_key}", timeout=70.0) as leader:
                            if not leader:
                                return
                            try:
                                r_res, _rt, _rk, r_meta = await _get_raw_lyrics_async(
                                    artist, song, timestamps=want_ts, pass_param=False,
                                    sequence=sequence_value, fast_mode=fast_mode, fast_timeout=20,
                                    word_level=word_level, syllabus=syllabus_level,
                                    expected_duration_ms=expected_duration_ms, allow_lower=allow_lower_tier,
                                )
                                if r_res is not None:
                                    r_actual = detect_tier(r_res)
                                    r_der = derive_view(r_res, tier_name)
                                    r_eff = tier_name if tier_rank(tier_name) <= tier_rank(r_actual) else r_actual
                                    r_tr = r_rom = None
                                    if r_der is not None and (do_translate or do_romanize) and get_key_manager().has_keys:
                                        r_tr, r_rom = await _run_ai_lines_async(
                                            r_der.get("data", r_der), do_translate, do_romanize, target_language
                                        )
                                    r_pay = to_lean(r_der, r_eff, lite=lite_mode, fields=fields_set)
                                    if r_tr and (not fields_set or "tr" in fields_set):
                                        r_pay["tr"] = r_tr
                                    if r_rom and (not fields_set or "rom" in fields_set):
                                        r_pay["rom"] = r_rom
                                    ai_missing = (do_translate and not r_tr) or (do_romanize and not r_rom)
                                    if _view_is_cacheable(tier_name, r_actual, r_meta) and not ai_missing:
                                        await save_view_async(view_key, r_pay, dumps_bytes(r_pay))
                            except Exception as exc:
                                logger.debug("SWR refresh failed for %r - %r: %s", artist, song, exc)

                try:
                    t = asyncio.get_running_loop().create_task(_swr_refresh())
                    _BG_TASKS.add(t)
                    t.add_done_callback(_BG_TASKS.discard)
                except RuntimeError:
                    pass
            hit_cc = "public, max-age=60" if tier_rank(hit_tier) < tier_rank(tier_name) else "public, max-age=3600"
            return _etag_response(
                request,
                body_bytes,
                cache_label="STALE" if is_stale else "HIT",
                cache_tier=hit_tier,
                etag=hit_etag,
                cache_control=hit_cc,
            )

    lookup_sem = _get_lookup_semaphore()
    acquired = False
    try:
        if isinstance(lookup_sem, _BoundedSemaphore):
            await lookup_sem.__aenter__()
            acquired = True
        elif isinstance(lookup_sem, asyncio.Semaphore):
            try:
                await asyncio.wait_for(lookup_sem.acquire(), timeout=_LOOKUP_QUEUE_TIMEOUT)
                acquired = True
            except asyncio.TimeoutError as exc:
                raise TimeoutError("Server busy, too many concurrent lookups") from exc
        else:
            if lookup_sem.locked():
                raise TimeoutError("Server busy, too many concurrent lookups")
            await lookup_sem.__aenter__()
            acquired = True
    except TimeoutError:
        return JSONResponse(
            {"err": "busy", "status": "error", "error": {"message": "Server busy, too many concurrent lookups"}},
            status_code=503,
            headers={"Retry-After": "5"},
        )

    try:
        try:
            raw_result, _raw_tier, _raw_key, raw_meta = await _get_raw_lyrics_async(
                artist,
                song,
                timestamps=want_ts,
                pass_param=do_pass,
                sequence=sequence_value,
                fast_mode=fast_mode,
                fast_timeout=20,
                word_level=word_level,
                syllabus=syllabus_level,
                expected_duration_ms=expected_duration_ms,
                allow_lower=allow_lower_tier,
                background_tasks=background_tasks,
            )
        except TimeoutError:
            return JSONResponse({"err": "timeout"}, status_code=504)
        except Exception as exc:
            logger.error("v2 fetch failed for %r - %r: %s", artist, song, exc)
            return JSONResponse({"err": "internal"}, status_code=500)

        if raw_result is None:
            outcome = raw_meta.get("outcome")
            if outcome == "not_found":
                return JSONResponse({"err": "not_found"}, status_code=404)
            if outcome == "rejected":
                return JSONResponse({"err": "no_match"}, status_code=404)
            return JSONResponse({"err": "upstream_unavailable"}, status_code=503)

        actual = detect_tier(raw_result)
        if tier_rank(actual) < tier_rank(tier_name) and not allow_lower_tier:
            return JSONResponse({"err": "tier_unavailable", "tier": actual}, status_code=404)

        derived = derive_view(raw_result, tier_name)
        effective_tier = tier_name if tier_rank(tier_name) <= tier_rank(actual) else actual

        translated = romanized = None
        if do_translate or do_romanize:
            if not get_key_manager().has_keys:
                return JSONResponse({"err": "ai_unavailable"}, status_code=503)
            try:
                translated, romanized = await _run_ai_lines_async(
                    derived.get("data", derived) if derived is not None else {},
                    do_translate,
                    do_romanize,
                    target_language,
                )
            except TimeoutError:
                return JSONResponse({"err": "timeout"}, status_code=504)
            except Exception as exc:
                logger.error("v2 AI processing failed for %r - %r: %s", artist, song, exc)
                return JSONResponse({"err": "ai_failed"}, status_code=502)

        metadata_obj = None
        if include_metadata:
            try:
                from src.metadata_extractor import format_metadata, get_song_metadata_async

                meta_res = await get_song_metadata_async(artist, song)
                if isinstance(meta_res, dict) and meta_res.get("success"):
                    metadata_obj = format_metadata(meta_res.get("metadata", {}))
            except Exception as exc:
                logger.warning("v2 metadata fetch failed for %r - %r: %s", artist, song, exc)
    finally:
        if acquired:
            lookup_sem.release()

    payload = to_lean(derived, effective_tier, lite=lite_mode, fields=fields_set)
    if translated and (not fields_set or "tr" in fields_set):
        payload["tr"] = translated
    if romanized and (not fields_set or "rom" in fields_set):
        payload["rom"] = romanized
    if metadata_obj is not None and not fields_set:
        payload["metadata"] = metadata_obj

    body_bytes = _json_bytes(payload)
    ai_missing = (do_translate and not translated) or (do_romanize and not romanized)
    is_lower_tier = tier_rank(effective_tier) < tier_rank(tier_name)
    is_incomplete = (
        raw_meta.get("outcome") in ("incomplete", "error")
        or bool(
            raw_meta.get("errors")
            or raw_meta.get("skipped")
            or raw_meta.get("timed_out")
            or raw_meta.get("held")
        )
    )
    if not do_pass and not is_incomplete and not ai_missing and _view_is_cacheable(tier_name, actual, raw_meta):
        try:
            await save_view_async(view_key, payload, body_bytes)
        except Exception as exc:
            logger.warning("v2 view cache save failed: %s", exc)

    if is_incomplete or ai_missing:
        cc = "no-store"
    elif is_lower_tier:
        cc = "public, max-age=60"
    else:
        cc = "public, max-age=3600"

    return _etag_response(request, body_bytes, cache_label="MISS", cache_tier=effective_tier, cache_control=cc)
