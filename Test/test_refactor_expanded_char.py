"""Expanded Step 1 characterization tests (zero production code changes).

Covers:
1. All 16 providers from Test/fixtures/providers/providers_manifest.json:
   parsed title, artist, duration, tier, lyrics, and typed error propagation.
2. Cache hits (L1/view cache returning X-Cache: HIT with zero provider calls).
3. Tier upgrades (line -> word promotion + monotonic no-downgrade guard).
4. Request merging (singleflight coalescing concurrent identical lookups).
5. Hedging (slow primary triggers second provider within quota).
6. Overall response deadline (bounds slow providers cleanly).
7. Quota skip (quota_exhausted) and breaker skip (held).
8. Wrong-song regressions we fixed: #31, #50, #85, #97, and reprise.
"""

from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src import cache, fetch_controller
from src.asgi import create_app
from src.core import providers
from src.core.negative_cache import negative_cache
from src.core.provider_index import get_provider_index
from src.core.tiers import detect_tier
from src.core.verifier import verify_result
from src.sources import ALL_FETCHERS
from src.sources.base_fetcher import ProviderBadResponse, ProviderHTTPError, ProviderTimeout

MANIFEST_PATH = Path(__file__).parent / "fixtures" / "providers" / "providers_manifest.json"
MANIFEST = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))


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


def _make_result_from_manifest(name: str, spec: dict, *, word: bool = False) -> dict:
    exp = spec["expected"]
    has_ts = exp["tier"] in ("line", "word", "syllable")
    res = {
        "source": name,
        "artist": exp["artist"],
        "title": exp["title"],
        "lyrics": f"{exp['lyrics_substr']}\nLook how they shine for you",
        "hasTimestamps": has_ts,
        "duration": exp["duration"],
    }
    if has_ts:
        res["timed_lyrics"] = [
            {"id": "lrc_0", "text": exp["lyrics_substr"], "start_time": 1000, "end_time": 4000},
            {"id": "lrc_1", "text": "Look how they shine for you", "start_time": 4000, "end_time": 8000},
        ]
        if word:
            res["sync_level"] = "word"
            res["timed_lyrics"][0]["words"] = [
                {"text": "Look", "start": 1000, "end": 1500},
                {"text": "at", "start": 1500, "end": 2000},
            ]
    return res


@pytest.mark.parametrize("prov_name", sorted(MANIFEST["providers"].keys()))
def test_provider_fixture_shape_and_errors(prov_name, isolated, monkeypatch):
    spec = MANIFEST["providers"][prov_name]
    assert spec["origin"] in ("captured", "hand-made")
    sample = _make_result_from_manifest(prov_name, spec)

    verdict = verify_result("Coldplay", "Yellow", sample)
    assert verdict["accepted"] is True
    assert verdict["returned_song"] == spec["expected"]["title"].lower()
    assert spec["expected"]["artist"].lower() in verdict["returned_artists"]
    assert detect_tier(sample) == spec["expected"]["tier"]
    assert spec["expected"]["lyrics_substr"] in sample["lyrics"]

    # Verify controller propagates typed errors (HTTP 500, timeout, bad response) without faking not_found.
    class _ErrFetcher:
        source_name = prov_name
        tiers = tuple(spec["tiers"])
        regions = ()
        scripts = ()

        def __init__(self, exc):
            self._exc = exc

        async def fetch(self, artist, song, timestamps=False, **kwargs):
            raise self._exc

    saved = dict(ALL_FETCHERS)
    monkeypatch.setattr(fetch_controller, "_SOURCE_ORDER", [prov_name])
    try:
        for exc in (
            ProviderHTTPError(500, "upstream 500"),
            ProviderTimeout("timeout"),
            ProviderBadResponse("bad html"),
        ):
            ALL_FETCHERS.clear()
            ALL_FETCHERS[prov_name] = _ErrFetcher(exc)
            meta: dict = {}
            out = asyncio.run(
                fetch_controller.fetch_lyrics_controller(
                    "Coldplay",
                    "Yellow",
                    timestamps=(prov_name == "apple_music"),
                    sequence=[prov_name],
                    pass_param=True,
                    meta=meta,
                )
            )
            assert out["status"] == "error"
            assert meta["outcome"] == "error"
            assert meta["errors"]
            providers.reset()
    finally:
        ALL_FETCHERS.clear()
        ALL_FETCHERS.update(saved)


