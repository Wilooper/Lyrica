"""Regression tests for audit B03 and B07 (request sharing)."""

from __future__ import annotations

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from _asgi_compat import create_app
from src import cache, lyrics_core
from src.core import providers
from src.core.negative_cache import negative_cache
from src.core.provider_index import get_provider_index
from src.sources import ALL_FETCHERS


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


def test_b03_three_concurrent_missing_song_requests_all_get_404(isolated):
    calls = 0
    calls_lock = threading.Lock()

    class _SlowMissingFetcher:
        source_name = "prov_b03"
        tiers = ("line", "plain")
        regions = ()
        scripts = ()

        async def fetch(self, artist, song, timestamps=False, **kwargs):
            nonlocal calls
            with calls_lock:
                calls += 1
            await asyncio.sleep(0.35)
            return None

    saved = dict(ALL_FETCHERS)
    try:
        ALL_FETCHERS.clear()
        ALL_FETCHERS["prov_b03"] = _SlowMissingFetcher()

        client = create_app().test_client()
        url = "/v2/lyrics?artist=B03Artist&song=B03Missing&sequence=prov_b03&tier=line"
        barrier = threading.Barrier(3)

        def worker():
            local_client = client.application.test_client()
            barrier.wait(timeout=5)
            return local_client.get(url).status_code

        with ThreadPoolExecutor(max_workers=3) as pool:
            statuses = list(pool.map(lambda _: worker(), range(3)))

        assert statuses == [404, 404, 404]
        assert calls == 1
    finally:
        ALL_FETCHERS.clear()
        ALL_FETCHERS.update(saved)


def test_b07_different_pass_params_do_not_share_result(isolated, monkeypatch):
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
        calls.append((pass_param, expected_duration_ms))
        await asyncio.sleep(0.15)
        if meta is not None:
            meta["outcome"] = "success"
        return {
            "status": "success",
            "data": {
                "source": "fake_b07",
                "artist": artist,
                "title": song,
                "lyrics": f"lyrics for pass={pass_param}",
                "hasTimestamps": False,
            },
        }

    monkeypatch.setattr(lyrics_core, "fetch_lyrics_controller", fake_controller)

    async def run():
        return await asyncio.gather(
            lyrics_core._get_raw_lyrics_async(
                "B07Artist",
                "PassSong",
                timestamps=False,
                pass_param=False,
                sequence=None,
                fast_mode=False,
                fast_timeout=5,
                word_level=False,
                syllabus=False,
            ),
            lyrics_core._get_raw_lyrics_async(
                "B07Artist",
                "PassSong",
                timestamps=False,
                pass_param=True,
                sequence=None,
                fast_mode=False,
                fast_timeout=5,
                word_level=False,
                syllabus=False,
            ),
        )

    results = asyncio.run(run())
    assert len(calls) == 2
    assert {r[3]["outcome"] for r in results} == {"success"}
    assert {r[0]["data"]["lyrics"] for r in results} == {
        "lyrics for pass=False",
        "lyrics for pass=True",
    }


def test_b07_different_expected_durations_do_not_share_result(isolated, monkeypatch):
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
        calls.append((pass_param, expected_duration_ms))
        await asyncio.sleep(0.15)
        if meta is not None:
            meta["outcome"] = "success"
        return {
            "status": "success",
            "data": {
                "source": "fake_b07",
                "artist": artist,
                "title": song,
                "lyrics": f"lyrics for duration={expected_duration_ms}",
                "hasTimestamps": False,
            },
        }

    monkeypatch.setattr(lyrics_core, "fetch_lyrics_controller", fake_controller)

    async def run():
        return await asyncio.gather(
            lyrics_core._get_raw_lyrics_async(
                "B07Artist",
                "DurationSong",
                timestamps=False,
                pass_param=False,
                sequence=None,
                fast_mode=False,
                fast_timeout=5,
                word_level=False,
                syllabus=False,
                expected_duration_ms=180000,
            ),
            lyrics_core._get_raw_lyrics_async(
                "B07Artist",
                "DurationSong",
                timestamps=False,
                pass_param=False,
                sequence=None,
                fast_mode=False,
                fast_timeout=5,
                word_level=False,
                syllabus=False,
                expected_duration_ms=210000,
            ),
        )

    results = asyncio.run(run())
    assert len(calls) == 2
    assert {c[1] for c in calls} == {180000, 210000}
    assert {r[3]["outcome"] for r in results} == {"success"}
    assert {r[0]["data"]["lyrics"] for r in results} == {
        "lyrics for duration=180000",
        "lyrics for duration=210000",
    }
