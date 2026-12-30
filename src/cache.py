import os
import hashlib
import tempfile
from time import time
from typing import Optional, Dict, Any, Iterable
from collections import OrderedDict
import threading
from src.config import CACHE_DIR, CACHE_TTL, REDIS_URL, RATE_LIMIT_STORAGE_URI
from src.core.jsonx import dumps_bytes as _json_dumps_bytes, dumps_str as _json_dumps, loads as _json_loads
from src.logger import get_logger

logger = get_logger("cache")

# Ensure cache directory exists for disk cache fallback
os.makedirs(CACHE_DIR, exist_ok=True)

CACHE_VERSION = "v10"  # bump this if response format, stored shape, or key identity changes

# Resolved once at import time — getenv() in cache hot paths is measurable
# under high request rates and makes TTLs inconsistent mid-request.
_IS_PRODUCTION = os.getenv("LYRICA_ENV", "").lower() == "production"
_L1_TTL = min(CACHE_TTL, 43200) if _IS_PRODUCTION else min(CACHE_TTL, 3600)
_REDIS_SCAN_BATCH = 500
_REDIS_KEY_PREFIX = "lyrica:lyrics:"


_DISK_MAX_FILES = max(100, int(os.getenv("LYRICA_DISK_MAX_FILES", "5000")))
_DISK_MAX_BYTES = max(1024 * 1024, int(os.getenv("LYRICA_DISK_MAX_BYTES", str(256 * 1024 * 1024))))
_SWEEP_EVERY_N_WRITES = 64
_SWEEP_LOCK = threading.Lock()
_WRITE_COUNTS: dict[str, int] = {}


def maybe_sweep_disk_dir(directory: str, *, max_files: int, max_bytes: int, force: bool = False) -> int:
    """Periodically evict oldest .json cache files when a directory exceeds its file or byte cap."""
    if not force:
        with _SWEEP_LOCK:
            count = _WRITE_COUNTS.get(directory, 0) + 1
            if count < _SWEEP_EVERY_N_WRITES:
                _WRITE_COUNTS[directory] = count
                return 0
            _WRITE_COUNTS[directory] = 0

    if not _SWEEP_LOCK.acquire(blocking=False):
        return 0
    removed = 0
    try:
        entries: list[tuple[float, int, str]] = []
        total_bytes = 0
        try:
            with os.scandir(directory) as it:
                for entry in it:
                    if not entry.name.endswith(".json") or not entry.is_file(follow_symlinks=False):
                        continue
                    try:
                        st = entry.stat(follow_symlinks=False)
                        entries.append((st.st_mtime, st.st_size, entry.path))
                        total_bytes += st.st_size
                    except OSError:
                        continue
        except OSError:
            return 0

        if len(entries) <= max_files and total_bytes <= max_bytes:
            return 0

        entries.sort(key=lambda item: item[0])  # oldest mtime first
        remaining = len(entries)
        for _mtime, size, path in entries:
            if remaining <= max_files and total_bytes <= max_bytes:
                break
            try:
                os.remove(path)
                removed += 1
                remaining -= 1
                total_bytes -= size
            except OSError:
                continue
        if removed:
            logger.info("Disk cache sweep in %s removed %d files", directory, removed)
    finally:
        _SWEEP_LOCK.release()
    return removed