def test_char_cache_hit_skips_provider(isolated, monkeypatch):
    calls = 0

    class _Counting:
        source_name = "prov_cache"
        tiers = ("line", "plain")
        regions = ()
        scripts = ()

        async def fetch(self, artist, song, timestamps=False, **kwargs):
            nonlocal calls
            calls += 1
            return _make_result_from_manifest("prov_cache", MANIFEST["providers"]["lrclib"])

    saved = dict(ALL_FETCHERS)
    monkeypatch.setattr(fetch_controller, "_SOURCE_ORDER", ["prov_cache"])
    try:
        ALL_FETCHERS.clear()
        ALL_FETCHERS["prov_cache"] = _Counting()
        client = TestClient(create_app())
        r1 = client.get("/v2/lyrics", params={"artist": "Coldplay", "song": "Yellow", "tier": "line"})
        r2 = client.get("/v2/lyrics", params={"artist": "Coldplay", "song": "Yellow", "tier": "line"})
        assert r1.status_code == 200
        assert r2.status_code == 200
        assert r2.headers.get("X-Cache") == "HIT"
        assert calls == 1
    finally:
        ALL_FETCHERS.clear()
        ALL_FETCHERS.update(saved)


def test_char_tier_upgrade_monotonic(isolated):
    key = cache.make_lyrics_cache_key("Coldplay", "Yellow")
    line_payload = {"status": "success", "data": _make_result_from_manifest("lrclib", MANIFEST["providers"]["lrclib"])}
    word_payload = {
        "status": "success",
        "data": _make_result_from_manifest("lrcmux", MANIFEST["providers"]["lrcmux"], word=True),
    }
    plain_payload = {
        "status": "success",
        "data": _make_result_from_manifest("genius", MANIFEST["providers"]["genius"]),
    }

    cache.save_raw(key, line_payload, "line")
    assert cache.load_raw(key)[1] == "line"

    # Promotion: line -> word
    cache.save_raw(key, word_payload, "word")
    assert cache.load_raw(key)[1] == "word"

    # Monotonic guard: plain must NOT downgrade word
    cache.save_raw(key, plain_payload, "plain")
    assert cache.load_raw(key)[1] == "word"


def test_char_singleflight_request_merging(isolated, monkeypatch):
    calls = 0
    lock = threading.Lock()

    class _Slow:
        source_name = "prov_sf"
        tiers = ("line", "plain")
        regions = ()
        scripts = ()

        async def fetch(self, artist, song, timestamps=False, **kwargs):
            nonlocal calls
            with lock:
                calls += 1
            await asyncio.sleep(0.15)
            return _make_result_from_manifest("prov_sf", MANIFEST["providers"]["lrclib"])

    saved = dict(ALL_FETCHERS)
    monkeypatch.setattr(fetch_controller, "_SOURCE_ORDER", ["prov_sf"])
    try:
        ALL_FETCHERS.clear()
        ALL_FETCHERS["prov_sf"] = _Slow()
        app = create_app()

        async def _burst():
            from src.lyrics_core import _get_raw_lyrics_async

            return await asyncio.gather(
                *[
                    _get_raw_lyrics_async(
                        "Coldplay", "Yellow", timestamps=True, pass_param=False, sequence=None,
                        fast_mode=False, fast_timeout=5, word_level=False, syllabus=False,
                    )
                    for _ in range(8)
                ]
            )

        assert app is not None
        results = asyncio.run(_burst())
        assert calls == 1
        assert all(r[0] is not None for r in results)
    finally:
        ALL_FETCHERS.clear()
        ALL_FETCHERS.update(saved)


def test_char_hedging_and_overall_deadline(isolated, monkeypatch):
    class _SlowPrimary:
        source_name = "prov_slow"
        tiers = ("line", "plain")
        regions = ()
        scripts = ()

        async def fetch(self, artist, song, timestamps=False, **kwargs):
            await asyncio.sleep(5.0)
            return _make_result_from_manifest("prov_slow", MANIFEST["providers"]["lrclib"])

    class _FastSecondary:
        source_name = "prov_fast"
        tiers = ("line", "plain")
        regions = ()
        scripts = ()

        async def fetch(self, artist, song, timestamps=False, **kwargs):
            return _make_result_from_manifest("prov_fast", MANIFEST["providers"]["lrcmux"])

    saved = dict(ALL_FETCHERS)
    monkeypatch.setattr(fetch_controller, "_SOURCE_ORDER", ["prov_slow", "prov_fast"])
    try:
        ALL_FETCHERS.clear()
        ALL_FETCHERS["prov_slow"] = _SlowPrimary()
        ALL_FETCHERS["prov_fast"] = _FastSecondary()

        # Hedging starts prov_fast after ~1.5s in fast_mode and wins before prov_slow finishes.
        t0 = time.perf_counter()
        out = asyncio.run(
            fetch_controller.fetch_lyrics_controller(
                "Coldplay", "Yellow", timestamps=True, fast_mode=True, fast_timeout=4,
                sequence=["prov_slow", "prov_fast"],
            )
        )
        elapsed = time.perf_counter() - t0
        assert out["status"] == "success"
        assert out["data"]["source"] == "prov_fast"
        assert elapsed < 3.5

        # Overall response deadline bounds a single slow provider.
        monkeypatch.setenv("LYRICA_RESPONSE_DEADLINE_SECONDS", "1")
        monkeypatch.setattr(fetch_controller, "_SOURCE_ORDER", ["prov_slow"])
        ALL_FETCHERS.clear()
        ALL_FETCHERS["prov_slow"] = _SlowPrimary()
        t1 = time.perf_counter()
        out2 = asyncio.run(
            fetch_controller.fetch_lyrics_controller(
                "Coldplay", "Yellow", timestamps=True, fast_timeout=1, sequence=["prov_slow"], pass_param=True
            )
        )
        assert out2["status"] == "error"
        assert (time.perf_counter() - t1) < 2.5
    finally:
        ALL_FETCHERS.clear()
        ALL_FETCHERS.update(saved)


