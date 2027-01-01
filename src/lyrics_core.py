"""Flask-free lyrics core.

Shared helpers extracted from the former Flask ``router.py`` so the ASGI app
(and tests) no longer depend on Flask. Pure Python + the existing business
modules; no web framework imports.
"""

from __future__ import annotations

import asyncio
import atexit
import hmac
import os
import re
import threading
import weakref
from contextlib import asynccontextmanager

from src.logger import get_logger
from src.config import ADMIN_KEY
from src.cache import (
    load_raw,  # noqa: F401
    load_raw_record,  # noqa: F401
    load_raw_record_async,
    make_lyrics_cache_key,
    make_lyrics_duration_key,
    save_raw,  # noqa: F401
    save_raw_async,
)
from src.core.negative_cache import negative_cache
from src.core.singleflight import singleflight
from src.core.tiers import detect_tier, requested_tier, tier_rank
from src.core.verifier import DURATION_TOLERANCE_MS
from src.fetch_controller import fetch_lyrics_controller
from src.groq_processor import process_lyrics

logger = get_logger("lyrics_core")

_IS_PRODUCTION = os.getenv("LYRICA_ENV", "").lower() == "production"
_MAX_TEXT_LEN = int(os.getenv("MAX_TEXT_LENGTH", "200"))


_thread_state = threading.local()
_LOOPS: "weakref.WeakSet[asyncio.AbstractEventLoop]" = weakref.WeakSet()


@atexit.register
def _close_thread_loops() -> None:
    """Close per-thread loops before interpreter teardown.

    Python otherwise destroys the selector's file descriptors first and then
    garbage-collects the loop, which emits a noisy "Invalid file descriptor: -1"
    warning on shutdown.
    """
    for loop in list(_LOOPS):
        if loop.is_closed() or loop.is_running():
            continue
        try:
            loop.close()
        except Exception:  # pragma: no cover - best effort during shutdown
            pass

def _error_details(exc: BaseException) -> dict:
    """Only expose raw exception text outside production.

    Upstream exception messages can contain internal hostnames, tokens, or
    filesystem paths. Clients still get the stable error envelope.
    """
    if _IS_PRODUCTION:
        return {}
    return {"details": str(exc)}


def _admin_key_ok(key: str | None) -> bool:
    """Constant-time admin key comparison."""
    if not ADMIN_KEY or not key:
        return False
    return hmac.compare_digest(str(key), str(ADMIN_KEY))


def _sanitize_text(value: str, max_len: int = _MAX_TEXT_LEN) -> str:
    """Strip control characters and bound user-controlled text fields."""
    value = re.sub(r"[\x00-\x1f\x7f]", " ", (value or "")).strip()
    return value[:max_len]

def _get_thread_loop() -> asyncio.AbstractEventLoop:
    """Return a reusable event loop for the current worker thread.

    ``asyncio.get_event_loop()`` raises in worker threads and the previous
    fallback created (and leaked) a brand-new loop on every request. Reusing a
    loop per thread keeps the shared httpx connection pool usable and avoids
    "Event loop is closed" errors under load.
    """
    loop = getattr(_thread_state, "loop", None)
    if loop is None or loop.is_closed():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        _thread_state.loop = loop
        _LOOPS.add(loop)
    return loop

def _run_coro_in_new_thread(coro, timeout: int):
    """Run a coroutine in a short-lived thread when this thread already has a
    running loop (e.g. an async view or a framework that manages its own)."""
    outcome: dict = {}

    def _runner():
        loop = asyncio.new_event_loop()
        try:
            asyncio.set_event_loop(loop)
            outcome["value"] = loop.run_until_complete(
                asyncio.wait_for(coro, timeout=timeout)
            )
        except BaseException as exc:  # propagated to the calling thread
            outcome["error"] = exc
        finally:
            try:
                from src.sources.base_fetcher import close_loop_http_client
                close_loop_http_client(loop)
            except Exception:
                pass
            try:
                loop.run_until_complete(loop.shutdown_asyncgens())
            except Exception:
                pass
            loop.close()

    thread = threading.Thread(target=_runner, name="lyrica-async", daemon=True)
    thread.start()
    thread.join(timeout + 5)
    if thread.is_alive():
        raise TimeoutError("Request timed out - operation took too long")
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")

