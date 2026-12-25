"""SQLite (WAL) provider routing index with dedicated batched writer and Redis fallback.

Stores only routing pointers and per-provider statistics (never lyrics):
which providers have or do not have a given song identity, their best
observed tier, track ID for direct-by-id lookup, confidence, and latency.
"""

from __future__ import annotations

import asyncio
import atexit
import calendar
import os
import queue
import sqlite3
import threading
import time
from typing import Any, Optional

from src.core import jsonx
from src.logger import get_logger

logger = get_logger("provider_index")

_ENABLED = os.getenv("LYRICA_PROVIDER_INDEX", "true").strip().lower() in ("1", "true", "yes", "on")
_TTL_DAYS = int(os.getenv("LYRICA_INDEX_TTL_DAYS", "30"))
_NEG_TTL_DAYS = max(1, int(os.getenv("LYRICA_INDEX_NEGATIVE_TTL_DAYS", "5")))
_MAX_ROWS = max(100, int(os.getenv("LYRICA_INDEX_MAX_ROWS", "500000")))
_FLUSH_INTERVAL = 2.0
_SWEEP_INTERVAL = 3600.0
_REDIS_IDX_PREFIX = "lyrica:idx:"


def _default_db_path() -> str:
    override = os.getenv("LYRICA_INDEX_PATH", "").strip()
    if override:
        return override
    data_dir = os.getenv("LYRICA_DATA_DIR", "").strip() or os.path.join(os.getcwd(), "data")
    return os.path.join(data_dir, "provider_index.sqlite")


def _positive_expires_at(now: float) -> int:
    if _TTL_DAYS <= 0:
        # Expire at the next calendar-month boundary (UTC).
        gm = time.gmtime(now)
        year, month = gm.tm_year + (1 if gm.tm_mon == 12 else 0), (1 if gm.tm_mon == 12 else gm.tm_mon + 1)
        return int(calendar.timegm((year, month, 1, 0, 0, 0, 0, 0, 0)))
    return int(now + _TTL_DAYS * 86400)


def _negative_expires_at(now: float) -> int:
    return int(now + _NEG_TTL_DAYS * 86400)


