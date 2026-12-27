"""Characterization tests locking current Lyrica behavior before the v2 refactor.

Covers (all offline with deterministic fake providers — no live network):
1. Fallback order & exact calls made.
2. Chosen source & detected tier (plain / line / word).
3. Typed errors (ProviderTimeout / ProviderHTTPError) vs clean not_found.
4. Negative cache policy (only clean absence is negative-cached).
5. `/lyrics/` (v1) and `/v2/lyrics` (v2) output shapes and headers.
"""

from __future__ import annotations

import asyncio

import pytest
from fastapi.testclient import TestClient

from src import cache, fetch_controller, lyrics_core
from src.asgi import create_app
from src.core import providers
from src.core.negative_cache import negative_cache
from src.core.provider_index import get_provider_index
from src.sources import ALL_FETCHERS
from src.sources.base_fetcher import ProviderHTTPError, ProviderTimeout


def _sample_line(source: str, artist: str, song: str) -> dict:
    return {
        "source": source,
        "artist": artist,
        "title": song,
        "lyrics": "First line of the song lyrics\nSecond line of the song lyrics",
        "hasTimestamps": True,
        "duration": 210,
        "timed_lyrics": [
            {"id": "lrc_0", "text": "First line of the song lyrics", "start_time": 1000, "end_time": 4000},
            {"id": "lrc_1", "text": "Second line of the song lyrics", "start_time": 4000, "end_time": 7000},
        ],
    }


def _sample_word(source: str, artist: str, song: str) -> dict:
    base = _sample_line(source, artist, song)
    base["sync_level"] = "word"
    base["timed_lyrics"][0]["words"] = [
        {"text": "First", "start": 1000, "end": 1500},
        {"text": "line", "start": 1500, "end": 2000},
    ]
    return base


def _sample_plain(source: str, artist: str, song: str) -> dict:
    return {
        "source": source,
        "artist": artist,
        "title": song,
        "lyrics": "First line of the song lyrics\nSecond line of the song lyrics",
        "hasTimestamps": False,
        "duration": 210,
    }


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
    yield tmp_path
    cache._MEMORY_CACHE.clear()
    negative_cache.clear()
    get_provider_index().clear()
    providers.reset()


def _install_fake_providers(monkeypatch, impl_map: dict, order: list[str]) -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(fetch_controller, "_SOURCE_ORDER", list(order))

    class _Fake:
        def __init__(self, name: str, fn, tiers: tuple[str, ...]):
            self.source_name = name
            self.tiers = tiers
            self.regions = ()
            self.scripts = ()
            self._fn = fn

        async def fetch(self, artist: str, song: str, timestamps: bool = False, **kwargs):
            calls.append(self.source_name)
            return await self._fn(artist, song, timestamps, **kwargs)

    ALL_FETCHERS.clear()
    for name in order:
        fn, tiers = impl_map[name]
        ALL_FETCHERS[name] = _Fake(name, fn, tiers)

    # Restore after test completes via monkeypatch teardown
    monkeypatch.setattr(
        fetch_controller,
        "ALL_FETCHERS",
        ALL_FETCHERS,
    )
    return calls


def test_char_fallback_order_and_chosen_source(isolated, monkeypatch):
    async def miss(artist, song, timestamps=False, **kwargs):
        return None

    async def hit(artist, song, timestamps=False, **kwargs):
        return _sample_line("prov_b", artist, song)

    saved = dict(ALL_FETCHERS)
    try:
        calls = _install_fake_providers(
            monkeypatch,
            {"prov_a": (miss, ("line", "plain")), "prov_b": (hit, ("line", "plain"))},
            ["prov_a", "prov_b"],
        )
        res = asyncio.run(
            fetch_controller.fetch_lyrics_controller(
                "Coldplay", "Yellow", timestamps=True, pass_param=False, sequence=["prov_a", "prov_b"]
            )
        )
        assert res["status"] == "success"
        assert res["data"]["source"] == "prov_b"
        assert calls == ["prov_a", "prov_b"]
    finally:
        ALL_FETCHERS.clear()
        ALL_FETCHERS.update(saved)


