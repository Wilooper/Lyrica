"""Smart matching & multi-provider fallback tests.

Proves wrong-artist ("Talwiinder - Haseena" vs "Kumar Sanu - Haseena"),
wrong-song ("Talwiinder - Haseena" vs "Talwiinder - Wishes"), and
short-name substring traps ("Ali" vs "Kalidas") are flagged and rejected,
allowing the controller/manager to wait for or move to the next provider.
"""

from __future__ import annotations

import asyncio

import pytest

from src import cache, fetch_controller
from src.core import providers
from src.core.negative_cache import negative_cache
from src.core.provider_index import get_provider_index
from src.core.verifier import verify_result
from src.sources import ALL_FETCHERS


@pytest.fixture()
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(providers, "_ensure_disk_loaded", lambda: None)
    monkeypatch.setattr(providers, "load_provider_state_redis", lambda name: None)
    monkeypatch.setattr(providers, "save_provider_state_redis", lambda *a, **k: None)
    monkeypatch.setattr(providers, "redis_try_acquire_bucket", lambda *a, **k: None)
    monkeypatch.setattr(providers, "redis_refund_token", lambda *a, **k: None)
    cache._MEMORY_CACHE.clear()
    negative_cache.clear()
    get_provider_index().clear()
    providers.reset()
    yield
    cache._MEMORY_CACHE.clear()
    negative_cache.clear()
    get_provider_index().clear()
    providers.reset()


def test_wrong_artist_and_substring_traps_rejected():
    # Kumar Sanu - Haseena must NEVER match Talwiinder - Haseena
    v1 = verify_result(
        "Talwiinder",
        "Haseena",
        {
            "source": "unison",
            "artist": "Kumar Sanu",
            "title": "Haseena",
            "lyrics": "Old Bollywood lyrics line one\nOld Bollywood lyrics line two",
        },
    )
    assert v1["accepted"] is False

    # Short-name substring trap: "Ali" must NOT match "Kalidas"
    v2 = verify_result(
        "Ali",
        "Haseena",
        {
            "source": "unison",
            "artist": "Kalidas",
            "title": "Haseena",
            "lyrics": "Line one of lyrics\nLine two of lyrics",
        },
    )
    assert v2["accepted"] is False


def test_controller_flags_wrong_artist_and_moves_to_next_provider(isolated, monkeypatch):
    calls: list[str] = []

    class _WrongUnison:
        source_name = "unison"
        tiers = ("word", "line", "plain")
        regions = ()
        scripts = ()

        async def fetch(self, artist, song, timestamps=False, **kwargs):
            calls.append("unison")
            return {
                "source": "unison",
                "artist": "Kumar Sanu",
                "title": "Haseena",
                "lyrics": "Wrong artist lyrics line one\nWrong artist lyrics line two",
                "hasTimestamps": False,
            }

    class _RightLrclib:
        source_name = "lrclib"
        tiers = ("word", "line", "plain")
        regions = ()
        scripts = ()

        async def fetch(self, artist, song, timestamps=False, **kwargs):
            calls.append("lrclib")
            return {
                "source": "lrclib",
                "artist": "Talwiinder",
                "title": "Haseena",
                "lyrics": "Right Talwiinder line one\nRight Talwiinder line two",
                "hasTimestamps": True,
                "timed_lyrics": [
                    {"id": "lrc_0", "text": "Right Talwiinder line one", "start_time": 1000, "end_time": 4000},
                    {"id": "lrc_1", "text": "Right Talwiinder line two", "start_time": 4000, "end_time": 8000},
                ],
            }

    saved = dict(ALL_FETCHERS)
    monkeypatch.setattr(fetch_controller, "_SOURCE_ORDER", ["unison", "lrclib"])
    try:
        ALL_FETCHERS.clear()
        ALL_FETCHERS["unison"] = _WrongUnison()
        ALL_FETCHERS["lrclib"] = _RightLrclib()

        meta: dict = {}
        out = asyncio.run(
            fetch_controller.fetch_lyrics_controller(
                "Talwiinder",
                "Haseena",
                timestamps=True,
                sequence=["unison", "lrclib"],
                meta=meta,
            )
        )
        assert out["status"] == "success"
        assert out["data"]["source"] == "lrclib"
        assert out["data"]["artist"] == "Talwiinder"
        assert any(r["provider"] == "unison" for r in meta["rejected"])
        assert calls == ["unison", "lrclib"]
    finally:
        ALL_FETCHERS.clear()
        ALL_FETCHERS.update(saved)


def test_controller_flags_wrong_song_and_moves_to_next_provider(isolated, monkeypatch):
    class _WrongSong:
        source_name = "unison"
        tiers = ("line", "plain")
        regions = ()
        scripts = ()

        async def fetch(self, artist, song, timestamps=False, **kwargs):
            return {
                "source": "unison",
                "artist": "Talwiinder",
                "title": "Wishes",
                "lyrics": "Wrong song lyrics line one\nWrong song lyrics line two",
                "hasTimestamps": False,
            }

    class _RightSong:
        source_name = "lrclib"
        tiers = ("line", "plain")
        regions = ()
        scripts = ()

        async def fetch(self, artist, song, timestamps=False, **kwargs):
            return {
                "source": "lrclib",
                "artist": "Talwiinder",
                "title": "Haseena",
                "lyrics": "Right Haseena line one\nRight Haseena line two",
                "hasTimestamps": False,
            }

    saved = dict(ALL_FETCHERS)
    monkeypatch.setattr(fetch_controller, "_SOURCE_ORDER", ["unison", "lrclib"])
    try:
        ALL_FETCHERS.clear()
        ALL_FETCHERS["unison"] = _WrongSong()
        ALL_FETCHERS["lrclib"] = _RightSong()

        meta: dict = {}
        out = asyncio.run(
            fetch_controller.fetch_lyrics_controller(
                "Talwiinder",
                "Haseena",
                timestamps=False,
                sequence=["unison", "lrclib"],
                meta=meta,
            )
        )
        assert out["status"] == "success"
        assert out["data"]["source"] == "lrclib"
        assert out["data"]["title"] == "Haseena"
        assert any(r["provider"] == "unison" for r in meta["rejected"])
    finally:
        ALL_FETCHERS.clear()
        ALL_FETCHERS.update(saved)


def test_controller_populates_meta_skipped_on_cooldown(isolated, monkeypatch):
    import time

    class _Dummy:
        source_name = "lrclib"
        tiers = ("line", "plain")
        regions = ()
        scripts = ()

        async def fetch(self, artist, song, timestamps=False, **kwargs):
            return None

    saved = dict(ALL_FETCHERS)
    monkeypatch.setattr(fetch_controller, "_SOURCE_ORDER", ["lrclib"])
    try:
        ALL_FETCHERS.clear()
        ALL_FETCHERS["lrclib"] = _Dummy()
        st = providers.get_state("lrclib")
        with st.lock:
            st.cooldown_until = time.time() + 600
        meta: dict = {}
        out = asyncio.run(
            fetch_controller.fetch_lyrics_controller(
                "Coldplay", "Yellow", timestamps=False, sequence=["lrclib"], pass_param=True, meta=meta
            )
        )
        assert out["status"] == "error"
        assert any(s["provider"] == "lrclib" and s["reason"] == "rate_limited" for s in meta["skipped"])
    finally:
        ALL_FETCHERS.clear()
        ALL_FETCHERS.update(saved)
