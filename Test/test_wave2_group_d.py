"""Wave 2 Group D regression tests: lookup, cache, queueing, negative cache, config, Cache-Control."""

from __future__ import annotations

import asyncio
import types
from unittest.mock import AsyncMock, patch

import httpx
import pytest


def _make_lyrics_result(source: str, artist: str, song: str, tier: str = "line") -> dict:
    base = {
        "source": source,
        "artist": artist,
        "title": song,
        "lyrics": "line one here\nline two here",
        "hasTimestamps": tier != "plain",
    }
    if tier in ("line", "word", "syllable"):
        timed = [
            {"id": "lrc_0", "text": "line one here", "start_time": 1000, "end_time": 3000},
            {"id": "lrc_1", "text": "line two here", "start_time": 3000, "end_time": 5000},
        ]
        if tier in ("word", "syllable"):
            for entry in timed:
                word = {"text": entry["text"], "start": entry["start_time"], "end": entry["end_time"]}
                if tier == "syllable":
                    word["syllables"] = [{"text": "line", "start": entry["start_time"], "end": entry["end_time"]}]
                entry["words"] = [word]
        base["timed_lyrics"] = timed
    return base


# ── Issue 18: Tier upgrades query only capable providers ──────────────────────

def test_issue18_word_upgrade_skips_line_only_and_plain_only_providers(tmp_path, monkeypatch):
    from src import cache, lyrics_core
    from src.core import providers
    from src.core.negative_cache import negative_cache
    from src.core.provider_index import get_provider_index
    from src.sources import ALL_FETCHERS
    from src.sources.base_fetcher import fetcher_tiers

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    cache._MEMORY_CACHE.clear()
    negative_cache.clear()
    get_provider_index().clear()
    providers.reset()

    line_cached = {
        "status": "success",
        "data": _make_lyrics_result("lrclib", "Artist", "Song18", tier="line"),
    }
    raw_key = cache.make_lyrics_cache_key("Artist", "Song18")
    cache.save_raw(raw_key, line_cached, "line", source="lrclib")

    called: list[str] = []

    def make_fake(name: str):
        async def _fake_fetch(artist, song, timestamps=False, **kwargs):
            called.append(name)
            return None
        return _fake_fetch

    for name, fetcher in ALL_FETCHERS.items():
        monkeypatch.setattr(fetcher, "fetch", make_fake(name))

    async def _run():
        return await lyrics_core._get_raw_lyrics_async(
            "Artist",
            "Song18",
            timestamps=True,
            pass_param=False,
            sequence=None,
            fast_mode=False,
            fast_timeout=10,
            word_level=True,
            syllabus=False,
        )

    res, tier, _key, _meta = asyncio.run(_run())
    assert res is not None
    assert tier == "line"
    assert called, "Expected at least one word-capable provider to be queried"
    non_word = [
        name for name in called
        if not any(t in ("word", "syllable") for t in fetcher_tiers(ALL_FETCHERS[name]))
    ]
    assert non_word == [], f"Non-word providers were re-queried during line->word upgrade: {non_word}"


def test_issue18_line_upgrade_skips_plain_only_providers(tmp_path, monkeypatch):
    from src import cache, lyrics_core
    from src.core import providers
    from src.core.negative_cache import negative_cache
    from src.core.provider_index import get_provider_index
    from src.sources import ALL_FETCHERS
    from src.sources.base_fetcher import fetcher_tiers

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    cache._MEMORY_CACHE.clear()
    negative_cache.clear()
    get_provider_index().clear()
    providers.reset()

    plain_cached = {
        "status": "success",
        "data": _make_lyrics_result("genius", "Artist", "Song18p", tier="plain"),
    }
    raw_key = cache.make_lyrics_cache_key("Artist", "Song18p")
    cache.save_raw(raw_key, plain_cached, "plain", source="genius")

    called: list[str] = []

    def make_fake(name: str):
        async def _fake_fetch(artist, song, timestamps=False, **kwargs):
            called.append(name)
            return None
        return _fake_fetch

    for name, fetcher in ALL_FETCHERS.items():
        monkeypatch.setattr(fetcher, "fetch", make_fake(name))

    async def _run():
        return await lyrics_core._get_raw_lyrics_async(
            "Artist",
            "Song18p",
            timestamps=True,
            pass_param=False,
            sequence=None,
            fast_mode=False,
            fast_timeout=10,
            word_level=False,
            syllabus=False,
        )

    res, tier, _key, _meta = asyncio.run(_run())
    assert res is not None
    assert tier == "plain"
    assert called, "Expected line-capable providers to be queried"
    plain_only_called = [
        name for name in called
        if fetcher_tiers(ALL_FETCHERS[name]) == ("plain",)
    ]
    assert plain_only_called == [], f"Plain-only providers were queried during plain->line upgrade: {plain_only_called}"


