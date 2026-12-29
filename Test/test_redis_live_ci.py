"""Live Redis integration tests (run in CI with redis:7-alpine service container).

Skipped automatically when REDIS_URL is not set locally.
Covers:
1. Shared rate limits stored in Redis across independent calls.
2. Paused / unreachable Redis fails open without raising.
3. Provider breaker state persists in Redis across a simulated restart.
"""

from __future__ import annotations

import os
import time

import pytest
import redis

pytestmark = pytest.mark.skipif(
    not os.getenv("REDIS_URL"),
    reason="requires live REDIS_URL (enabled in CI)",
)


def test_redis_shared_rate_limits():
    from src.api import deps

    url = os.environ["REDIS_URL"]
    client = redis.Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2)
    key = f"ci_ratelimit_{int(time.time() * 1000)}"
    try:
        # Clean slate for this test key
        assert client.ping() is True
        now = time.time()
        res1 = deps._check_redis_limit(client, key, now, 60, 2)
        res2 = deps._check_redis_limit(client, key, now, 60, 2)
        res3 = deps._check_redis_limit(client, key, now, 60, 2)

        assert res1 is not None and res1[0] is True
        assert res2 is not None and res2[0] is True
        assert res3 is not None and res3[0] is False
    finally:
        client.close()


def test_redis_paused_or_unreachable_fails_open():
    from src.api import deps
    from src.core import provider_store

    # Point at an unreachable local port (simulates paused/down Redis).
    dead = redis.Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.3, socket_timeout=0.3)
    try:
        assert deps._check_redis_limit(dead, "ci_dead_key", time.time(), 60, 2) is None
    finally:
        dead.close()

    # Verify rate_limit() falls back to in-memory sliding window and still returns 429.
    import asyncio
    from types import SimpleNamespace
    from fastapi import HTTPException

    orig_enabled, orig_limit, orig_window = deps._ENABLED, deps._LIMIT, deps._WINDOW
    orig_get_cli = deps._get_redis_client
    dead2 = redis.Redis(host="127.0.0.1", port=1, socket_connect_timeout=0.3, socket_timeout=0.3)
    deps._ENABLED = True
    deps._LIMIT = 2
    deps._WINDOW = 60
    deps._get_redis_client = lambda: dead2  # type: ignore[assignment]
    with deps._lock:
        deps._buckets.clear()
    try:
        req = SimpleNamespace(client=SimpleNamespace(host="198.51.100.77"), headers={})
        asyncio.run(deps.rate_limit(req, SimpleNamespace(headers={})))
        asyncio.run(deps.rate_limit(req, SimpleNamespace(headers={})))
        with pytest.raises(HTTPException) as exc:
            asyncio.run(deps.rate_limit(req, SimpleNamespace(headers={})))
        assert exc.value.status_code == 429
    finally:
        dead2.close()
        deps._ENABLED, deps._LIMIT, deps._WINDOW = orig_enabled, orig_limit, orig_window
        deps._get_redis_client = orig_get_cli  # type: ignore[assignment]
        with deps._lock:
            deps._buckets.clear()

    # Provider store must also fail open rather than raise.
    orig_client = provider_store._redis
    provider_store._redis = lambda: None  # type: ignore[assignment]
    try:
        assert provider_store.load_provider_state_redis("ci_unreachable_prov") is None
    finally:
        provider_store._redis = orig_client  # type: ignore[assignment]


def test_redis_breaker_state_persists_after_restart(tmp_path, monkeypatch):
    from src.core import provider_store, providers

    prov_name = f"ci_brk_{int(time.time() * 1000)}"
    monkeypatch.setenv("LYRICA_DATA_DIR", str(tmp_path))

    # Persist a disabled breaker state into Redis.
    now = time.time()
    provider_store.save_provider_state_redis(
        prov_name,
        {
            "state": "disabled",
            "since": now,
            "hold_until": 0,
            "hold_seconds": 60,
            "strikes": 5,
            "disabled_reason": "ci restart persistence check",
            "last_error": "boom",
            "last_ok_at": 0,
            "ewma_latency": 0.0,
        },
        ["fail"] * 5,
        {
            "configured_rpm": 10,
            "effective_rpm": 10,
            "tokens": 0,
            "updated_at": now,
            "cooldown_until": 0,
        },
    )

    # Simulate a full process restart with empty disk and wiped in-memory state.
    providers.reset()
    loaded = provider_store.load_provider_state_redis(prov_name)
    assert loaded is not None
    assert loaded["state"]["state"] == "disabled"
    assert loaded["state"]["disabled_reason"] == "ci restart persistence check"


def test_redis_stores_lyrics_cache_and_negative_cache(tmp_path, monkeypatch):
    from src import cache
    from src.core.negative_cache import negative_cache

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    cache._MEMORY_CACHE.clear()
    negative_cache.clear()

    # 1. Lyrics cache round-trip via Redis L2
    key = cache.make_lyrics_cache_key("CIArtist", f"CISong_{int(time.time() * 1000)}")
    payload = {
        "status": "success",
        "data": {
            "source": "lrclib",
            "artist": "CIArtist",
            "title": "CISong",
            "lyrics": "Line one of cached lyrics\nLine two of cached lyrics",
        },
    }
    cache.save_raw(key, payload, "plain", source="lrclib")
    cache._MEMORY_CACHE.clear()  # force L2/L3 reload
    loaded = cache.load_raw(key)
    assert loaded is not None
    assert loaded[1] == "plain"

    # 2. Negative cache round-trip via Redis L2
    neg_key = f"ci_neg_{int(time.time() * 1000)}"
    negative_cache.set(neg_key, "not_found", ttl=120)
    with negative_cache._lock:
        negative_cache._entries.clear()
    assert negative_cache.get(neg_key) == "not_found"