def test_char_word_tier_preferred_when_available(isolated, monkeypatch):
    async def word_hit(artist, song, timestamps=False, **kwargs):
        return _sample_word("prov_w", artist, song)

    async def line_hit(artist, song, timestamps=False, **kwargs):
        return _sample_line("prov_l", artist, song)

    saved = dict(ALL_FETCHERS)
    try:
        calls = _install_fake_providers(
            monkeypatch,
            {"prov_l": (line_hit, ("line", "plain")), "prov_w": (word_hit, ("word", "line", "plain"))},
            ["prov_l", "prov_w"],
        )
        meta: dict = {}
        res = asyncio.run(
            fetch_controller.fetch_lyrics_controller(
                "Coldplay",
                "Yellow",
                timestamps=True,
                word_level=True,
                sequence=["prov_l", "prov_w"],
                meta=meta,
            )
        )
        assert res["status"] == "success"
        assert res["data"]["source"] == "prov_w"
        assert meta["tier"] == "word"
        assert calls == ["prov_w"]
    finally:
        ALL_FETCHERS.clear()
        ALL_FETCHERS.update(saved)


def test_char_error_vs_clean_not_found_negative_cache(isolated, monkeypatch):
    async def boom_timeout(artist, song, timestamps=False, **kwargs):
        raise ProviderTimeout("upstream timeout")

    async def boom_500(artist, song, timestamps=False, **kwargs):
        raise ProviderHTTPError(500, "internal server error")

    async def clean_miss(artist, song, timestamps=False, **kwargs):
        return None

    saved = dict(ALL_FETCHERS)
    try:
        # 1) All providers error -> outcome != not_found -> NOT negative-cached.
        _install_fake_providers(
            monkeypatch,
            {"prov_t": (boom_timeout, ("plain",)), "prov_h": (boom_500, ("plain",))},
            ["prov_t", "prov_h"],
        )
        raw, _tier, key, meta = asyncio.run(
            lyrics_core._get_raw_lyrics_async(
                "ErrArtist", "ErrSong", timestamps=False, pass_param=False, sequence=None,
                fast_mode=False, fast_timeout=5, word_level=False, syllabus=False,
            )
        )
        assert raw is None
        assert meta["outcome"] == "error"
        assert negative_cache.get(key) is None

        # 2) All providers return clean None -> outcome == not_found -> negative-cached.
        _install_fake_providers(
            monkeypatch,
            {"prov_m": (clean_miss, ("plain",))},
            ["prov_m"],
        )
        raw2, _tier2, key2, meta2 = asyncio.run(
            lyrics_core._get_raw_lyrics_async(
                "MissArtist", "MissSong", timestamps=False, pass_param=False, sequence=None,
                fast_mode=False, fast_timeout=5, word_level=False, syllabus=False,
            )
        )
        assert raw2 is None
        assert meta2["outcome"] == "not_found"
        assert negative_cache.get(lyrics_core._negative_key(key2, "plain")) is not None
    finally:
        ALL_FETCHERS.clear()
        ALL_FETCHERS.update(saved)


def test_char_v1_and_v2_response_contracts(isolated, monkeypatch):
    async def line_hit(artist, song, timestamps=False, **kwargs):
        return _sample_line("prov_line", artist, song)

    saved = dict(ALL_FETCHERS)
    try:
        _install_fake_providers(
            monkeypatch,
            {"prov_line": (line_hit, ("line", "plain"))},
            ["prov_line"],
        )
        app = create_app()
        client = TestClient(app)

        # /lyrics/ (v1 legacy envelope)
        r1 = client.get("/lyrics/", params={"artist": "Coldplay", "song": "Yellow", "timestamps": "true"})
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["status"] == "success"
        assert "data" in b1
        assert b1["data"]["source"] == "prov_line"
        assert b1["data"]["lyrics"]
        assert isinstance(b1["data"]["timed_lyrics"], list)

        # /v2/lyrics (v2 compact envelope)
        r2 = client.get("/v2/lyrics", params={"artist": "Coldplay", "song": "Yellow", "tier": "line"})
        assert r2.status_code == 200
        b2 = r2.json()
        assert {"v", "tier", "src", "artist", "title", "lines", "dur"}.issubset(b2.keys())
        assert b2["tier"] == "line"
        assert b2["src"] == "prov_line"
        assert r2.headers.get("X-Cache-Tier") == "line"
    finally:
        ALL_FETCHERS.clear()
        ALL_FETCHERS.update(saved)