# ── Issue 19: Honour sequence and pass=true on cache hits ─────────────────────

def test_issue19_pass_true_misses_cache_when_source_not_in_sequence(tmp_path, monkeypatch):
    from src import cache, lyrics_core
    from src.core import providers
    from src.core.negative_cache import negative_cache

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    cache._MEMORY_CACHE.clear()
    negative_cache.clear()
    providers.reset()

    raw_key = cache.make_lyrics_cache_key("Artist", "Song19a")
    cache.save_raw(
        raw_key,
        {"status": "success", "data": _make_lyrics_result("lrclib", "Artist", "Song19a", tier="line")},
        "line",
        source="lrclib",
    )

    fetched_sequences = []

    async def fake_ctrl(artist, song, **kwargs):
        fetched_sequences.append((kwargs.get("sequence"), kwargs.get("pass_param")))
        if kwargs.get("meta") is not None:
            kwargs["meta"]["outcome"] = "success"
        return {"status": "success", "data": _make_lyrics_result("lrcmux", artist, song, tier="line")}

    monkeypatch.setattr(lyrics_core, "fetch_lyrics_controller", fake_ctrl)

    async def _run():
        return await lyrics_core._get_raw_lyrics_async(
            "Artist",
            "Song19a",
            timestamps=True,
            pass_param=True,
            sequence="lrcmux",
            fast_mode=False,
            fast_timeout=10,
            word_level=False,
            syllabus=False,
        )

    res, _tier, _key, _meta = asyncio.run(_run())
    assert fetched_sequences == [("lrcmux", True)]
    assert res["data"]["source"] == "lrcmux"


def test_issue19_sequence_without_pass_does_not_return_unrelated_cached_source(tmp_path, monkeypatch):
    from src import cache, lyrics_core
    from src.core import providers
    from src.core.negative_cache import negative_cache

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    cache._MEMORY_CACHE.clear()
    negative_cache.clear()
    providers.reset()

    raw_key = cache.make_lyrics_cache_key("Artist", "Song19b")
    cache.save_raw(
        raw_key,
        {"status": "success", "data": _make_lyrics_result("lrclib", "Artist", "Song19b", tier="line")},
        "line",
        source="lrclib",
    )

    fetched = []

    async def fake_ctrl(artist, song, **kwargs):
        fetched.append(kwargs.get("sequence"))
        if kwargs.get("meta") is not None:
            kwargs["meta"]["outcome"] = "success"
        return {"status": "success", "data": _make_lyrics_result("lrcmux", artist, song, tier="line")}

    monkeypatch.setattr(lyrics_core, "fetch_lyrics_controller", fake_ctrl)

    async def _run():
        return await lyrics_core._get_raw_lyrics_async(
            "Artist",
            "Song19b",
            timestamps=True,
            pass_param=False,
            sequence="lrcmux",
            fast_mode=False,
            fast_timeout=10,
            word_level=False,
            syllabus=False,
        )

    res, _tier, _key, _meta = asyncio.run(_run())
    assert fetched == ["lrcmux"]
    assert res["data"]["source"] == "lrcmux"