def _atomic_write(path: str, payload: str) -> None:
    """Write a cache file atomically.

    Disk cache writes previously truncated the destination file in place, so a
    crash or two concurrent writers could leave a permanently corrupt JSON file.
    ``os.replace`` is atomic on POSIX and NTFS.
    """
    directory = os.path.dirname(path) or "."
    os.makedirs(directory, exist_ok=True)
    fd, tmp_path = tempfile.mkstemp(prefix=".lyrica-", suffix=".tmp", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                # fsync is not available on every filesystem (e.g. some tmpfs)
                pass
        os.replace(tmp_path, path)
    except BaseException:
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise


def _scan_redis_keys(client, pattern: str) -> Iterable[str]:
    """Yield Redis keys using SCAN instead of the blocking KEYS command."""
    scan_iter = getattr(client, "scan_iter", None)
    if scan_iter is not None:
        yield from scan_iter(match=pattern, count=_REDIS_SCAN_BATCH)
        return
    # Very old / fake clients may not implement scan_iter.
    for key in client.keys(pattern):
        yield key


_GRACE_TTL = max(0, int(os.getenv("LYRICA_CACHE_GRACE_TTL", str(7 * 86400))))
def _default_l1_max_bytes() -> int:
    raw = os.getenv("LYRICA_L1_MAX_MB", "").strip()
    if raw:
        return max(1, int(raw)) * 1024 * 1024
    try:
        from src.core.profiles import resolve_profile
        return max(1, int(resolve_profile().l1_max_mb)) * 1024 * 1024
    except Exception:
        return 96 * 1024 * 1024


_L1_MAX_BYTES = _default_l1_max_bytes()


# ── L1: In-Memory Byte-Bounded LRU Cache ─────────────────────────────────────
class _MemoryLRUCache:
    """Thread-safe byte-bounded in-memory LRU cache with soft/hard TTL."""

    def __init__(self, max_bytes: int = _L1_MAX_BYTES):
        self._max_bytes = max_bytes
        # key -> (soft_exp, hard_exp, size_bytes, is_raw_bytes, payload)
        # For raw/dict entries: is_raw_bytes=True, payload=bytes (parsed lazily on get)
        # For pre-rendered views: is_raw_bytes=False, payload=(body_bytes, etag, tier, dur_ms)
        self._cache: OrderedDict[str, tuple[float, float, int, bool, Any]] = OrderedDict()
        self._total_bytes = 0
        self._evictions = 0
        self._lock = threading.Lock()

    def _delete_locked(self, key: str) -> None:
        item = self._cache.pop(key, None)
        if item is not None:
            self._total_bytes = max(0, self._total_bytes - item[2])

    def _evict_if_needed_locked(self) -> None:
        while self._total_bytes > self._max_bytes and len(self._cache) > 1:
            _k, item = self._cache.popitem(last=False)
            self._total_bytes = max(0, self._total_bytes - item[2])
            self._evictions += 1

    def get_entry(self, key: str) -> Optional[tuple[Any, bool, bool]]:
        """Return ``(payload, is_raw_bytes, is_stale)`` or ``None`` if absent/hard-expired."""
        now = time()
        with self._lock:
            item = self._cache.get(key)
            if item is None:
                return None
            soft_exp, hard_exp, _sz, is_raw, payload = item
            if now > hard_exp:
                self._delete_locked(key)
                return None
            self._cache.move_to_end(key)
            return payload, is_raw, (now > soft_exp)

    def get(self, key: str) -> Optional[Any]:
        res = self.get_entry(key)
        if res is None:
            return None
        payload, is_raw, is_stale = res
        if is_stale:
            return None
        if is_raw:
            return _json_loads(payload)
        body_bytes, etag, tier, dur = payload
        return {"result": _json_loads(body_bytes), "body": body_bytes, "etag": etag, "tier": tier, "dur": dur}

    def get_with_stale(self, key: str) -> Optional[tuple[Any, bool]]:
        res = self.get_entry(key)
        if res is None:
            return None
        payload, is_raw, is_stale = res
        if is_raw:
            return _json_loads(payload), is_stale
        body_bytes, etag, tier, dur = payload
        return {"result": _json_loads(body_bytes), "body": body_bytes, "etag": etag, "tier": tier, "dur": dur}, is_stale

    def set(self, key: str, value: Any, ttl: int, grace: int = _GRACE_TTL) -> None:
        now = time()
        soft_exp = now + ttl
        hard_exp = soft_exp + grace
        raw_bytes = value if isinstance(value, (bytes, bytearray)) else _json_dumps_bytes(value)
        size = len(raw_bytes)
        with self._lock:
            self._delete_locked(key)
            self._cache[key] = (soft_exp, hard_exp, size, True, bytes(raw_bytes))
            self._total_bytes += size
            self._evict_if_needed_locked()

    def set_view(self, key: str, body_bytes: bytes, etag: str, tier: Optional[str], dur_ms: Optional[int], ttl: int, grace: int = _GRACE_TTL) -> None:
        now = time()
        soft_exp = now + ttl
        hard_exp = soft_exp + grace
        size = len(body_bytes)
        with self._lock:
            self._delete_locked(key)
            self._cache[key] = (soft_exp, hard_exp, size, False, (body_bytes, etag, tier, dur_ms))
            self._total_bytes += size
            self._evict_if_needed_locked()

    def clear(self) -> None:
        with self._lock:
            self._cache.clear()
            self._total_bytes = 0

    def size(self) -> int:
        with self._lock:
            return len(self._cache)

    def bytes_used(self) -> int:
        with self._lock:
            return self._total_bytes

    def evictions(self) -> int:
        with self._lock:
            return self._evictions


_MEMORY_CACHE = _MemoryLRUCache(max_bytes=_L1_MAX_BYTES)


# ── L2: Redis Client Singleton ───────────────────────────────────────────────
_REDIS_CLIENT = None
_REDIS_INITIALIZED = False
_REDIS_NEXT_RETRY_AT = 0.0
_REDIS_RETRY_BACKOFF = 5.0
_REDIS_LOCK = threading.Lock()


def get_redis_client():
    """Lazily initialize and return Redis client if configured and available.

    Retries with exponential backoff (5s -> 60s) if Redis was unreachable on an
    earlier attempt, instead of permanently disabling L2 for the process lifetime.
    """
    global _REDIS_CLIENT, _REDIS_INITIALIZED, _REDIS_NEXT_RETRY_AT, _REDIS_RETRY_BACKOFF
    if _REDIS_CLIENT is not None:
        return _REDIS_CLIENT
    if _REDIS_INITIALIZED and time() < _REDIS_NEXT_RETRY_AT:
        return None

    with _REDIS_LOCK:
        if _REDIS_CLIENT is not None:
            return _REDIS_CLIENT
        now = time()
        if _REDIS_INITIALIZED and now < _REDIS_NEXT_RETRY_AT:
            return None

        target_url = REDIS_URL or (RATE_LIMIT_STORAGE_URI if str(RATE_LIMIT_STORAGE_URI).startswith("redis") else "")
        if not target_url:
            _REDIS_INITIALIZED = True
            _REDIS_NEXT_RETRY_AT = float("inf")
            _REDIS_CLIENT = None
            return None

        try:
            import redis
            client = redis.from_url(
                target_url,
                decode_responses=True,
                socket_timeout=2.0,
                socket_connect_timeout=2.0,
                health_check_interval=30,
            )
            client.ping()
            _REDIS_CLIENT = client
            _REDIS_INITIALIZED = True
            _REDIS_NEXT_RETRY_AT = 0.0
            _REDIS_RETRY_BACKOFF = 5.0
            logger.info("Redis L2 cache connected successfully")
        except Exception as e:
            _REDIS_INITIALIZED = True
            _REDIS_CLIENT = None
            _REDIS_NEXT_RETRY_AT = now + _REDIS_RETRY_BACKOFF
            _REDIS_RETRY_BACKOFF = min(60.0, _REDIS_RETRY_BACKOFF * 2.0)
            tls_hint = ""
            if target_url.startswith("redis://") and (
                "upstash.io" in target_url.lower() or "closed by server" in str(e).lower()
            ):
                tls_hint = " (Hint: Upstash and TLS-only Redis servers require 'rediss://' instead of 'redis://')"
            logger.warning(
                f"Redis cache initialization failed, falling back to disk/memory cache (retrying later): {e}{tls_hint}"
            )

        return _REDIS_CLIENT


def make_cache_key(
    artist: str,
    song: str,
    timestamps: bool,
    sequence: Optional[str],
    fast: bool,
    mood: bool,
    metadata: bool,
    translate: bool = False,
    romanize: bool = False,
    language: str = "en",
    word_level: bool = False,
    syllabus: bool = False,
    pass_param: bool = False,
) -> str:
    """Backwards-compatible alias for the per-view key.

    New code should call :func:`make_view_cache_key` explicitly and use
    :func:`make_lyrics_cache_key` for the shared raw entry.
    """
    return make_view_cache_key(
        artist,
        song,
        timestamps=timestamps,
        sequence=sequence,
        mood=mood,
        metadata=metadata,
        translate=translate,
        romanize=romanize,
        language=language,
        word_level=word_level,
        syllabus=syllabus,
        pass_param=pass_param,
    )


def _hash_payload(payload: dict) -> str:
    raw = _json_dumps(payload)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def make_lyrics_cache_key(
    artist: str,
    song: str,
    sequence=None,
    pass_param: bool = False,
    duration_ms: Optional[int] = None,
) -> str:
    """Canonical key for the raw (richest-tier) lyrics entry.

    Keyed by song identity only (``normalize_identity(artist, song)`` +
    ``CACHE_VERSION``). ``sequence``, ``pass_param``, and ``duration_ms`` are
    evaluated as read-time filters rather than fragmenting the cache key.
    """
    from src.core.normalizer import normalize_identity

    artist_norm, song_norm = normalize_identity(artist, song)
    payload = {
        "v": CACHE_VERSION,
        "kind": "raw",
        "artist": artist_norm,
        "song": song_norm,
    }
    return _hash_payload(payload)


def make_lyrics_duration_key(artist: str, song: str, duration_ms: int) -> str:
    """Secondary raw key used only when a request's duration mismatches the primary entry."""
    from src.core.normalizer import duration_bucket, normalize_identity

    artist_norm, song_norm = normalize_identity(artist, song)
    payload = {
        "v": CACHE_VERSION,
        "kind": "raw_dur",
        "artist": artist_norm,
        "song": song_norm,
        "dur": duration_bucket(duration_ms),
    }
    return _hash_payload(payload)


def make_view_cache_key(
    artist: str,
    song: str,
    timestamps: bool = False,
    sequence=None,
    mood: bool = False,
    metadata: bool = False,
    translate: bool = False,
    romanize: bool = False,
    language: str = "en",
    word_level: bool = False,
    syllabus: bool = False,
    pass_param: bool = False,
    extra: Optional[dict] = None,
    duration_ms: Optional[int] = None,
) -> str:
    """Key for a rendered response (render-affecting parameters only).

    ``fast``, ``sequence``, ``pass_param``, and ``duration_ms`` are excluded.
    """
    from src.core.normalizer import normalize_identity

    artist_norm, song_norm = normalize_identity(artist, song)
    payload = {
        "v": CACHE_VERSION,
        "kind": "view",
        "artist": artist_norm,
        "song": song_norm,
        "timestamps": bool(timestamps),
        "mood": bool(mood),
        "metadata": bool(metadata),
        "translate": bool(translate),
        "romanize": bool(romanize),
        "language": (language or "en").strip().lower(),
        "word_level": bool(word_level),
        "syllabus": bool(syllabus),
    }
    if extra:
        payload.update(extra)
    return _hash_payload(payload)



def _get_cache_path(key: str) -> str:
    return os.path.join(CACHE_DIR, f"{key}.json")


_REFRESH_AGE = int(os.getenv("LYRICA_CACHE_REFRESH_AGE", "43200"))


_ASYNC_REDIS_CLIENTS: dict[int, Any] = {}


async def get_async_redis_client():
    """Return an async Redis client bound to the running loop (if REDIS_URL is set)."""
    import asyncio
    target_url = REDIS_URL or (RATE_LIMIT_STORAGE_URI if str(RATE_LIMIT_STORAGE_URI).startswith("redis") else "")
    if not target_url:
        return None
    loop = asyncio.get_running_loop()
    key = id(loop)
    cli = _ASYNC_REDIS_CLIENTS.get(key)
    if cli is not None:
        return cli
    try:
        import redis.asyncio as aioredis
        cli = aioredis.from_url(
            target_url,
            decode_responses=True,
            socket_timeout=2.0,
            socket_connect_timeout=2.0,
        )
        _ASYNC_REDIS_CLIENTS[key] = cli
        return cli
    except Exception as exc:
        logger.debug("Async Redis init failed: %s", exc)
        return None


def _normalize_record(data) -> dict:
    """Normalize old and v8 cache records into the canonical schema."""
    if isinstance(data, dict) and ("result" in data or "body" in data or "tier" in data):
        tier = data.get("tier")
        return {
            "v": data.get("v") or CACHE_VERSION,
            "result": data.get("result"),
            "tier": tier,
            "tier_rank": data.get("tier_rank") if data.get("tier_rank") is not None else _rank_of_tier(tier),
            "source": data.get("source"),
            "confidence": float(data.get("confidence") or 0.0),
            "duration_ms": data.get("duration_ms"),
            "fetched_at": float(data.get("fetched_at") or 0.0),
            "upgraded_from": data.get("upgraded_from"),
            "body": data.get("body"),
            "etag": data.get("etag"),
            "dur": data.get("dur"),
            "soft_expiry": float(data.get("soft_expiry") or data.get("expiry") or 0.0),
            "hard_expiry": float(data.get("hard_expiry") or ((data.get("expiry") or 0.0) + _GRACE_TTL)),
        }
    return {
        "v": CACHE_VERSION,
        "result": data,
        "tier": None,
        "tier_rank": 0,
        "source": None,
        "confidence": 0.0,
        "duration_ms": None,
        "fetched_at": 0.0,
        "upgraded_from": None,
        "body": None,
    }


def _rank_of_tier(tier: Optional[str]) -> int:
    try:
        from src.core.tiers import tier_rank
        return tier_rank(tier) if tier else 0
    except Exception:
        return 0


def _tier_of(record) -> int:
    if not record:
        return 0
    if record.get("tier_rank") is not None and record.get("tier"):
        return int(record["tier_rank"])
    return _rank_of_tier(record.get("tier"))


def _promote_l1(key: str, record: dict) -> None:
    """Populate L1 from a lower tier only if it is not a downgrade."""
    existing = _MEMORY_CACHE.get(key)
    if existing is not None and _tier_of(record) < _tier_of(existing):
        return
    _MEMORY_CACHE.set(key, record, ttl=_L1_TTL)


def _read_disk_record_status(key: str) -> Optional[tuple[dict, bool]]:
    path = _get_cache_path(key)
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = _json_loads(f.read())
    except FileNotFoundError:
        return None
    except Exception:
        try:
            os.remove(path)
        except OSError:
            pass
        return None

    try:
        now = time()
        soft_exp = float(data.get("soft_expiry") or data.get("expiry") or 0.0)
        hard_exp = float(data.get("hard_expiry") or (soft_exp + _GRACE_TTL if soft_exp else 0.0))
        if now > hard_exp:
            try:
                os.remove(path)
            except OSError:
                pass
            return None
        return _normalize_record(data), (now > soft_exp)
    except Exception:
        try:
            os.remove(path)
        except OSError:
            pass
        return None


def _read_disk_record(key: str) -> Optional[dict]:
    res = _read_disk_record_status(key)
    if res is None:
        return None
    rec, is_stale = res
    return None if is_stale else rec


def _load_record_status(key: str, min_tier: Optional[str] = None) -> Optional[tuple[dict, bool]]:
    """Multi-tier record loader returning ``(record, is_stale)``."""
    needed_rank = _rank_of_tier(min_tier) if min_tier else -1

    best_pair = _MEMORY_CACHE.get_with_stale(key)
    best: Optional[dict] = best_pair[0] if best_pair else None
    is_stale = best_pair[1] if best_pair else False
    if best is not None and not is_stale and (needed_rank < 0 or _tier_of(best) >= needed_rank):
        return best, False

    disk_pair = _read_disk_record_status(key)
    if disk_pair is not None:
        disk_rec, disk_stale = disk_pair
        if best is None or _tier_of(disk_rec) > _tier_of(best) or (is_stale and not disk_stale):
            best = disk_rec
            is_stale = disk_stale
            _promote_l1(key, best)
        if not is_stale and (needed_rank < 0 or _tier_of(best) >= needed_rank):
            return best, False

    redis_cli = get_redis_client()
    if redis_cli is not None:
        try:
            val = redis_cli.get(f"{_REDIS_KEY_PREFIX}{key}")
            if val:
                raw_data = _json_loads(val)
                now = time()
                soft_exp = float(raw_data.get("soft_expiry") or raw_data.get("expiry") or (now + CACHE_TTL))
                redis_rec = _normalize_record(raw_data)
                redis_stale = now > soft_exp
                if best is None or _tier_of(redis_rec) > _tier_of(best) or (is_stale and not redis_stale):
                    best = redis_rec
                    is_stale = redis_stale
                    _promote_l1(key, best)
                    try:
                        _atomic_write(_get_cache_path(key), _json_dumps({**best, "soft_expiry": soft_exp, "hard_expiry": soft_exp + _GRACE_TTL, "expiry": soft_exp + _GRACE_TTL}))
                    except Exception:
                        pass
        except Exception as e:
            logger.debug(f"Redis get failed for {key[:12]}: {e}")

    return (best, is_stale) if best is not None else None


def _load_record(key: str, min_tier: Optional[str] = None) -> Optional[dict]:
    res = _load_record_status(key, min_tier=min_tier)
    if res is None:
        return None
    rec, is_stale = res
    return None if is_stale else rec


async def _load_record_async(key: str, min_tier: Optional[str] = None) -> Optional[tuple[dict, bool]]:
    """Async multi-tier loader: L1 -> asyncio.to_thread(L3 disk) -> L2 async Redis."""
    import asyncio

    needed_rank = _rank_of_tier(min_tier) if min_tier else -1

    best_pair = _MEMORY_CACHE.get_with_stale(key)
    best: Optional[dict] = best_pair[0] if best_pair else None
    is_stale = best_pair[1] if best_pair else False
    if best is not None and not is_stale and (needed_rank < 0 or _tier_of(best) >= needed_rank):
        return best, False

    disk_pair = await asyncio.to_thread(_read_disk_record_status, key)
    if disk_pair is not None:
        disk_rec, disk_stale = disk_pair
        if best is None or _tier_of(disk_rec) > _tier_of(best) or (is_stale and not disk_stale):
            best = disk_rec
            is_stale = disk_stale
            _promote_l1(key, best)
        if not is_stale and (needed_rank < 0 or _tier_of(best) >= needed_rank):
            return best, False

    aredis = await get_async_redis_client()
    if aredis is not None:
        try:
            val = await aredis.get(f"{_REDIS_KEY_PREFIX}{key}")
            if val:
                raw_data = _json_loads(val)
                now = time()
                soft_exp = float(raw_data.get("soft_expiry") or raw_data.get("expiry") or (now + CACHE_TTL))
                redis_rec = _normalize_record(raw_data)
                redis_stale = now > soft_exp
                if best is None or _tier_of(redis_rec) > _tier_of(best) or (is_stale and not redis_stale):
                    best = redis_rec
                    is_stale = redis_stale
                    _promote_l1(key, best)
        except Exception as exc:
            logger.debug("Async Redis get failed for %s: %s", key[:12], exc)

    return (best, is_stale) if best is not None else None


def _should_replace(existing: Optional[dict], new_rec: dict, now: float) -> tuple[bool, bool, bool]:
    """Return ``(should_write, is_promote, is_downgrade)``."""
    if not existing:
        return True, False, False
    new_tier = new_rec.get("tier")
    if not new_tier:
        return True, False, False
    old_rank = _tier_of(existing) if existing.get("tier") else -1
    new_rank = _rank_of_tier(new_tier)
    if old_rank < 0:
        return True, False, False
    if new_rank > old_rank:
        return True, True, False
    if new_rank < old_rank:
        return False, False, True
    # Equal rank: replace if higher confidence or stale refresh age
    old_conf = float(existing.get("confidence") or 0.0)
    new_conf = float(new_rec.get("confidence") or 0.0)
    old_fetched = float(existing.get("fetched_at") or 0.0)
    if new_conf > old_conf or (old_fetched and (now - old_fetched) > _REFRESH_AGE):
        return True, False, False
    return False, False, False


def _redis_cas_write(redis_cli, redis_key: str, record: dict, ttl: int, now: float) -> Optional[dict]:
    """Compare-and-set write to Redis using WATCH/MULTI (with fallback for mock clients)."""
    pipe_fn = getattr(redis_cli, "pipeline", None)
    if pipe_fn is not None:
        for _ in range(3):
            try:
                with redis_cli.pipeline() as pipe:
                    pipe.watch(redis_key)
                    raw = pipe.get(redis_key)
                    existing = _normalize_record(_json_loads(raw)) if raw else None
                    should_write, is_promote, _ = _should_replace(existing, record, now)
                    if not should_write:
                        pipe.unwatch()
                        return existing
                    rec_to_write = dict(record)
                    if is_promote and existing and existing.get("tier"):
                        rec_to_write["upgraded_from"] = existing.get("tier")
                    existing_ttl = 0
                    try:
                        existing_ttl = int(pipe.ttl(redis_key) or 0)
                    except Exception:
                        existing_ttl = 0
                    effective_ttl = max(ttl, existing_ttl)
                    payload = _json_dumps({**rec_to_write, "expiry": now + effective_ttl})
                    pipe.multi()
                    pipe.setex(redis_key, effective_ttl, payload)
                    pipe.execute()
                    return rec_to_write
            except Exception as exc:
                if "WatchError" in type(exc).__name__:
                    continue
                logger.debug(f"Redis CAS failed for {redis_key[:24]}: {exc}")
                return None
    try:
        raw = redis_cli.get(redis_key)
        existing = _normalize_record(_json_loads(raw)) if raw else None
        should_write, is_promote, _ = _should_replace(existing, record, now)
        if not should_write:
            return existing
        rec_to_write = dict(record)
        if is_promote and existing and existing.get("tier"):
            rec_to_write["upgraded_from"] = existing.get("tier")
        payload = _json_dumps({**rec_to_write, "expiry": now + ttl})
        redis_cli.setex(redis_key, ttl, payload)
        return rec_to_write
    except Exception as exc:
        logger.debug(f"Redis setex failed for {redis_key[:24]}: {exc}")
        return None


def _cleanup_legacy_tier_files(key: str) -> None:
    for suffix in (".plain.json", ".line.json", ".word.json", ".syllable.json"):
        legacy = os.path.join(CACHE_DIR, f"{key}{suffix}")
        if os.path.exists(legacy):
            try:
                os.remove(legacy)
            except OSError:
                pass


_SAVE_LOCK = threading.Lock()


def _save_record(key: str, record: dict, ttl: int) -> None:
    """Write one record across L1, L2, and L3 with atomic tier-aware promotion."""
    with _SAVE_LOCK:
        _save_record_locked(key, record, ttl)


def _save_record_locked(key: str, record: dict, ttl: int) -> None:
    now = time()
    l1_existing = _MEMORY_CACHE.get(key)
    disk_existing = _read_disk_record(key)
    local_best = l1_existing
    if disk_existing and (local_best is None or _tier_of(disk_existing) > _tier_of(local_best)):
        local_best = disk_existing

    should_write, is_promote, is_downgrade = _should_replace(local_best, record, now)
    if is_downgrade:
        return

    rec_to_write = dict(record)
    if is_promote and local_best and local_best.get("tier"):
        rec_to_write["upgraded_from"] = local_best.get("tier")

    redis_cli = get_redis_client()
    if redis_cli is not None:
        cas_res = _redis_cas_write(redis_cli, f"{_REDIS_KEY_PREFIX}{key}", rec_to_write, ttl, now)
        if cas_res is not None:
            if _tier_of(cas_res) > _tier_of(rec_to_write):
                # Redis held a richer entry from another worker; sync locally and abort downgrade.
                _MEMORY_CACHE.set(key, cas_res, ttl=min(ttl, _L1_TTL))
                try:
                    _atomic_write(_get_cache_path(key), _json_dumps({**cas_res, "expiry": now + ttl}))
                except Exception:
                    pass
                return
            rec_to_write = cas_res

    if not should_write and local_best is not None:
        return

    _MEMORY_CACHE.set(key, rec_to_write, ttl=min(ttl, _L1_TTL))

    soft_exp = now + ttl
    hard_exp = soft_exp + _GRACE_TTL
    path = _get_cache_path(key)
    try:
        _atomic_write(path, _json_dumps({**rec_to_write, "soft_expiry": soft_exp, "hard_expiry": hard_exp, "expiry": hard_exp}))
        _cleanup_legacy_tier_files(key)
        maybe_sweep_disk_dir(CACHE_DIR, max_files=_DISK_MAX_FILES, max_bytes=_DISK_MAX_BYTES)
    except Exception as exc:
        logger.debug(f"Disk cache write failed for {key[:12]}: {exc}")


def load_from_cache(key: str):
    record = _load_record(key)
    return record.get("result") if record else None


def save_to_cache(key: str, result):
    _save_record(key, {"result": result}, CACHE_TTL)


def load_raw_record(key: str, min_tier: Optional[str] = None) -> Optional[dict]:
    """Return the full normalized raw record dict or ``None``."""
    record = _load_record(key, min_tier=min_tier)
    if not record or record.get("result") is None:
        return None
    return record


def load_raw(key: str, min_tier: Optional[str] = None):
    """Return ``(raw_result, tier)`` or ``None``."""
    record = load_raw_record(key, min_tier=min_tier)
    if not record:
        return None
    return record["result"], (record.get("tier") or "plain")


def save_raw(
    key: str,
    result,
    tier: Optional[str] = None,
    *,
    source: Optional[str] = None,
    confidence: Optional[float] = None,
    duration_ms: Optional[int] = None,
):
    from src.core.tiers import detect_tier

    computed_tier = detect_tier(result) if isinstance(result, dict) else (tier or "plain")
    data_block = result.get("data", result) if isinstance(result, dict) else {}
    resolved_source = source or (data_block.get("source") if isinstance(data_block, dict) else None)
    resolved_dur = duration_ms
    if resolved_dur is None and isinstance(data_block, dict):
        d = data_block.get("duration_ms") or data_block.get("duration")
        if isinstance(d, (int, float)) and d > 0:
            resolved_dur = int(d) if d > 10000 else int(d * 1000)

    record = {
        "v": CACHE_VERSION,
        "tier": computed_tier,
        "tier_rank": _rank_of_tier(computed_tier),
        "source": resolved_source,
        "confidence": float(confidence if confidence is not None else 0.0),
        "duration_ms": resolved_dur,
        "fetched_at": time(),
        "upgraded_from": None,
        "result": result,
    }
    _save_record(key, record, CACHE_TTL)


async def load_raw_record_async(key: str, min_tier: Optional[str] = None) -> Optional[tuple[dict, bool]]:
    res = await _load_record_async(key, min_tier=min_tier)
    if not res:
        return None
    rec, is_stale = res
    if rec.get("result") is None:
        return None
    return rec, is_stale


async def save_raw_async(
    key: str,
    result,
    tier: Optional[str] = None,
    *,
    source: Optional[str] = None,
    confidence: Optional[float] = None,
    duration_ms: Optional[int] = None,
) -> None:
    import asyncio
    await asyncio.to_thread(save_raw, key, result, tier, source=source, confidence=confidence, duration_ms=duration_ms)


def _compute_etag(body_bytes: bytes) -> str:
    return '"' + hashlib.sha256(body_bytes).hexdigest()[:32] + '"'


def load_view_fast(key: str) -> Optional[tuple[bytes, str, Optional[str], Optional[int], bool]]:
    """Fast-path L1 view hit: returns ``(body_bytes, etag, tier, dur_ms, is_stale)`` with zero JSON/hash work."""
    entry = _MEMORY_CACHE.get_entry(key)
    if entry is None:
        return None
    payload, is_raw, is_stale = entry
    if not is_raw:
        body_bytes, etag, tier, dur_ms = payload
        return body_bytes, etag, tier, dur_ms, is_stale
    return None


async def load_view_async(key: str) -> Optional[tuple[bytes, str, Optional[str], Optional[int], bool]]:
    """Async view loader: zero-copy/zero-hash on L1 hit; offloads L3/L2 on miss."""
    fast = load_view_fast(key)
    if fast is not None:
        return fast
    res = await _load_record_async(key)
    if not res:
        return None
    rec, is_stale = res
    if not isinstance(rec, dict):
        return None
    body = rec.get("body")
    if body is None:
        if rec.get("result") is None:
            return None
        body_bytes = _json_dumps_bytes(rec["result"])
    elif isinstance(body, str):
        body_bytes = body.encode("utf-8")
    else:
        body_bytes = bytes(body)
    etag = rec.get("etag") or _compute_etag(body_bytes)
    raw_res = rec.get("result")
    res_obj: dict[str, Any] = raw_res if isinstance(raw_res, dict) else {}
    tier = rec.get("tier") or res_obj.get("tier")
    dur = rec.get("dur") if rec.get("dur") is not None else res_obj.get("dur")
    _MEMORY_CACHE.set_view(key, body_bytes, etag, tier, dur, ttl=_L1_TTL)
    return body_bytes, etag, tier, dur, is_stale


def load_view(key: str):
    """Return ``(result, serialized_body)`` or ``None``."""
    record = _load_record(key)
    if not record or record.get("result") is None:
        return None
    body = record.get("body")
    if not body:
        body = _json_dumps(record["result"])
        record["body"] = body
    return record["result"], body


def save_view(key: str, result, body: Optional[str | bytes] = None):
    if body is None:
        body_bytes = _json_dumps_bytes(result)
        body_str = body_bytes.decode("utf-8")
    elif isinstance(body, bytes):
        body_bytes = body
        body_str = body.decode("utf-8")
    else:
        body_str = body
        body_bytes = body.encode("utf-8")

    etag = _compute_etag(body_bytes)
    tier = result.get("tier") if isinstance(result, dict) else None
    dur = result.get("dur") if isinstance(result, dict) else None
    _save_record(key, {"result": result, "body": body_str, "etag": etag, "tier": tier, "dur": dur}, CACHE_TTL)
    _MEMORY_CACHE.set_view(key, body_bytes, etag, tier, dur, ttl=_L1_TTL)


async def save_view_async(key: str, result, body: Optional[str | bytes] = None) -> None:
    import asyncio
    await asyncio.to_thread(save_view, key, result, body)



def clear_cache():
    """Clear L1 memory, L2 Redis, L3 disk caches, and routing index."""
    _MEMORY_CACHE.clear()
    try:
        from src.core.provider_index import get_provider_index
        get_provider_index().clear()
    except Exception:
        pass
    redis_cleared = 0

    redis_cli = get_redis_client()
    if redis_cli is not None:
        try:
            # SCAN in small batches instead of KEYS: KEYS blocks Redis for the
            # whole keyspace and is unsafe on a shared production instance.
            batch = []
            for prefix in ("lyrica:lyrics:*", "lyrica:trans:*", "lyrica:neg:*"):
                for redis_key in _scan_redis_keys(redis_cli, prefix):
                    batch.append(redis_key)
                    if len(batch) >= _REDIS_SCAN_BATCH:
                        redis_cleared += redis_cli.delete(*batch)
                        batch.clear()
            if batch:
                redis_cleared += redis_cli.delete(*batch)
        except Exception as e:
            logger.warning(f"Redis cache clear failed: {e}")

    removed, failed = [], []
    try:
        cache_entries = os.listdir(CACHE_DIR)
    except OSError as e:
        logger.warning(f"Cache directory listing failed: {e}")
        cache_entries = []
    for fname in cache_entries:
        path = os.path.join(CACHE_DIR, fname)
        if os.path.isfile(path):
            try:
                os.remove(path)
                removed.append(fname)
            except OSError as e:
                failed.append({"file": fname, "error": str(e)})

    # Process-local auxiliary caches share the same lifecycle as the lyrics
    # cache. Imported lazily to avoid a circular import at module load time.
    translation_result = {}
    metadata_cleared = 0
    negative_cleared = 0
    try:
        from src.core.negative_cache import negative_cache
        negative_cleared = negative_cache.clear()
    except Exception as e:
        logger.warning(f"Negative cache clear failed: {e}")
    try:
        from src.translation_cache import clear_translation_cache
        translation_result = clear_translation_cache()
    except Exception as e:
        logger.warning(f"Translation cache clear failed: {e}")
    try:
        from src.metadata_extractor import clear_metadata_cache
        metadata_cleared = clear_metadata_cache()
    except Exception as e:
        logger.warning(f"Metadata cache clear failed: {e}")

    return {
        "removed": removed,
        "failed": failed,
        "redis_keys_cleared": redis_cleared,
        "memory_cleared": True,
        "translation_cache": translation_result,
        "metadata_items_cleared": metadata_cleared,
        "negative_items_cleared": negative_cleared,
    }


_REDIS_LYRICS_COUNT_CACHE: tuple[float, int] = (0.0, 0)
_REDIS_LYRICS_COUNT_TTL = 10.0


def _count_redis_lyrics_keys(redis_cli) -> int:
    """Count only cached lyrics keys in Redis (excluding prov/lb/neg metadata), cached briefly."""
    global _REDIS_LYRICS_COUNT_CACHE
    now = time()
    ts, cached = _REDIS_LYRICS_COUNT_CACHE
    if now - ts < _REDIS_LYRICS_COUNT_TTL:
        return cached
    count = sum(1 for _ in _scan_redis_keys(redis_cli, f"{_REDIS_KEY_PREFIX}*"))
    _REDIS_LYRICS_COUNT_CACHE = (now, count)
    return count


def cache_stats() -> Dict[str, Any]:
    """Return comprehensive multi-tier cache statistics."""
    try:
        disk_files = [f for f in os.listdir(CACHE_DIR) if os.path.isfile(os.path.join(CACHE_DIR, f))]
    except OSError:
        disk_files = []

    redis_info: dict[str, Any] = {"connected": False, "keys": 0, "lyrics_keys": 0}
    redis_cli = get_redis_client()
    if redis_cli is not None:
        try:
            # DBSIZE is O(1) for total Redis keys (admin diagnostics).
            dbsize = getattr(redis_cli, "dbsize", None)
            if dbsize is not None:
                keys_count = int(dbsize())
            else:  # very old / fake clients
                keys_count = sum(1 for _ in _scan_redis_keys(redis_cli, f"{_REDIS_KEY_PREFIX}*"))
            # Count only cached lyrics keys for public /cache (excludes lyrica:prov/lb/neg).
            lyrics_keys = _count_redis_lyrics_keys(redis_cli)
            redis_info = {"connected": True, "keys": keys_count, "lyrics_keys": lyrics_keys}
        except Exception as e:
            logger.debug("Redis cache_stats failed: %s", e)
            redis_info = {"connected": False, "error": "unavailable"}

    try:
        from src.core.negative_cache import negative_cache
        negative = negative_cache.stats()
    except Exception:
        negative = {}

    return {
        "backend": "redis+memory+disk" if redis_info["connected"] else "memory+disk",
        "memory_l1_items": _MEMORY_CACHE.size(),
        "l1_entries": _MEMORY_CACHE.size(),
        "l1_bytes": _MEMORY_CACHE.bytes_used(),
        "l1_max_bytes": _L1_MAX_BYTES,
        "l1_evictions": _MEMORY_CACHE.evictions(),
        "redis_l2": redis_info,
        "disk_l3_files": len(disk_files),
        "cache_files": len(disk_files),
        "cache_dir": CACHE_DIR,
        "ttl_seconds": CACHE_TTL,
        "version": CACHE_VERSION,
        "negative": negative,
    }