def run_async(coro, timeout=30):
    """Run an async coroutine safely from a synchronous Flask view.

    Raises :class:`TimeoutError` (HTTP 504 at the route layer) rather than a
    generic exception, so clients receive the correct status code.
    """
    try:
        running = asyncio.get_running_loop()
    except RuntimeError:
        running = None

    if running is not None:
        return _run_coro_in_new_thread(coro, timeout)

    loop = _get_thread_loop()
    try:
        return loop.run_until_complete(asyncio.wait_for(coro, timeout=timeout))
    except (asyncio.TimeoutError, TimeoutError) as exc:
        logger.error("Async operation timed out after %ss", timeout)
        raise TimeoutError("Request timed out - operation took too long") from exc

def _has_lyrics_content(result: dict | None) -> bool:
    if not isinstance(result, dict):
        return False
    data = result.get("data", result)
    if not isinstance(data, dict):
        return False
    if data.get("lyrics") or data.get("plain_lyrics") or data.get("lyrics_text"):
        return True
    return bool(data.get("timed_lyrics"))


def _negative_scopes(timestamps: bool, word_level: bool, syllabus: bool, pass_param: bool):
    """Return ``(write_scope, read_scopes)`` for the negative cache.

    A "not found" only covers the providers that were actually asked. Word and
    syllable requests are restricted to the word-capable providers, so their
    miss says nothing about the general providers and must not hide the song
    from plain/line requests. A line-level miss asks every provider (any result
    counts as a fallback), so it does imply the narrower scopes.
    """
    if not timestamps:
        return "plain", ("plain", "line")
    if (word_level or syllabus) and not pass_param:
        return "word", ("word", "line")
    return "line", ("line",)


def _negative_key(raw_key: str, scope: str) -> str:
    return f"{raw_key}:nf:{scope}"


def _negative_hit(raw_key: str, scopes) -> bool:
    return any(negative_cache.get(_negative_key(raw_key, scope)) for scope in scopes)


def _miss_is_definitive(meta: dict) -> bool:
    """True if the miss is definitive enough to negative-cache.

    Held or skipped providers make the miss incomplete. Otherwise, either every
    tried provider answered cleanly, or a strong multi-provider consensus (>= 4
    not_found answers outnumbering errors) confirmed the song is absent even if
    1-2 slow upstreams timed out or returned rejected mismatches.
    """
    if meta.get("skipped") or meta.get("held"):
        return False
    not_found_count = len(meta.get("not_found") or ())
    error_count = len(meta.get("errors") or ())
    if meta.get("outcome") == "not_found" and not_found_count >= 4 and not_found_count > error_count:
        return True
    return not (
        meta.get("errors")
        or meta.get("timed_out")
        or meta.get("rejected")
    )


# How long a tier upgrade may search before the cached lower tier is returned.
_UPGRADE_TIMEOUT = float(os.getenv("LYRICA_UPGRADE_TIMEOUT", "8"))


def _view_is_cacheable(wanted_tier: str, actual_tier: str | None, meta: dict | None) -> bool:
    """Only cache a view that delivered the requested tier.

    A lower-tier view is cheap to rebuild from the raw cache, and the negative
    cache already stops repeat upstream searches. Caching it would hide a later
    upgrade for the whole TTL.
    """
    return tier_rank(actual_tier) >= tier_rank(wanted_tier)


def _duration_matches(record: dict | None, expected_duration_ms: int | None) -> bool:
    if not expected_duration_ms or not record:
        return True
    cached_dur = record.get("duration_ms")
    if not cached_dur:
        return True
    return abs(int(cached_dur) - int(expected_duration_ms)) <= DURATION_TOLERANCE_MS


def _source_matches(record: dict | None, sequence, pass_param: bool) -> bool:
    if not sequence or not record:
        return True
    src = (record.get("source") or "").strip().lower()
    if not src:
        return False
    from src.fetch_controller import _normalize_sequence
    allowed = set(_normalize_sequence(sequence))
    return src in allowed


_BG_REFRESH_SEMAPHORES: dict[int, asyncio.Semaphore] = {}
_BG_TASKS: set[asyncio.Task] = set()


class _FlightBox:
    __slots__ = ("result",)

    def __init__(self) -> None:
        self.result = None


