"""Regression tests for bucketed duration flight keys (B07)."""

from __future__ import annotations

import asyncio

import pytest

from src import cache, lyrics_core
from src.core import providers
from src.core.negative_cache import negative_cache
from src.core.provider_index import get_provider_index


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    async def _no_async_redis():
        return None

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(cache, "get_redis_client", lambda: None)
    monkeypatch.setattr(cache, "get_async_redis_client", _no_async_redis)
    monkeypatch.setattr(providers, "_ensure_disk_loaded", lambda: None)
    monkeypatch.setattr(providers, "load_provider_state_redis", lambda name: None)
    monkeypatch.setattr(providers, "save_provider_state_redis", lambda *a, **k: None)
    monkeypatch.setattr(providers, "redis_try_acquire_bucket", lambda *a, **k: None)
    monkeypatch.setattr(providers, "redis_refund_token", lambda *a, **k: None)
    cache._MEMORY_CACHE.clear()
    negative_cache.clear()
    get_provider_index().clear()
    providers.reset()
    yield tmp_path
    cache._MEMORY_CACHE.clear()
    negative_cache.clear()
    get_provider_index().clear()
    providers.reset()


def test_b07_duration_flight_key_uses_five_second_bucket(isolated, monkeypatch):
    calls = []

    async def fake_controller(
        artist,
        song,
        timestamps=False,
        pass_param=False,
        expected_duration_ms=None,
        meta=None,
        **kwargs,
    ):
        calls.append(expected_duration_ms)
        await asyncio.sleep(0.15)
        if meta is not None:
            meta["outcome"] = "success"
        return {
            "status": "success",
            "data": {
                "source": "fake_bucket",
                "artist": artist,
                "title": song,
                "lyrics": f"lyrics for duration={expected_duration_ms}",
                "hasTimestamps": False,
            },
        }

    monkeypatch.setattr(lyrics_core, "fetch_lyrics_controller", fake_controller)

    def request(song, duration):
        return lyrics_core._get_raw_lyrics_async(
            "B07BucketArtist",
            song,
            timestamps=False,
            pass_param=False,
            sequence=None,
            fast_mode=False,
            fast_timeout=5,
            word_level=False,
            syllabus=False,
            expected_duration_ms=duration,
        )

    async def run_same_bucket():
        return await asyncio.gather(
            request("SameBucketSong", 200000),
            request("SameBucketSong", 200001),
        )

    results_same = asyncio.run(run_same_bucket())
    assert len(calls) == 1
    assert {r[3]["outcome"] for r in results_same} == {"success"}

    calls.clear()

    async def run_different_bucket():
        return await asyncio.gather(
            request("DifferentBucketSong", 200000),
            request("DifferentBucketSong", 260000),
        )

    results_different = asyncio.run(run_different_bucket())
    assert len(calls) == 2
    assert set(calls) == {200000, 260000}
    assert {r[3]["outcome"] for r in results_different} == {"success"}