class ProviderRoutingIndex:
    """Routing index backed by SQLite WAL with a single batched writer thread."""

    def __init__(self, db_path: Optional[str] = None) -> None:
        self._enabled = _ENABLED
        self._db_path = db_path or _default_db_path()
        self._mode = "disabled" if not self._enabled else "uninitialized"
        self._init_lock = threading.Lock()
        self._queue: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=10_000)
        self._writer_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._last_sweep = 0.0
        self._priors_cache: tuple[float, dict[str, float]] = (0.0, {})
        self._sqlite_failed = False

    def _ensure_started(self) -> None:
        if not self._enabled or self._mode in ("sqlite", "redis", "disabled"):
            return
        with self._init_lock:
            if self._mode in ("sqlite", "redis", "disabled"):
                return
            if not self._sqlite_failed:
                try:
                    parent = os.path.dirname(self._db_path)
                    if parent:
                        os.makedirs(parent, exist_ok=True)
                    conn = sqlite3.connect(self._db_path, timeout=3.0)
                    conn.execute("PRAGMA journal_mode=WAL;")
                    conn.execute("PRAGMA synchronous=NORMAL;")
                    conn.execute("PRAGMA busy_timeout=3000;")
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS song_provider (
                            identity_hash TEXT NOT NULL,
                            provider TEXT NOT NULL,
                            has_song INTEGER NOT NULL,
                            best_tier TEXT,
                            confidence REAL,
                            duration_ms INTEGER,
                            provider_track_id TEXT,
                            avg_latency_ms REAL,
                            hits INTEGER NOT NULL DEFAULT 0,
                            last_checked INTEGER NOT NULL,
                            expires_at INTEGER NOT NULL,
                            PRIMARY KEY (identity_hash, provider)
                        );
                        """
                    )
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_song_provider_id ON song_provider(identity_hash);")
                    conn.execute("CREATE INDEX IF NOT EXISTS idx_song_provider_exp ON song_provider(expires_at);")
                    conn.commit()
                    conn.close()
                    self._mode = "sqlite"
                    self._start_writer()
                    return
                except Exception as exc:
                    self._sqlite_failed = True
                    logger.warning("Provider index SQLite unavailable (%s); falling back to Redis", exc)

            # Fallback to Redis if available
            try:
                from src.cache import get_redis_client
                if get_redis_client() is not None:
                    self._mode = "redis"
                    return
            except Exception:
                pass
            self._mode = "disabled"

    def _start_writer(self) -> None:
        if self._writer_thread is not None and self._writer_thread.is_alive():
            return
        self._stop_event.clear()
        self._writer_thread = threading.Thread(target=self._writer_loop, name="lyrica-idx-writer", daemon=True)
        self._writer_thread.start()

    def _writer_loop(self) -> None:
        conn: Optional[sqlite3.Connection] = None
        while not self._stop_event.is_set():
            batch: list[tuple[str, Any]] = []
            try:
                item = self._queue.get(timeout=_FLUSH_INTERVAL)
                batch.append(item)
                while len(batch) < 256:
                    try:
                        batch.append(self._queue.get_nowait())
                    except queue.Empty:
                        break
            except queue.Empty:
                pass

            if not batch and (time.time() - self._last_sweep) < _SWEEP_INTERVAL:
                continue

            try:
                if conn is None:
                    conn = sqlite3.connect(self._db_path, timeout=3.0)
                    conn.execute("PRAGMA journal_mode=WAL;")
                    conn.execute("PRAGMA synchronous=NORMAL;")
                    conn.execute("PRAGMA busy_timeout=3000;")

                if batch:
                    self._apply_batch(conn, batch)

                now = time.time()
                if now - self._last_sweep >= _SWEEP_INTERVAL:
                    self._sweep_locked(conn, int(now))
                    self._last_sweep = now
            except Exception as exc:
                logger.debug("Provider index writer error: %s", exc)
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
                    conn = None
            finally:
                for kind, payload in batch:
                    if kind == "flush" and isinstance(payload, threading.Event):
                        payload.set()

        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    def _apply_batch(self, conn: sqlite3.Connection, batch: list[tuple[str, Any]]) -> None:
        upserts = []
        deletes = []
        for kind, payload in batch:
            if kind == "upsert":
                upserts.append(payload)
            elif kind == "delete":
                deletes.append(payload)

        with conn:
            if upserts:
                conn.executemany(
                    """
                    INSERT INTO song_provider (
                        identity_hash, provider, has_song, best_tier, confidence,
                        duration_ms, provider_track_id, avg_latency_ms, hits,
                        last_checked, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(identity_hash, provider) DO UPDATE SET
                        has_song = excluded.has_song,
                        best_tier = COALESCE(excluded.best_tier, song_provider.best_tier),
                        confidence = COALESCE(excluded.confidence, song_provider.confidence),
                        duration_ms = COALESCE(excluded.duration_ms, song_provider.duration_ms),
                        provider_track_id = COALESCE(excluded.provider_track_id, song_provider.provider_track_id),
                        avg_latency_ms = CASE
                            WHEN excluded.avg_latency_ms IS NULL THEN song_provider.avg_latency_ms
                            WHEN song_provider.avg_latency_ms IS NULL THEN excluded.avg_latency_ms
                            ELSE (song_provider.avg_latency_ms * 0.7 + excluded.avg_latency_ms * 0.3)
                        END,
                        hits = song_provider.hits + excluded.hits,
                        last_checked = excluded.last_checked,
                        expires_at = excluded.expires_at
                    """,
                    upserts,
                )
            if deletes:
                conn.executemany(
                    "DELETE FROM song_provider WHERE identity_hash = ? AND provider = ?",
                    deletes,
                )

    def _sweep_locked(self, conn: sqlite3.Connection, now_int: int) -> None:
        with conn:
            conn.execute("DELETE FROM song_provider WHERE expires_at < ?", (now_int,))
            row = conn.execute("SELECT COUNT(*) FROM song_provider").fetchone()
            total = int(row[0]) if row else 0
            if total > _MAX_ROWS:
                excess = total - _MAX_ROWS
                conn.execute(
                    """
                    DELETE FROM song_provider
                    WHERE rowid IN (
                        SELECT rowid FROM song_provider
                        ORDER BY last_checked ASC
                        LIMIT ?
                    )
                    """,
                    (excess,),
                )

    def flush(self, timeout: float = 3.0) -> None:
        """Flush queued writes (used in tests and graceful shutdown)."""
        self._ensure_started()
        if self._mode != "sqlite":
            return
        ev = threading.Event()
        try:
            self._queue.put(("flush", ev), timeout=1.0)
            ev.wait(timeout=timeout)
        except Exception:
            pass

    def clear(self) -> None:
        """Clear all routing index entries (called by clear_cache / tests)."""
        self._priors_cache = (0.0, {})
        if not self._enabled or self._mode == "disabled":
            return
        self.flush()
        if self._mode == "sqlite":
            conn = None
            try:
                conn = sqlite3.connect(self._db_path, timeout=3.0)
                with conn:
                    conn.execute("DELETE FROM song_provider")
            except Exception:
                pass
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass
            return

        if self._mode == "redis":
            try:
                from src.cache import _scan_redis_keys, get_redis_client
                rcli = get_redis_client()
                if rcli is not None:
                    batch = []
                    for redis_key in _scan_redis_keys(rcli, f"{_REDIS_IDX_PREFIX}*"):
                        batch.append(redis_key)
                        if len(batch) >= 500:
                            rcli.delete(*batch)
                            batch.clear()
                    if batch:
                        rcli.delete(*batch)
            except Exception:
                pass

    def close(self) -> None:
        self._stop_event.set()
        if self._writer_thread is not None and self._writer_thread.is_alive():
            self._writer_thread.join(timeout=2.0)

    def lookup_sync(self, identity_hash: str) -> dict[str, dict[str, Any]]:
        self._ensure_started()
        if not self._enabled or self._mode == "disabled":
            return {}
        now_int = int(time.time())
        if self._mode == "sqlite":
            conn = None
            try:
                conn = sqlite3.connect(self._db_path, timeout=2.0)
                conn.execute("PRAGMA busy_timeout=2000;")
                rows = conn.execute(
                    """
                    SELECT provider, has_song, best_tier, confidence, duration_ms,
                           provider_track_id, avg_latency_ms, hits, last_checked, expires_at
                    FROM song_provider
                    WHERE identity_hash = ? AND expires_at >= ?
                    """,
                    (identity_hash, now_int),
                ).fetchall()
                out: dict[str, dict[str, Any]] = {}
                for r in rows:
                    out[r[0]] = {
                        "provider": r[0],
                        "has_song": bool(r[1]),
                        "best_tier": r[2],
                        "confidence": r[3],
                        "duration_ms": r[4],
                        "provider_track_id": r[5],
                        "avg_latency_ms": r[6],
                        "hits": r[7],
                        "last_checked": r[8],
                        "expires_at": r[9],
                    }
                return out
            except Exception as exc:
                logger.debug("Provider index SQLite lookup failed: %s", exc)
                return {}
            finally:
                if conn is not None:
                    try:
                        conn.close()
                    except Exception:
                        pass

        # Redis fallback
        try:
            from src.cache import get_redis_client
            rcli = get_redis_client()
            if rcli is None:
                return {}
            raw_map = rcli.hgetall(f"{_REDIS_IDX_PREFIX}{identity_hash}")
            out = {}
            for prov, val in (raw_map or {}).items():
                p_name = prov.decode("utf-8") if isinstance(prov, bytes) else str(prov)
                data = jsonx.loads(val)
                if isinstance(data, dict) and int(data.get("expires_at", 0)) >= now_int:
                    out[p_name] = data
            return out
        except Exception as exc:
            logger.debug("Provider index Redis lookup failed: %s", exc)
            return {}

    async def lookup_async(self, identity_hash: str) -> dict[str, dict[str, Any]]:
        if not self._enabled:
            return {}
        return await asyncio.to_thread(self.lookup_sync, identity_hash)

    def record(
        self,
        identity_hash: str,
        provider: str,
        has_song: bool,
        *,
        best_tier: Optional[str] = None,
        confidence: Optional[float] = None,
        duration_ms: Optional[int] = None,
        provider_track_id: Optional[str] = None,
        latency_ms: Optional[float] = None,
    ) -> None:
        self._ensure_started()
        if not self._enabled or self._mode == "disabled":
            return
        now = time.time()
        now_int = int(now)
        exp = _positive_expires_at(now) if has_song else _negative_expires_at(now)
        hits_inc = 1 if has_song else 0

        if self._mode == "sqlite":
            row = (
                identity_hash,
                provider,
                1 if has_song else 0,
                best_tier,
                confidence,
                duration_ms,
                provider_track_id,
                latency_ms,
                hits_inc,
                now_int,
                exp,
            )
            try:
                self._queue.put_nowait(("upsert", row))
            except queue.Full:
                pass
            return

        # Redis fallback
        try:
            from src.cache import get_redis_client
            rcli = get_redis_client()
            if rcli is None:
                return
            rkey = f"{_REDIS_IDX_PREFIX}{identity_hash}"
            payload = {
                "provider": provider,
                "has_song": bool(has_song),
                "best_tier": best_tier,
                "confidence": confidence,
                "duration_ms": duration_ms,
                "provider_track_id": provider_track_id,
                "avg_latency_ms": latency_ms,
                "hits": hits_inc,
                "last_checked": now_int,
                "expires_at": exp,
            }
            rcli.hset(rkey, provider, jsonx.dumps_str(payload))
            rcli.expire(rkey, max(60, exp - now_int))
        except Exception as exc:
            logger.debug("Provider index Redis write failed: %s", exc)

    def mark_stale(self, identity_hash: str, provider: str) -> None:
        self._ensure_started()
        if not self._enabled or self._mode == "disabled":
            return
        if self._mode == "sqlite":
            try:
                self._queue.put_nowait(("delete", (identity_hash, provider)))
            except queue.Full:
                pass
            return
        try:
            from src.cache import get_redis_client
            rcli = get_redis_client()
            if rcli is not None:
                rcli.hdel(f"{_REDIS_IDX_PREFIX}{identity_hash}", provider)
        except Exception:
            pass

    def sweep_now(self) -> None:
        """Run an immediate expiry & row-cap sweep (useful in tests)."""
        self._ensure_started()
        if self._mode != "sqlite":
            return
        self.flush()
        conn = None
        try:
            conn = sqlite3.connect(self._db_path, timeout=3.0)
            self._sweep_locked(conn, int(time.time()))
        except Exception as exc:
            logger.debug("Provider index manual sweep failed: %s", exc)
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def get_stats(self) -> dict[str, Any]:
        self._ensure_started()
        if not self._enabled or self._mode != "sqlite":
            return {"enabled": self._enabled, "mode": self._mode, "total_rows": 0, "providers": {}}
        conn = None
        try:
            conn = sqlite3.connect(self._db_path, timeout=2.0)
            total = int(conn.execute("SELECT COUNT(*) FROM song_provider").fetchone()[0])
            rows = conn.execute(
                """
                SELECT provider,
                       SUM(CASE WHEN has_song = 1 THEN 1 ELSE 0 END) AS positives,
                       SUM(CASE WHEN has_song = 0 THEN 1 ELSE 0 END) AS negatives,
                       SUM(CASE WHEN has_song = 1 AND avg_latency_ms IS NOT NULL THEN avg_latency_ms ELSE 0 END) AS sum_lat,
                       SUM(CASE WHEN has_song = 1 AND avg_latency_ms IS NOT NULL THEN 1 ELSE 0 END) AS lat_cnt,
                       best_tier
                FROM song_provider
                GROUP BY provider, best_tier
                """
            ).fetchall()

            provs: dict[str, dict[str, Any]] = {}
            lat_acc: dict[str, list[float]] = {}
            for prov, pos, neg, sum_lat, lat_cnt, tier in rows:
                entry = provs.setdefault(
                    prov,
                    {"positives": 0, "negatives": 0, "hit_rate": 0.0, "avg_latency_ms": None, "by_tier": {}},
                )
                p_cnt = int(pos or 0)
                n_cnt = int(neg or 0)
                entry["positives"] += p_cnt
                entry["negatives"] += n_cnt
                if lat_cnt:
                    acc = lat_acc.setdefault(prov, [0.0, 0.0])
                    acc[0] += float(sum_lat or 0.0)
                    acc[1] += float(lat_cnt)
                if tier:
                    entry["by_tier"][tier] = entry["by_tier"].get(tier, 0) + p_cnt

            for prov, entry in provs.items():
                tot = entry["positives"] + entry["negatives"]
                entry["hit_rate"] = round(entry["positives"] / tot, 4) if tot > 0 else 0.0
                acc_lat = lat_acc.get(prov)
                if acc_lat and acc_lat[1] > 0:
                    entry["avg_latency_ms"] = round(acc_lat[0] / acc_lat[1], 2)

            return {"enabled": True, "mode": "sqlite", "total_rows": total, "providers": provs}
        except Exception as exc:
            logger.debug("Provider index stats failed: %s", exc)
            return {"enabled": self._enabled, "mode": self._mode, "total_rows": 0, "providers": {}}
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    def get_priors(self) -> dict[str, float]:
        """Return cached per-provider base-weight priors clamped to [0.5, 1.5]."""
        now = time.time()
        ts, cached = self._priors_cache
        if now - ts < 30.0:
            return cached
        stats = self.get_stats()
        provs = stats.get("providers") or {}
        latencies = [p["avg_latency_ms"] for p in provs.values() if p.get("avg_latency_ms") and p["avg_latency_ms"] > 0]
        baseline_ms = sorted(latencies)[len(latencies) // 2] if latencies else 400.0
        priors: dict[str, float] = {}
        for name, info in provs.items():
            total = info["positives"] + info["negatives"]
            if total < 5:
                continue
            lat = info.get("avg_latency_ms") or baseline_ms
            raw = info["hit_rate"] * (baseline_ms / max(lat, 20.0))
            priors[name] = max(0.5, min(1.5, raw))
        self._priors_cache = (now, priors)
        return priors


_INDEX = ProviderRoutingIndex()
atexit.register(_INDEX.close)


def get_provider_index() -> ProviderRoutingIndex:
    return _INDEX