_flight_lock = threading.Lock()
_flight_boxes: dict[str, _FlightBox] = {}


@asynccontextmanager
async def _shared_flight(key: str, timeout: float = 70.0):
    box = _FlightBox()
    with _flight_lock:
        existing = _flight_boxes.get(key)
        if existing is not None:
            box = existing
        else:
            _flight_boxes[key] = box
    leader = False
    try:
        async with singleflight.run_async(key, timeout=timeout) as leader:
            yield leader, box
    finally:
        if leader:
            with _flight_lock:
                if _flight_boxes.get(key) is box:
                    _flight_boxes.pop(key, None)


def _publish_flight(key: str, box: _FlightBox, value):
    with _flight_lock:
        box.result = value
        if _flight_boxes.get(key) is box:
            _flight_boxes.pop(key, None)
    return value


def _track_task(task: asyncio.Task) -> None:
    _BG_TASKS.add(task)
    task.add_done_callback(_BG_TASKS.discard)
_BG_REFRESH_MAX = max(1, int(os.getenv("LYRICA_BG_REFRESH_MAX", "4")))


def _bg_refresh_sem() -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    key = id(loop)
    sem = _BG_REFRESH_SEMAPHORES.get(key)
    if sem is None:
        sem = asyncio.Semaphore(_BG_REFRESH_MAX)
        _BG_REFRESH_SEMAPHORES[key] = sem
    return sem


def _trigger_background_upgrade(
    artist: str,
    song: str,
    raw_key: str,
    wanted: str,
    *,
    timestamps: bool,
    sequence,
    fast_mode: bool,
    fast_timeout: int,
    word_level: bool,
    syllabus: bool,
    background_tasks=None,
) -> None:
    """Silently try to upgrade a lower-tier cached entry in the background."""
    upgrade_marker = f"{raw_key}:tier:{wanted}"
    if negative_cache.get(upgrade_marker):
        return

    async def _async_worker() -> None:
        sem = _bg_refresh_sem()
        if sem.locked():
            return
        async with sem:
            try:
                async with singleflight.run_async(raw_key, timeout=70.0) as leader:
                    if not leader:
                        return
                    rec_pair = await load_raw_record_async(raw_key, min_tier=wanted)
                    if rec_pair and tier_rank(rec_pair[0].get("tier")) >= tier_rank(wanted):
                        return
                    if negative_cache.get(upgrade_marker):
                        return
                    meta: dict = {}
                    result = await asyncio.wait_for(
                        fetch_lyrics_controller(
                            artist,
                            song,
                            timestamps=timestamps,
                            pass_param=False,
                            sequence=sequence,
                            fast_mode=fast_mode,
                            fast_timeout=fast_timeout,
                            word_level=word_level,
                            syllabus=syllabus,
                            meta=meta,
                            min_tier=wanted,
                        ),
                        timeout=60,
                    )
                    if isinstance(result, dict) and result.get("status") == "success" and _has_lyrics_content(result):
                        detected = detect_tier(result)
                        await save_raw_async(
                            raw_key,
                            result,
                            detected,
                            confidence=meta.get("confidence"),
                        )
                        if tier_rank(detected) < tier_rank(wanted) and _miss_is_definitive(meta):
                            negative_cache.set(upgrade_marker, "tier_unavailable")
                    elif _miss_is_definitive(meta):
                        negative_cache.set(upgrade_marker, "tier_unavailable")
            except Exception as exc:
                logger.debug("Background upgrade failed for %r - %r: %s", artist, song, exc)

    if background_tasks is not None:
        background_tasks.add_task(_async_worker)
    else:
        try:
            _track_task(asyncio.get_running_loop().create_task(_async_worker()))
        except RuntimeError:
            pass