def test_issue19_v2_lyrics_honours_sequence_on_view_cache_hit(tmp_path, monkeypatch):
    from src import cache, lyrics_core
    from src.asgi import app
    from src.core.negative_cache import negative_cache

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    cache._MEMORY_CACHE.clear()
    negative_cache.clear()

    async def fake_ctrl(artist, song, **kwargs):
        seq = kwargs.get("sequence") or "lrclib"
        src = seq.split(",")[0]
        if kwargs.get("meta") is not None:
            kwargs["meta"]["outcome"] = "success"
        return {"status": "success", "data": _make_lyrics_result(src, artist, song, tier="line")}

    monkeypatch.setattr(lyrics_core, "fetch_lyrics_controller", fake_ctrl)

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            r1 = await client.get("/v2/lyrics", params={"artist": "Artist19", "song": "ViewHit", "tier": "line"})
            assert r1.status_code == 200
            assert r1.json()["src"] == "lrclib"

            r2 = await client.get(
                "/v2/lyrics",
                params={"artist": "Artist19", "song": "ViewHit", "tier": "line", "sequence": "lrcmux", "pass": "true"},
            )
            assert r2.status_code == 200
            assert r2.json()["src"] == "lrcmux"

            r3 = await client.get(
                "/v2/lyrics",
                params={"artist": "Artist19", "song": "ViewHit", "tier": "line", "sequence": "lrcmux"},
            )
            assert r3.status_code == 200
            assert r3.json()["src"] == "lrcmux"

    asyncio.run(_run())


# ── Issue 21: Bounded queue wait before 503 busy ──────────────────────────────

def test_issue21_bounded_wait_succeeds_when_slot_frees(tmp_path, monkeypatch):
    from src import cache, lyrics_core
    from src.api import lyrics as lyrics_api
    from src.asgi import app

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    cache._MEMORY_CACHE.clear()
    monkeypatch.setattr(lyrics_api, "_LOOKUP_QUEUE_TIMEOUT", 0.5)
    monkeypatch.setattr(lyrics_api, "_MAX_CONCURRENT_LOOKUPS", 1)
    lyrics_api._LOOKUP_SEMAPHORES.clear()

    async def fake_ctrl(artist, song, **kwargs):
        if kwargs.get("meta") is not None:
            kwargs["meta"]["outcome"] = "success"
        return {"status": "success", "data": _make_lyrics_result("lrclib", artist, song, tier="line")}

    monkeypatch.setattr(lyrics_core, "fetch_lyrics_controller", fake_ctrl)

    async def _run():
        sem = lyrics_api._get_lookup_semaphore()
        await sem.acquire()

        async def _release_soon():
            await asyncio.sleep(0.08)
            sem.release()

        releaser = asyncio.create_task(_release_soon())
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            r = await client.get("/v2/lyrics", params={"artist": "A21", "song": "FreeSoon", "tier": "line"})
        await releaser
        assert r.status_code == 200

    asyncio.run(_run())


def test_issue21_bounded_wait_returns_503_after_timeout(tmp_path, monkeypatch):
    from src import cache
    from src.api import lyrics as lyrics_api
    from src.asgi import app

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    cache._MEMORY_CACHE.clear()
    monkeypatch.setattr(lyrics_api, "_LOOKUP_QUEUE_TIMEOUT", 0.08)
    monkeypatch.setattr(lyrics_api, "_MAX_CONCURRENT_LOOKUPS", 1)
    lyrics_api._LOOKUP_SEMAPHORES.clear()

    async def _run():
        sem = lyrics_api._get_lookup_semaphore()
        await sem.acquire()
        try:
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
                r = await client.get("/v2/lyrics", params={"artist": "A21", "song": "StillBusy", "tier": "line"})
            assert r.status_code == 503
            assert r.json()["err"] == "busy"
        finally:
            sem.release()

    asyncio.run(_run())


def test_issue21_lookup_semaphore_context_manager_times_out(monkeypatch):
    from src.api import lyrics as lyrics_api

    monkeypatch.setattr(lyrics_api, "_LOOKUP_QUEUE_TIMEOUT", 0.05)
    monkeypatch.setattr(lyrics_api, "_MAX_CONCURRENT_LOOKUPS", 1)
    lyrics_api._LOOKUP_SEMAPHORES.clear()

    async def _run():
        sem = lyrics_api._get_lookup_semaphore()
        await sem.acquire()
        try:
            with pytest.raises(TimeoutError):
                async with sem:
                    pass
        finally:
            sem.release()

    asyncio.run(_run())


# ── Issue 24: Negative-cache ONLY genuine not_found ───────────────────────────

