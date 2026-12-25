"""In-process request coalescing (singleflight) for both sync and async paths."""

from __future__ import annotations

import asyncio
import threading
from contextlib import asynccontextmanager, contextmanager
from typing import AsyncIterator, Iterator

from src.logger import get_logger

logger = get_logger("singleflight")


class _SingleFlight:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._inflight: dict[str, threading.Event] = {}
        self._async_inflight: dict[str, tuple[asyncio.Future, threading.Event]] = {}
        self._leaders = 0
        self._followers = 0
        self._timeouts = 0

    @contextmanager
    def run(self, key: str, timeout: float = 60.0) -> Iterator[bool]:
        """Synchronous singleflight context manager."""
        with self._lock:
            event = self._inflight.get(key)
            if event is None:
                event = threading.Event()
                self._inflight[key] = event
                leader = True
                self._leaders += 1
            else:
                leader = False
                self._followers += 1

        if leader:
            try:
                yield True
            finally:
                with self._lock:
                    self._inflight.pop(key, None)
                event.set()
            return

        if not event.wait(timeout):
            with self._lock:
                self._timeouts += 1
            logger.warning("Singleflight wait timed out for key %s", key[:12])
        yield False

    @asynccontextmanager
    async def run_async(self, key: str, timeout: float = 70.0) -> AsyncIterator[bool]:
        """Async singleflight context manager using a shared Future on the same loop,
        or falling back to a threading.Event when callers are on different loops."""
        loop = asyncio.get_running_loop()
        with self._lock:
            entry = self._async_inflight.get(key)
            if entry is None or entry[0].done():
                fut = loop.create_future()
                ev = threading.Event()
                self._async_inflight[key] = (fut, ev)
                leader = True
                self._leaders += 1
            else:
                fut, ev = entry
                leader = False
                self._followers += 1

        if leader:
            try:
                yield True
            finally:
                with self._lock:
                    self._async_inflight.pop(key, None)
                ev.set()
                if not fut.done():
                    try:
                        def _finish(f: asyncio.Future = fut) -> None:
                            if not f.done():
                                f.set_result(True)
                        loop.call_soon_threadsafe(_finish)
                    except RuntimeError:
                        pass
            return

        if fut.get_loop() is loop:
            try:
                await asyncio.wait_for(asyncio.shield(fut), timeout=timeout)
            except asyncio.TimeoutError:
                with self._lock:
                    self._timeouts += 1
                logger.warning("Async singleflight wait timed out for key %s", key[:12])
        else:
            ok = await asyncio.to_thread(ev.wait, timeout)
            if not ok:
                with self._lock:
                    self._timeouts += 1
                logger.warning("Async singleflight cross-loop wait timed out for key %s", key[:12])
        yield False

    def stats(self) -> dict:
        with self._lock:
            return {
                "inflight": len(self._inflight) + len(self._async_inflight),
                "leaders": self._leaders,
                "followers": self._followers,
                "wait_timeouts": self._timeouts,
            }


singleflight = _SingleFlight()
