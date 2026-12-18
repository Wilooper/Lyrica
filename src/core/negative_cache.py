"""Short-TTL negative cache for confirmed "not found" songs.

Only write an entry when at least one provider definitively answered "no such
song" and no provider errored. Provider errors are never cached as absence: a
timeout must not hide a song for an hour.

Storage is layered (L1 -> L2):
  * L1: in-process dict (fast path).
  * L2: local disk JSON files, and Redis when it is configured. This lets a
    repeated miss be answered directly across requests, workers and restarts
    without hitting the providers again.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time

from src.config import CACHE_DIR
from src.logger import get_logger

logger = get_logger("negative_cache")

_TTL = max(60, int(os.getenv("LYRICA_NEGATIVE_TTL", "3600")))
_MAX_ENTRIES = max(100, int(os.getenv("LYRICA_NEGATIVE_MAX", "5000")))
_DISK_MAX_FILES = max(100, int(os.getenv("LYRICA_NEGATIVE_DISK_MAX_FILES", "2000")))
_DISK_MAX_BYTES = max(1024 * 1024, int(os.getenv("LYRICA_NEGATIVE_DISK_MAX_BYTES", str(16 * 1024 * 1024))))
_PREFIX = "lyrica:neg:"
_DISK_DIR = os.path.join(CACHE_DIR, "negative_cache")


def _disk_path(key: str) -> str:
    digest = hashlib.sha256(key.encode("utf-8")).hexdigest()
    return os.path.join(_DISK_DIR, f"{digest}.json")


class _NegativeCache:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: dict[str, tuple[float, str]] = {}
        self._hits = 0
        self._writes = 0

    def _evict_locked(self, now: float) -> None:
        if len(self._entries) <= _MAX_ENTRIES:
            return
        expired = [key for key, (expiry, _) in self._entries.items() if expiry <= now]
        for key in expired:
            self._entries.pop(key, None)
        while len(self._entries) > _MAX_ENTRIES:
            self._entries.pop(next(iter(self._entries)))

    # ── L2: disk ────────────────────────────────────────────────────────
    def _disk_get(self, key: str) -> str | None:
        path = _disk_path(key)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                record = json.load(fh)
        except (OSError, ValueError):
            return None
        if record.get("expiry", 0) <= time.time():
            try:
                os.remove(path)
            except OSError:
                pass
            return None
        return record.get("reason") or "not_found"

    def _disk_set(self, key: str, reason: str, expiry: float) -> None:
        path = _disk_path(key)
        try:
            os.makedirs(_DISK_DIR, exist_ok=True)
            tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump({"expiry": expiry, "reason": reason}, fh)
            os.replace(tmp, path)
            from src.cache import maybe_sweep_disk_dir
            maybe_sweep_disk_dir(_DISK_DIR, max_files=_DISK_MAX_FILES, max_bytes=_DISK_MAX_BYTES)
        except OSError as exc:
            logger.debug("Negative cache disk write failed: %s", exc)

    # ── public API ─────────────────────────────────────────────────────
    def get(self, key: str) -> str | None:
        now = time.time()
        with self._lock:
            entry = self._entries.get(key)
            if entry and entry[0] > now:
                self._hits += 1
                return entry[1] or "not_found"
            if entry:
                self._entries.pop(key, None)

        # L2 disk
        reason = self._disk_get(key)
        if reason is not None:
            self._hits += 1
            return reason

        # L2 Redis (shared across workers)
        try:
            from src.cache import get_redis_client

            client = get_redis_client()
            if client is not None:
                value = client.get(f"{_PREFIX}{key}")
                if value:
                    self._hits += 1
                    return value if isinstance(value, str) else value.decode("utf-8", "ignore")
        except Exception as exc:  # pragma: no cover - Redis is optional
            logger.debug("Negative cache Redis read failed: %s", exc)
        return None

    def set(self, key: str, reason: str = "not_found", ttl: int | None = None) -> None:
        expires = time.time() + (ttl or _TTL)
        with self._lock:
            self._entries[key] = (expires, reason)
            self._writes += 1
            self._evict_locked(time.time())

        self._disk_set(key, reason, expires)
        try:
            from src.cache import get_redis_client

            client = get_redis_client()
            if client is not None:
                client.setex(f"{_PREFIX}{key}", ttl or _TTL, reason)
        except Exception as exc:  # pragma: no cover - Redis is optional
            logger.debug("Negative cache Redis write failed: %s", exc)

    def clear(self) -> int:
        with self._lock:
            count = len(self._entries)
            self._entries.clear()

        # disk
        try:
            if os.path.isdir(_DISK_DIR):
                for fname in os.listdir(_DISK_DIR):
                    try:
                        os.remove(os.path.join(_DISK_DIR, fname))
                    except OSError:
                        pass
        except OSError:
            pass

        # Redis
        try:
            from src.cache import get_redis_client, _scan_redis_keys

            client = get_redis_client()
            if client is not None:
                batch = []
                for redis_key in _scan_redis_keys(client, f"{_PREFIX}*"):
                    batch.append(redis_key)
                    if len(batch) >= 500:
                        client.delete(*batch)
                        batch.clear()
                if batch:
                    client.delete(*batch)
        except Exception as exc:  # pragma: no cover - Redis is optional
            logger.debug("Negative cache Redis clear failed: %s", exc)
        return count

    def stats(self) -> dict:
        now = time.time()
        with self._lock:
            live = sum(1 for expiry, _ in self._entries.values() if expiry > now)
            return {
                "entries": live,
                "hits": self._hits,
                "writes": self._writes,
                "ttl_seconds": _TTL,
            }


negative_cache = _NegativeCache()