async def _get_raw_lyrics_async(
    artist: str,
    song: str,
    *,
    timestamps: bool,
    pass_param: bool,
    sequence,
    fast_mode: bool,
    fast_timeout: int,
    word_level: bool,
    syllabus: bool,
    expected_duration_ms: int | None = None,
    allow_lower: bool = True,
    background_tasks=None,
):
    """Native-async raw lyrics resolver (no private threadpool or per-thread loops)."""
    primary_key = make_lyrics_cache_key(artist, song)
    wanted = requested_tier(timestamps, word_level, syllabus)

    primary_pair = await load_raw_record_async(primary_key, min_tier=wanted)
    primary_rec = primary_pair[0] if (primary_pair and not primary_pair[1]) else None

    target_key = primary_key
    cached_rec = primary_rec
    if expected_duration_ms and primary_rec and not _duration_matches(primary_rec, expected_duration_ms):
        target_key = make_lyrics_duration_key(artist, song, expected_duration_ms)
        sec_pair = await load_raw_record_async(target_key, min_tier=wanted)
        cached_rec = sec_pair[0] if (sec_pair and not sec_pair[1]) else None

    if cached_rec and _source_matches(cached_rec, sequence, pass_param):
        c_tier = cached_rec.get("tier") or "plain"
        if tier_rank(c_tier) >= tier_rank(wanted):
            return cached_rec["result"], c_tier, target_key, {"outcome": "hit"}
    lower_tier_fallback = (cached_rec["result"], cached_rec.get("tier") or "plain") if (cached_rec and _source_matches(cached_rec, sequence, pass_param)) else None
    upgrade_marker = f"{target_key}:tier:{wanted}"

    if lower_tier_fallback:
        upgrade_neg: str | None = await asyncio.to_thread(negative_cache.get, upgrade_marker)
        if upgrade_neg:
            return lower_tier_fallback[0], lower_tier_fallback[1], target_key, {"outcome": "hit"}

    neg_write_scope, neg_read_scopes = _negative_scopes(timestamps, word_level, syllabus, pass_param)
    if await asyncio.to_thread(_negative_hit, target_key, neg_read_scopes):
        if lower_tier_fallback:
            return lower_tier_fallback[0], lower_tier_fallback[1], target_key, {"outcome": "hit"}
        return None, None, target_key, {"outcome": "not_found"}

    flight_key = f"{target_key}:{wanted}:{sequence or ''}:{int(pass_param)}:{(expected_duration_ms or 0) // 5000}"
    async with _shared_flight(flight_key, timeout=70.0) as (leader, box):
        if not leader:
            if box.result is not None:
                return box.result
            rec_pair = await load_raw_record_async(target_key, min_tier=wanted)
            rec = rec_pair[0] if (rec_pair and not rec_pair[1]) else None
            if rec and _source_matches(rec, sequence, pass_param):
                return rec["result"], rec.get("tier") or "plain", target_key, {"outcome": "hit"}
            if await asyncio.to_thread(_negative_hit, target_key, neg_read_scopes):
                return None, None, target_key, {"outcome": "not_found"}
            if lower_tier_fallback:
                return lower_tier_fallback[0], lower_tier_fallback[1], target_key, {"outcome": "incomplete"}
            return None, None, target_key, {"outcome": "incomplete"}

        rec_pair = await load_raw_record_async(target_key, min_tier=wanted)
        rec = rec_pair[0] if (rec_pair and not rec_pair[1]) else None
        if rec and _source_matches(rec, sequence, pass_param) and tier_rank(rec.get("tier")) >= tier_rank(wanted):
            return _publish_flight(flight_key, box, (rec["result"], rec.get("tier") or "plain", target_key, {"outcome": "hit"}))
        if not rec and await asyncio.to_thread(_negative_hit, target_key, neg_read_scopes):
            return _publish_flight(flight_key, box, (None, None, target_key, {"outcome": "not_found"}))

        meta: dict = {}
        fetch_kwargs = {}
        if lower_tier_fallback:
            fetch_kwargs["min_tier"] = wanted
        try:
            result = await asyncio.wait_for(
                fetch_lyrics_controller(
                    artist,
                    song,
                    timestamps=timestamps,
                    pass_param=pass_param,
                    sequence=sequence,
                    fast_mode=fast_mode,
                    fast_timeout=fast_timeout,
                    word_level=word_level,
                    syllabus=syllabus,
                    meta=meta,
                    expected_duration_ms=expected_duration_ms,
                    **fetch_kwargs,
                ),
                timeout=_UPGRADE_TIMEOUT if lower_tier_fallback else 60,
            )
        except asyncio.TimeoutError as exc:
            if lower_tier_fallback:
                meta["outcome"] = "incomplete"
                return _publish_flight(flight_key, box, (lower_tier_fallback[0], lower_tier_fallback[1], target_key, meta))
            raise TimeoutError("Request timed out - operation took too long") from exc

        if result is not None and not isinstance(result, dict):
            meta["outcome"] = "invalid"
            return _publish_flight(flight_key, box, (None, None, target_key, meta))

        if isinstance(result, dict) and result.get("status") == "success" and _has_lyrics_content(result):
            detected = detect_tier(result)
            save_key = target_key
            if expected_duration_ms and primary_rec and target_key == primary_key and not _duration_matches(primary_rec, expected_duration_ms):
                save_key = make_lyrics_duration_key(artist, song, expected_duration_ms)

            existing_pair = await load_raw_record_async(save_key)
            existing = existing_pair[0] if (existing_pair and not existing_pair[1]) else None
            if existing and tier_rank(existing.get("tier")) >= tier_rank(detected):
                if _source_matches(existing, sequence, pass_param):
                    result, detected = existing["result"], existing.get("tier") or "plain"
            else:
                try:
                    await save_raw_async(
                        save_key,
                        result,
                        detected,
                        confidence=meta.get("confidence"),
                    )
                except Exception as exc:
                    logger.warning("Raw cache save failed for %r - %r: %s", artist, song, exc)
            if tier_rank(detected) < tier_rank(wanted) and _miss_is_definitive(meta):
                await asyncio.to_thread(negative_cache.set, upgrade_marker, "tier_unavailable")
            return _publish_flight(flight_key, box, (result, detected, save_key, meta))

        if (
            meta.get("outcome") == "not_found"
            and not lower_tier_fallback
            and not pass_param
            and not sequence
            and bool(meta.get("not_found"))
            and _miss_is_definitive(meta)
        ):
            await asyncio.to_thread(negative_cache.set, _negative_key(target_key, neg_write_scope), "not_found")
        elif meta.get("outcome") == "error":
            logger.warning(
                "All providers errored for %r - %r (attempts=%s, errors=%s)",
                artist,
                song,
                meta.get("attempts"),
                len(meta.get("errors", [])),
            )

        if lower_tier_fallback:
            if _miss_is_definitive(meta):
                await asyncio.to_thread(negative_cache.set, upgrade_marker, "tier_unavailable")
            return _publish_flight(flight_key, box, (lower_tier_fallback[0], lower_tier_fallback[1], target_key, meta))
        return _publish_flight(flight_key, box, (None, None, target_key, meta))