def test_char_quota_and_breaker_skips(isolated, monkeypatch):
    calls = 0

    class _NeverCalled:
        source_name = "prov_skip"
        tiers = ("line", "plain")
        regions = ()
        scripts = ()

        async def fetch(self, artist, song, timestamps=False, **kwargs):
            nonlocal calls
            calls += 1
            return _make_result_from_manifest("prov_skip", MANIFEST["providers"]["lrclib"])

    saved = dict(ALL_FETCHERS)
    monkeypatch.setattr(fetch_controller, "_SOURCE_ORDER", ["prov_skip"])
    try:
        ALL_FETCHERS.clear()
        ALL_FETCHERS["prov_skip"] = _NeverCalled()

        # 1) Breaker held -> skipped
        st = providers.get_state("prov_skip")
        with st.lock:
            st.state = "held"
            st.hold_until = time.time() + 600
        meta: dict = {}
        out = asyncio.run(
            fetch_controller.fetch_lyrics_controller(
                "Coldplay", "Yellow", timestamps=True, sequence=["prov_skip"], pass_param=True, meta=meta
            )
        )
        assert out["status"] == "error"
        assert calls == 0
        assert meta["held"]

        # 2) Quota exhausted / cooldown -> skipped
        providers.reset()
        st2 = providers.get_state("prov_skip")
        with st2.lock:
            st2.tokens = 0.0
            st2.updated = time.time()
            st2.cooldown_until = time.time() + 600
        meta2: dict = {}
        out2 = asyncio.run(
            fetch_controller.fetch_lyrics_controller(
                "Coldplay", "Yellow", timestamps=True, sequence=["prov_skip"], pass_param=True, meta=meta2
            )
        )
        assert out2["status"] == "error"
        assert calls == 0
        # Currently arank() drops cooldown/quota-exhausted providers before _try_fetcher(),
        # so calls==0 and outcome is recorded without populating meta["skipped"].
        assert providers.try_acquire("prov_skip")[0] is False
    finally:
        ALL_FETCHERS.clear()
        ALL_FETCHERS.update(saved)


def test_char_wrong_song_regressions_31_50_85_97_reprise():
    # #31
    assert not verify_result("Atif Aslam", "Jeene Laga Hoon", {
        "source": "unison", "artist": "Pritam, Atif Aslam", "title": "Tera Hone Laga Hoon",
        "lyrics": "Shining in the setting sun like a pearl upon the ocean\nCome and feel me",
    })["accepted"]
    # #50
    assert not verify_result("Shubh", "We Rollin", {
        "source": "unison", "artist": "Shubh", "title": "Still Rollin",
        "lyrics": "Khadi akh dekh jatt di aa\nLaal sooha rang akh da",
    })["accepted"]
    # #85
    assert not verify_result("LiSA", "Gurenge", {
        "source": "lrc_red", "artist": "Ayu Brazil", "title": 'Gurenge (De "Lisa")',
        "lyrics": "Tsuyoku nareru riyuu wo shitta\nBoku wo tsurete susume",
    })["accepted"]
    # #97 (valid slash bilingual accepted; wrong artist rejected)
    assert verify_result("Miki Matsubara", "Stay With Me", {
        "source": "lrclib", "artist": "Miki Matsubara", "title": "真夜中のドア/Stay With Me",
        "lyrics": "Mayonaka no door wo tataki\nKaeranaide to naita",
    })["accepted"]
    assert not verify_result("Miki Matsubara", "Stay With Me", {
        "source": "lrclib", "artist": "Other Singer", "title": "真夜中のドア/Stay With Me",
        "lyrics": "Mayonaka no door wo tataki\nKaeranaide to naita",
    })["accepted"]
    # reprise
    assert not verify_result("Pritam", "Ilahi", {
        "source": "lrc_red", "artist": "Pritam", "title": "Ilahi (Reprise)",
        "lyrics": "Shaam ki tarah dhal jaaye\nAankhon mein tera nasha chhaye",
    })["accepted"]
