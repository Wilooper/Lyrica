"""Repeatable Part 1 benchmark (P0/final) using an in-process async mock-provider."""

from __future__ import annotations

import asyncio
import json
import math
import os
import sys
import tempfile
import time

import httpx
import psutil

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def pct(vals: list[float], p: float) -> float:
    if not vals:
        return 0.0
    s = sorted(vals)
    k = (len(s) - 1) * (p / 100.0)
    f, c = math.floor(k), math.ceil(k)
    if f == c:
        return round(s[int(k)], 3)
    return round(s[f] * (c - k) + s[c] * (k - f), 3)


async def bench_case(client: httpx.AsyncClient, url: str, total: int, concurrency: int) -> dict:
    sem = asyncio.Semaphore(concurrency)
    lats: list[float] = []
    ok = 0

    async def one():
        nonlocal ok
        async with sem:
            t0 = time.perf_counter()
            r = await client.get(url)
            lats.append((time.perf_counter() - t0) * 1000.0)
            if r.status_code == 200:
                ok += 1

    t_start = time.perf_counter()
    await asyncio.gather(*(one() for _ in range(total)))
    elapsed = max(0.0001, time.perf_counter() - t_start)
    return {
        "total": total,
        "ok": ok,
        "concurrency": concurrency,
        "rps": round(total / elapsed, 1),
        "p50_ms": pct(lats, 50),
        "p95_ms": pct(lats, 95),
        "p99_ms": pct(lats, 99),
    }


async def main() -> None:
    os.environ["LYRICA_RATELIMIT_ENABLED"] = "false"
    tmp_dir = tempfile.mkdtemp(prefix="lyrica_p0_")

    from src import cache
    from src.asgi import app
    from src.sources import ALL_FETCHERS
    from src.sources.base_fetcher import BaseFetcher, build_result

    cache.CACHE_DIR = tmp_dir
    cache._MEMORY_CACHE.clear()

    class _MockProvider(BaseFetcher):
        source_name = "lrclib"
        tiers = ("word", "line", "plain")

        async def fetch(self, artist: str, song: str, timestamps: bool = False):
            await asyncio.sleep(0.03)  # 30 ms simulated upstream
            return build_result(
                source="lrclib",
                artist=artist,
                title=song,
                lyrics="Look at the stars\nLook how they shine for you",
                has_timestamps=True,
                timed_lyrics=[
                    {"id": "lrc_0", "text": "Look at the stars", "start_time": 1000, "end_time": 3000},
                    {"id": "lrc_1", "text": "Look how they shine for you", "start_time": 3000, "end_time": 6000},
                ],
            )

    saved_fetchers = dict(ALL_FETCHERS)
    ALL_FETCHERS.clear()
    ALL_FETCHERS["lrclib"] = _MockProvider()

    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            # 1. Cold miss (unique songs)
            miss_lats = []
            for i in range(10):
                t0 = time.perf_counter()
                r = await client.get(f"/v2/lyrics?artist=Coldplay&song=MockSong{i}&sequence=lrclib&tier=line")
                miss_lats.append((time.perf_counter() - t0) * 1000.0)
                assert r.status_code == 200

            # 2. L1 hit at concurrency 1, 50, 200
            c1 = await bench_case(client, "/v2/lyrics?artist=Coldplay&song=MockSong0&tier=line", 200, 1)
            c50 = await bench_case(client, "/v2/lyrics?artist=Coldplay&song=MockSong0&tier=line", 400, 50)
            c200 = await bench_case(client, "/v2/lyrics?artist=Coldplay&song=MockSong0&tier=line", 600, 200)

            # 3. L3 disk hit (clear L1, keep disk)
            cache._MEMORY_CACHE.clear()
            l3_lats = []
            for i in range(10):
                t0 = time.perf_counter()
                r = await client.get(f"/v2/lyrics?artist=Coldplay&song=MockSong{i}&tier=line")
                l3_lats.append((time.perf_counter() - t0) * 1000.0)
                assert r.status_code == 200

        rss_mb = round(psutil.Process(os.getpid()).memory_info().rss / (1024 * 1024), 2)
        report = {
            "miss_10": {"p50_ms": pct(miss_lats, 50), "p95_ms": pct(miss_lats, 95), "p99_ms": pct(miss_lats, 99)},
            "l3_disk_10": {"p50_ms": pct(l3_lats, 50), "p95_ms": pct(l3_lats, 95), "p99_ms": pct(l3_lats, 99)},
            "l1_c1": c1,
            "l1_c50": c50,
            "l1_c200": c200,
            "rss_mb": rss_mb,
        }
        print(json.dumps(report, indent=2))
        return report
    finally:
        ALL_FETCHERS.clear()
        ALL_FETCHERS.update(saved_fetchers)


def run_benchmark() -> dict:
    """Synchronous entrypoint used by ``python -m src.cli bench``."""
    return asyncio.run(main())


if __name__ == "__main__":
    asyncio.run(main())