def _get_raw_lyrics(
    artist: str,
    song: str,
    *,
    timestamps: bool,
    pass_param: bool,
    sequence,
    fast_mode: bool,
    fast_timeout: int,
    word_level: bool,
    syllabus: bool,
    expected_duration_ms: int | None = None,
    allow_lower: bool = True,
):
    """Sync wrapper around :func:`_get_raw_lyrics_async` for legacy/test callers."""
    return run_async(
        _get_raw_lyrics_async(
            artist,
            song,
            timestamps=timestamps,
            pass_param=pass_param,
            sequence=sequence,
            fast_mode=fast_mode,
            fast_timeout=fast_timeout,
            word_level=word_level,
            syllabus=syllabus,
            expected_duration_ms=expected_duration_ms,
            allow_lower=allow_lower,
        ),
        timeout=75,
    )


async def _run_ai_lines_async(data: dict, translate: bool, romanize: bool, language: str):
    """Async Groq translation/romanization directly on the running event loop."""
    timed = data.get("timed_lyrics") or []
    if timed:
        lines = [str(entry.get("text", "")) for entry in timed if isinstance(entry, dict)]
    else:
        raw = data.get("lyrics") or data.get("plain_lyrics") or ""
        lines = str(raw).split("\n") if raw else []
    if not lines:
        return None, None
    try:
        groq_result = await asyncio.wait_for(
            process_lyrics(
                lyrics_lines=lines,
                target_language=language,
                translate=translate,
                romanize=romanize,
            ),
            timeout=120,
        )
    except asyncio.TimeoutError as exc:
        raise TimeoutError("AI processing timed out") from exc
    return groq_result.get("translated"), groq_result.get("romanized")


def _run_ai_lines(data: dict, translate: bool, romanize: bool, language: str):
    """Sync wrapper for :func:`_run_ai_lines_async`."""
    return run_async(_run_ai_lines_async(data, translate, romanize, language), timeout=125)