def test_issue24_html_garbage_is_not_negative_cached(tmp_path, monkeypatch):
    from src import cache, lyrics_core
    from src.core import providers
    from src.core.negative_cache import negative_cache
    from src.sources import ALL_FETCHERS

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    cache._MEMORY_CACHE.clear()
    negative_cache.clear()
    providers.reset()

    async def fake_html(artist, song, timestamps=False, **kwargs):
        return {
            "source": "lrclib",
            "artist": artist,
            "title": song,
            "lyrics": "<!DOCTYPE html><html><body>Just a moment...</body></html>",
            "hasTimestamps": False,
        }

    for fetcher in ALL_FETCHERS.values():
        monkeypatch.setattr(fetcher, "fetch", fake_html)

    async def _run():
        res, _tier, key, meta = await lyrics_core._get_raw_lyrics_async(
            "Artist24",
            "HtmlGarbage",
            timestamps=False,
            pass_param=True,
            sequence="lrclib",
            fast_mode=False,
            fast_timeout=10,
            word_level=False,
            syllabus=False,
        )
        assert res is None
        assert meta["outcome"] != "not_found"
        assert not lyrics_core._negative_hit(key, ("plain", "line"))

    asyncio.run(_run())


def test_issue24_held_provider_prevents_negative_cache(tmp_path, monkeypatch):
    from src import cache, lyrics_core
    from src.core import providers
    from src.core.negative_cache import negative_cache
    from src.core.provider_index import get_provider_index
    from src.sources import ALL_FETCHERS

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(providers, "_ensure_disk_loaded", lambda: None)
    monkeypatch.setattr(providers, "load_provider_state_redis", lambda name: None)
    cache._MEMORY_CACHE.clear()
    negative_cache.clear()
    get_provider_index().clear()
    providers.reset()

    async def fake_none(artist, song, timestamps=False, **kwargs):
        return None

    for fetcher in ALL_FETCHERS.values():
        monkeypatch.setattr(fetcher, "fetch", fake_none)

    # Mark one provider as held in memory only
    st = providers.get_state("lrcmux")
    with st.lock:
        st.state = "held"
        st.hold_until = 9999999999.0

    async def _run():
        res, _tier, key, meta = await lyrics_core._get_raw_lyrics_async(
            "Artist24",
            "HeldProvider",
            timestamps=True,
            pass_param=False,
            sequence=None,
            fast_mode=False,
            fast_timeout=10,
            word_level=False,
            syllabus=False,
        )
        assert res is None
        assert meta["outcome"] != "not_found"
        assert not lyrics_core._negative_hit(key, ("line",))

    try:
        asyncio.run(_run())
    finally:
        providers.reset()


def test_issue24_clean_all_not_found_is_negative_cached(tmp_path, monkeypatch):
    from src import cache, lyrics_core
    from src.core import providers
    from src.core.negative_cache import negative_cache
    from src.core.provider_index import get_provider_index
    from src.sources import ALL_FETCHERS

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(providers, "_ensure_disk_loaded", lambda: None)
    monkeypatch.setattr(providers, "load_provider_state_redis", lambda name: None)
    cache._MEMORY_CACHE.clear()
    negative_cache.clear()
    get_provider_index().clear()
    providers.reset()

    async def fake_none(artist, song, timestamps=False, **kwargs):
        return None

    for fetcher in ALL_FETCHERS.values():
        monkeypatch.setattr(fetcher, "fetch", fake_none)

    async def _run():
        res, _tier, key, meta = await lyrics_core._get_raw_lyrics_async(
            "Artist24",
            "TrulyMissing",
            timestamps=True,
            pass_param=False,
            sequence=None,
            fast_mode=False,
            fast_timeout=10,
            word_level=False,
            syllabus=False,
        )
        assert res is None
        assert meta["outcome"] == "not_found"
        assert lyrics_core._negative_hit(key, ("line",))

    asyncio.run(_run())


# ── Issue 31: config=true honours default_tier / allow_lower_tier / include_metadata ─

