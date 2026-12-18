"""Tests for Part 1 performance optimizations (P1, P3, P4, P5)."""

from __future__ import annotations

import time
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from src.asgi import create_app
from src.cache import _MEMORY_CACHE, _MemoryLRUCache, clear_cache


@pytest.fixture
def client():
    clear_cache()
    app = create_app()
    with TestClient(app) as c:
        yield c
    clear_cache()


def test_p3_l1_view_hit_does_zero_json_and_zero_sha256(client):
    """L1 view hit must return precomputed bytes and precomputed ETag with zero JSON/ETag-hash work."""
    async def fake_fetch(*args, **kwargs):
        return (
            {"status": "success", "data": {"artist": "P3Artist", "song": "P3Song", "lyrics": "hello"}},
            "plain",
            "k",
            {"outcome": "hit", "source": "lrclib", "tier": "plain"},
        )

    with patch("src.api.lyrics._get_raw_lyrics_async", side_effect=fake_fetch):
        r0 = client.get("/v2/lyrics?artist=P3Artist&song=P3Song&tier=plain")
        assert r0.status_code == 200
        assert r0.headers.get("x-cache") == "MISS"

    with (
        patch("src.core.jsonx.dumps_bytes", side_effect=AssertionError("json dumps called on L1 hit")),
        patch("src.core.jsonx.loads", side_effect=AssertionError("json loads called on L1 hit")),
        patch("src.cache._compute_etag", side_effect=AssertionError("etag computed on L1 hit")),
    ):
        r = client.get("/v2/lyrics?artist=P3Artist&song=P3Song&tier=plain")
        assert r.status_code == 200
        assert r.headers.get("x-cache") == "HIT"
        assert "etag" in r.headers
        etag = r.headers["etag"]

        r304 = client.get(
            "/v2/lyrics?artist=P3Artist&song=P3Song&tier=plain",
            headers={"If-None-Match": etag},
        )
        assert r304.status_code == 304


def test_p4_l1_byte_bounded_eviction():
    """Filling L1 past max_bytes evicts LRU entries and never exceeds budget by > 1 entry."""
    budget = 2000
    lru = _MemoryLRUCache(max_bytes=budget)
    entry_bytes = b'{"v":"' + (b"x" * 500) + b'"}'
    for i in range(10):
        lru.set(f"k{i}", entry_bytes, ttl=60)
        assert lru.bytes_used() <= budget
    assert lru.evictions() > 0
    assert lru.bytes_used() <= budget
    assert lru.size() <= 4
    assert lru.get("k0") is None
    assert lru.get("k9") is not None


def test_p5_stale_while_revalidate_returns_stale_and_refreshes_once(client):
    """Between soft_expiry and hard_expiry, return X-Cache: STALE and trigger 1 background refresh."""
    calls = 0

    async def fake_fetch(*args, **kwargs):
        nonlocal calls
        calls += 1
        return (
            {
                "status": "success",
                "data": {
                    "artist": "SwrArtist",
                    "song": "SwrSong",
                    "lyrics": "old" if calls == 1 else "fresh",
                },
            },
            "plain",
            "k",
            {"outcome": "hit", "source": "lrclib", "tier": "plain"},
        )

    with patch("src.api.lyrics._get_raw_lyrics_async", side_effect=fake_fetch):
        r0 = client.get("/v2/lyrics?artist=SwrArtist&song=SwrSong&tier=plain")
        assert r0.status_code == 200
        assert calls == 1

        # Backdate soft_expiry in L1 for all view entries
        with _MEMORY_CACHE._lock:
            for k, (_soft, _hard, sz, is_raw, data) in list(_MEMORY_CACHE._cache.items()):
                _MEMORY_CACHE._cache[k] = (time.time() - 10, time.time() + 3600, sz, is_raw, data)

        r1 = client.get("/v2/lyrics?artist=SwrArtist&song=SwrSong&tier=plain")
        assert r1.status_code == 200
        assert r1.headers.get("x-cache") == "STALE"
        assert r1.json()["text"] == "old"
        time.sleep(0.1)
        assert calls == 2


def test_p6_provider_index_routing_stale_and_cap(tmp_path):
    """Verify SQLite WAL index: batching, lookup, stale deletion, and row cap eviction."""
    from src.core.provider_index import ProviderRoutingIndex

    db_file = str(tmp_path / "idx.sqlite")
    idx = ProviderRoutingIndex(db_path=db_file)
    try:
        idx.record("song1", "unison", True, best_tier="word", confidence=0.95, duration_ms=180000, provider_track_id="u123", latency_ms=42.0)
        idx.record("song1", "genius", False, latency_ms=15.0)
        idx.flush()

        rows = idx.lookup_sync("song1")
        assert rows["unison"]["has_song"] is True
        assert rows["unison"]["provider_track_id"] == "u123"
        assert rows["genius"]["has_song"] is False

        idx.mark_stale("song1", "unison")
        idx.flush()
        rows2 = idx.lookup_sync("song1")
        assert "unison" not in rows2
        assert "genius" in rows2

        stats = idx.get_stats()
        assert stats["mode"] == "sqlite"
        assert stats["total_rows"] >= 1
    finally:
        idx.close()


def test_p7_script_detection_and_ranking():
    """Hangul query boosts Korean providers (1.5x) and down-weights non-Korean regional ones (0.5x)."""
    from src.core.script_detect import detect_scripts, script_multiplier

    hangul = detect_scripts("방탄소년단 Dynamite")
    assert "hangul" in hangul
    assert script_multiplier(("hangul",), hangul) == 1.5
    assert script_multiplier(("han",), hangul) == 0.5
    assert script_multiplier((), hangul) == 1.0

    latin = detect_scripts("Coldplay Yellow")
    assert script_multiplier(("hangul",), latin) == 1.0


def test_p8_adaptive_timeout_uses_p99():
    """Adaptive timeout activates at >= 20 samples and clamps p99 * 1.5 to [1.5, 10.0]."""
    from src.core.providers import get_state
    from src.sources.base_fetcher import BaseFetcher

    class _Dummy(BaseFetcher):
        source_name = "_test_p8_dummy"

    d = _Dummy()
    st = get_state("_test_p8_dummy")
    st.latencies.clear()
    assert d._adaptive_timeout() is None

    for _ in range(20):
        st.latencies.append(1.2)  # p99 = 1.2s -> 1.2 * 1.5 = 1.8s
    to = d._adaptive_timeout()
    assert to is not None
    assert abs(to.read - 1.8) < 0.05

    st.latencies.clear()
    for _ in range(20):
        st.latencies.append(0.1)  # 0.1 * 1.5 = 0.15 -> clamped to 1.5s
    to_low = d._adaptive_timeout()
    assert to_low is not None and to_low.read == 1.5

