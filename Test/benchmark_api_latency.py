"""
Test/benchmark_api_latency.py

Performance / latency benchmark for the ASGI app. Starts a real uvicorn server,
then measures, per endpoint:
  * sequential latency: mean / p50 / p95 / p99 / max (ms)
  * concurrent throughput: requests/sec at a given concurrency

Uses only local, deterministic endpoints (no upstream network), so numbers
reflect the server + framework overhead, not provider latency.

Run:
    python Test/benchmark_api_latency.py
    python Test/benchmark_api_latency.py --seq 300 --total 2000 --concurrency 32
"""

from __future__ import annotations

import argparse
import asyncio
import os
import socket
import statistics
import subprocess
import sys
import time

import httpx

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# (label, path)  — local, deterministic endpoints
ENDPOINTS = [
    ("home", "/"),
    ("health", "/health"),
    ("capabilities", "/v2/capabilities"),
    ("health_v2", "/v2/health"),
    ("cache_stats", "/cache/stats"),
    ("lyrics_missing", "/v2/lyrics"),
]


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _rss_kb(pid: int) -> int:
    try:
        with open(f"/proc/{pid}/status") as fh:
            for line in fh:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except OSError:
        pass
    return 0


def _pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    idx = min(len(s) - 1, int(round((p / 100) * (len(s) - 1))))
    return s[idx]


async def _seq_latency(client: httpx.AsyncClient, base: str, path: str, n: int) -> list[float]:
    lat = []
    for _ in range(n):
        t0 = time.perf_counter()
        r = await client.get(base + path)
        lat.append((time.perf_counter() - t0) * 1000)
        r.raise_for_status() if False else None  # 400s are expected for some endpoints
    return lat


async def _throughput(base: str, path: str, total: int, concurrency: int) -> float:
    sem = asyncio.Semaphore(concurrency)

    async def one(client):
        async with sem:
            await client.get(base + path)

    async with httpx.AsyncClient(timeout=30.0) as client:
        t0 = time.perf_counter()
        await asyncio.gather(*[one(client) for _ in range(total)])
        elapsed = time.perf_counter() - t0
    return total / elapsed


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seq", type=int, default=200, help="sequential requests per endpoint")
    ap.add_argument("--total", type=int, default=1000, help="concurrent requests for throughput")
    ap.add_argument("--concurrency", type=int, default=32)
    args = ap.parse_args()

    port = _free_port()
    env = dict(os.environ)
    env["LYRICA_RATELIMIT_ENABLED"] = "false"
    env["CACHE_DIR"] = "/tmp/opencode/bench_cache"
    env.setdefault("ADMIN_KEY", "bench-key")
    server = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "src.asgi:app", "--port", str(port), "--log-level", "warning"],
        cwd=ROOT, env=env,
    )
    base = f"http://127.0.0.1:{port}"
    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            for _ in range(80):
                try:
                    await client.get(base + "/health")
                    break
                except Exception:
                    await asyncio.sleep(0.25)

            # Warmup
            for _, path in ENDPOINTS:
                for _ in range(5):
                    await client.get(base + path)

            print(f"uvicorn pid={server.pid}  RSS={_rss_kb(server.pid)} KiB  "
                  f"seq={args.seq}  total={args.total}  concurrency={args.concurrency}\n")
            header = f"{'endpoint':16s} {'mean':>8s} {'p50':>8s} {'p95':>8s} {'p99':>8s} {'max':>8s} {'rps':>9s}"
            print(header)
            print("-" * len(header))
            for label, path in ENDPOINTS:
                lat = await _seq_latency(client, base, path, args.seq)
                rps = await _throughput(base, path, args.total, args.concurrency)
                print(
                    f"{label:16s} {statistics.mean(lat):8.2f} {_pct(lat,50):8.2f} "
                    f"{_pct(lat,95):8.2f} {_pct(lat,99):8.2f} {max(lat):8.2f} {rps:9.0f}"
                )
            print(f"\nfinal RSS: {_rss_kb(server.pid)} KiB")
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