def test_issue31_config_default_tier_and_allow_lower_tier(tmp_path, monkeypatch):
    from src import cache, lyrics_core
    from src.api import lyrics as lyrics_api
    from src.asgi import app

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    cache._MEMORY_CACHE.clear()

    cfg = types.SimpleNamespace(
        default_tier="word",
        allow_lower_tier=False,
        include_metadata=True,
        default_metadata=True,
        default_timestamps=False,
        default_word=False,
        default_syllabus=False,
        default_translate=False,
        default_romanize=False,
        default_fast=False,
        default_language="en",
    )
    monkeypatch.setattr(lyrics_api, "_load_config", lambda: cfg)

    async def fake_ctrl(artist, song, **kwargs):
        if kwargs.get("meta") is not None:
            kwargs["meta"]["outcome"] = "success"
        # Return only line-level; with default_tier=word and allow_lower_tier=False -> 404 tier_unavailable
        return {"status": "success", "data": _make_lyrics_result("lrclib", artist, song, tier="line")}

    monkeypatch.setattr(lyrics_core, "fetch_lyrics_controller", fake_ctrl)

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            r = await client.get("/v2/lyrics", params={"artist": "A31", "song": "ConfigTest", "config": "true"})
            assert r.status_code == 404
            assert r.json()["err"] == "tier_unavailable"

    asyncio.run(_run())


def test_issue31_config_include_metadata(tmp_path, monkeypatch):
    from src import cache, lyrics_core
    from src.api import lyrics as lyrics_api
    from src.asgi import app

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    cache._MEMORY_CACHE.clear()

    cfg = types.SimpleNamespace(
        default_tier="line",
        allow_lower_tier=True,
        include_metadata=True,
        default_metadata=False,
        default_timestamps=True,
        default_word=False,
        default_syllabus=False,
        default_translate=False,
        default_romanize=False,
        default_fast=False,
        default_language="en",
    )
    monkeypatch.setattr(lyrics_api, "_load_config", lambda: cfg)

    async def fake_ctrl(artist, song, **kwargs):
        if kwargs.get("meta") is not None:
            kwargs["meta"]["outcome"] = "success"
        return {"status": "success", "data": _make_lyrics_result("lrclib", artist, song, tier="line")}

    monkeypatch.setattr(lyrics_core, "fetch_lyrics_controller", fake_ctrl)

    fake_meta = AsyncMock(return_value={"success": True, "metadata": {"album": "Test Album", "year": "2024"}})
    with patch("src.metadata_extractor.get_song_metadata_async", new=fake_meta):
        async def _run():
            transport = httpx.ASGITransport(app=app)
            async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
                r = await client.get("/v2/lyrics", params={"artist": "A31", "song": "MetaTest", "config": "true"})
                assert r.status_code == 200
                body = r.json()
                assert "metadata" in body

        asyncio.run(_run())


# ── Cache-Control safety ──────────────────────────────────────────────────────

def test_cache_control_short_for_lower_tier_fallback(tmp_path, monkeypatch):
    from src import cache, lyrics_core
    from src.asgi import app

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    cache._MEMORY_CACHE.clear()

    async def fake_ctrl(artist, song, **kwargs):
        if kwargs.get("meta") is not None:
            kwargs["meta"]["outcome"] = "success"
        return {"status": "success", "data": _make_lyrics_result("lrclib", artist, song, tier="line")}

    monkeypatch.setattr(lyrics_core, "fetch_lyrics_controller", fake_ctrl)

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            r = await client.get("/v2/lyrics", params={"artist": "Acc", "song": "LowerTier", "tier": "word"})
            assert r.status_code == 200
            cc = r.headers.get("cache-control", "")
            assert "3600" not in cc, f"Expected short Cache-Control on lower-tier fallback, got {cc!r}"

    asyncio.run(_run())


def test_cache_control_no_store_for_incomplete_response(tmp_path, monkeypatch):
    from src import cache, lyrics_core
    from src.asgi import app

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    cache._MEMORY_CACHE.clear()

    async def fake_ctrl(artist, song, **kwargs):
        if kwargs.get("meta") is not None:
            kwargs["meta"]["outcome"] = "incomplete"
            kwargs["meta"]["errors"] = [{"provider": "lrcmux", "error": "timeout"}]
        return {"status": "success", "data": _make_lyrics_result("lrclib", artist, song, tier="line")}

    monkeypatch.setattr(lyrics_core, "fetch_lyrics_controller", fake_ctrl)

    async def _run():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            r = await client.get("/v2/lyrics", params={"artist": "Acc", "song": "Incomplete", "tier": "line"})
            assert r.status_code == 200
            cc = r.headers.get("cache-control", "")
            assert "3600" not in cc, f"Expected no-store/short Cache-Control on incomplete response, got {cc!r}"

    asyncio.run(_run())
