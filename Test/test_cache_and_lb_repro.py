"""Tests for cache key redesign, CAS promotion, SWRR load balancer, and health state machine."""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient


def test_a1_raw_and_view_keys_ignore_sequence_and_duration():
    from src.cache import make_lyrics_cache_key, make_view_cache_key

    k_plain = make_lyrics_cache_key("Coldplay", "Yellow")
    k_seq = make_lyrics_cache_key("Coldplay", "Yellow", sequence="2,7")
    k_dur = make_lyrics_cache_key("Coldplay", "Yellow", duration_ms=186_000)
    k_pass = make_lyrics_cache_key("Coldplay", "Yellow", sequence="lrclib", pass_param=True)
    assert k_plain == k_seq == k_dur == k_pass

    v_plain = make_view_cache_key("Coldplay", "Yellow", timestamps=True)
    v_seq = make_view_cache_key("Coldplay", "Yellow", timestamps=True, sequence="lrclib,lrcmux")
    v_dur = make_view_cache_key("Coldplay", "Yellow", timestamps=True, duration_ms=186_000)
    assert v_plain == v_seq == v_dur


def test_a1_same_song_different_sequence_and_duration_makes_zero_extra_calls(tmp_path, monkeypatch):
    from src import cache
    from src.asgi import app

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    cache._MEMORY_CACHE.clear()

    calls = 0
    fake_res = {
        "status": "success",
        "data": {
            "source": "lrclib",
            "artist": "Coldplay",
            "title": "Yellow",
            "duration": 186,
            "lyrics": "Look at the stars",
            "hasTimestamps": True,
            "timed_lyrics": [{"id": "lrc_0", "text": "Look at the stars", "start_time": 1000, "end_time": 3000}],
        },
    }

    async def fake_ctrl(*args, **kwargs):
        nonlocal calls
        calls += 1
        if kwargs.get("meta") is not None:
            kwargs["meta"]["outcome"] = "success"
            kwargs["meta"]["confidence"] = 0.95
        return fake_res

    with patch("src.lyrics_core.fetch_lyrics_controller", side_effect=fake_ctrl), TestClient(app) as client:
        r1 = client.get("/v2/lyrics?artist=Coldplay&song=Yellow&tier=line")
        r2 = client.get("/v2/lyrics?artist=Coldplay&song=Yellow&sequence=2,7&tier=line")
        r3 = client.get("/v2/lyrics?artist=Coldplay&song=Yellow&sequence=lrclib,lrcmux&tier=line")
        r4 = client.get("/v2/lyrics?artist=Coldplay&song=Yellow&sequence=lrcmux,lrclib&tier=line")
        r5 = client.get("/v2/lyrics?artist=Coldplay&song=Yellow&duration=186&tier=line")

        assert all(r.status_code == 200 for r in (r1, r2, r3, r4, r5))
        assert r1.headers.get("X-Cache-Tier") == "line"
        assert calls == 1


def test_a2_redis_richer_wins_over_stale_disk_on_l1_clear(tmp_path, monkeypatch):
    from src import cache

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    key = "a2testkey"

    line_rec = {
        "result": {"status": "success", "data": {"lyrics": "a", "timed_lyrics": [{"text": "a", "start_time": 0, "end_time": 1000}]}},
        "tier": "line",
        "tier_rank": 1,
    }
    word_rec = {
        "result": {"status": "success", "data": {"lyrics": "a", "timed_lyrics": [{"text": "a", "start_time": 0, "end_time": 1000, "words": [{"text": "a", "start": 0, "end": 500}]}]}},
        "tier": "word",
        "tier_rank": 2,
    }

    cache._atomic_write(cache._get_cache_path(key), cache._json_dumps({**line_rec, "expiry": 9999999999}))

    fake_redis = MagicMock()
    fake_redis.get.return_value = cache._json_dumps({**word_rec, "expiry": 9999999999})
    fake_redis.pipeline.side_effect = None
    monkeypatch.setattr(cache, "get_redis_client", lambda: fake_redis)
    cache._MEMORY_CACHE.clear()

    loaded = cache.load_raw(key, min_tier="word")
    assert loaded is not None
    assert loaded[1] == "word"


def test_a2_concurrent_upgrades_keep_richer(tmp_path, monkeypatch):
    from src import cache

    monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
    monkeypatch.setattr(cache, "get_redis_client", lambda: None)
    cache._MEMORY_CACHE.clear()
    key = "concurrent_upgrade_key"

    line_doc = {"status": "success", "data": {"lyrics": "a", "timed_lyrics": [{"text": "a", "start_time": 0, "end_time": 1000}]}}
    word_doc = {"status": "success", "data": {"lyrics": "a", "timed_lyrics": [{"text": "a", "start_time": 0, "end_time": 1000, "words": [{"text": "a", "start": 0, "end": 500}]}]}}

    def write_line():
        cache.save_raw(key, line_doc, "line")

    def write_word():
        cache.save_raw(key, word_doc, "word")

    t1 = threading.Thread(target=write_word)
    t2 = threading.Thread(target=write_line)
    t1.start()
    t2.start()
    t1.join()
    t2.join()

    assert cache.load_raw(key)[1] == "word"
    disk = json.loads(open(cache._get_cache_path(key)).read())
    assert disk["tier"] == "word"


def test_a4_typed_provider_errors_exist_and_unison_raises():
    from src.sources import base_fetcher
    from src.sources.unison_fetcher import UnisonFetcher

    for name in (
        "ProviderError",
        "ProviderTimeout",
        "ProviderConnectError",
        "ProviderHTTPError",
        "ProviderRateLimited",
        "ProviderAuthError",
        "ProviderBadResponse",
    ):
        assert hasattr(base_fetcher, name), f"Missing {name} in base_fetcher"

    fetcher = UnisonFetcher()
    with patch.object(fetcher, "http_get", new=AsyncMock(side_effect=base_fetcher.ProviderHTTPError(500))):
        with pytest.raises(base_fetcher.ProviderError):
            asyncio.run(fetcher.fetch("Coldplay", "Yellow"))


def test_a5_unison_pinned_id_and_capabilities_fields():
    from src.fetch_controller import _SOURCE_BY_ID, _SOURCE_PRIORITY
    from src.sources import ALL_FETCHERS
    from src.api.meta import provider_details

    assert _SOURCE_BY_ID.get(21) == "unison"
    assert "unison" in _SOURCE_PRIORITY
    assert set(ALL_FETCHERS.keys()).issubset(set(_SOURCE_BY_ID.values()))

    details = provider_details()
    assert "unison" in details
    for field in ("id", "name", "tiers", "code", "priority", "status", "enabled"):
        assert field in details["unison"]


def test_c1_swrr_distribution_headroom_and_latency():
    from src.core import providers

    providers.reset()
    try:
        names = ["p_a", "p_b", "p_c"]
        # Equal providers: 3 requests -> 1 each
        picks = [providers.rank("word", names)[0] for _ in range(3)]
        assert sorted(picks) == ["p_a", "p_b", "p_c"]

        # Provider at 10% headroom receives clearly fewer
        st_low = providers.get_state("p_a")
        with st_low.lock:
            st_low.tokens = st_low.capacity * 0.10
        picks_hr = [providers.rank("word", names)[0] for _ in range(30)]
        assert picks_hr.count("p_a") < picks_hr.count("p_b")

        # Slow provider receives fewer, and fewer still at peak
        providers.reset()
        for _ in range(5):
            providers.get_state("p_a").record_outcome("ok", 2.0)
            providers.get_state("p_b").record_outcome("ok", 0.2)
            providers.get_state("p_c").record_outcome("ok", 0.2)
        picks_lat = [providers.rank("word", names)[0] for _ in range(30)]
        assert picks_lat.count("p_a") < picks_lat.count("p_b")
    finally:
        providers.reset()


def test_c2_health_state_machine_suspect_hold_disable_and_404(caplog):
    from src.core import providers

    providers.reset()
    try:
        st = providers.get_state("test_prov")
        # Single error never degrades or holds; repeated failures degrade.
        st.record_outcome("fail", 0.1, error="timeout")
        assert st.state == "healthy"
        st.record_outcome("fail", 0.1, error="timeout")
        assert st.state == "healthy"
        st.record_outcome("fail", 0.1, error="timeout")
        assert st.state == "degraded"
        st.record_outcome("gone", 0.1, status=404)
        assert st.state != "held"

        # 10 errors in a row -> suspect -> 10 probe failures -> held
        with patch("src.core.providers._run_canary_once", return_value=False), patch("time.sleep"):
            for _ in range(10):
                st.record_outcome("fail", 0.1, error="conn err")
            # Wait briefly for background suspect probe thread
            deadline = time.time() + 3.0
            while st.state == "suspect" and time.time() < deadline:
                time.sleep(0.02)
            assert st.state == "held"
            assert providers.try_acquire("test_prov") == (False, "held")
            assert "test_prov" not in providers.rank("line", ["test_prov"])

        # Hold expiry -> probing -> probe ok -> healthy
        with st.lock:
            st.hold_until = time.time() - 1.0
        assert providers.try_acquire("test_prov", allow_probing=True)[0] is True
        st.record_outcome("ok", 0.1, from_probe=True)
        assert st.state == "healthy"

        # 5 failed probe cycles -> disabled + ERROR log
        with caplog.at_level(logging.ERROR):
            for _ in range(5):
                with st.lock:
                    st.state = "probing"
                    st.hold_seconds = 10
                st.record_outcome("fail", 0.1, error="dead", from_probe=True)
        assert st.state == "disabled"
        assert any("DISABLED" in r.message for r in caplog.records)
    finally:
        providers.reset()


def test_a6_clear_cache_preserves_provider_keys(monkeypatch):
    from src import cache

    deleted = []
    fake_redis = MagicMock()
    fake_redis.scan_iter.side_effect = lambda match, count=500: (
        ["lyrica:lyrics:abc"] if "lyrics" in match else []
    )
    fake_redis.delete.side_effect = lambda *keys: deleted.extend(keys) or len(keys)
    monkeypatch.setattr(cache, "get_redis_client", lambda: fake_redis)

    cache.clear_cache()
    assert "lyrica:lyrics:abc" in deleted
    assert not any(k.startswith("lyrica:prov:") for k in deleted)


def test_proxy_wiring_respects_policy_and_quarantines(monkeypatch):
    from src.proxy_manager import ProxyManager
    from src.sources.base_fetcher import BaseFetcher, get_http_client

    mgr = ProxyManager()
    assert mgr.add("http://user:pass@proxy1.local:8080")
    assert mgr.add("http://user:pass@proxy2.local:8080")
    monkeypatch.setattr("src.proxy_manager.get_proxy_manager", lambda: mgr)

    class _Exempt(BaseFetcher):
        source_name = "lrclib"

    class _Blocking(BaseFetcher):
        source_name = "qqmusic"

    assert _Exempt()._pick_proxy() is None
    picked = _Blocking()._pick_proxy()
    assert picked in ("http://user:pass@proxy1.local:8080", "http://user:pass@proxy2.local:8080")

    # Exponential backoff on failure and reset on success
    mgr.mark_failure("http://user:pass@proxy1.local:8080")
    assert mgr.list_masked()[0]["available"] is False
    mgr.mark_success("http://user:pass@proxy1.local:8080")
    assert mgr.list_masked()[0]["available"] is True

    # Separate pooled AsyncClients per proxy on the same loop, and failure failover
    async def _run():
        c_direct = get_http_client()
        c_p1 = get_http_client("http://user:pass@proxy1.local:8080")
        assert c_direct is not c_p1

        f = _Blocking()
        fake_client = MagicMock()
        fake_client.request = AsyncMock(side_effect=[
            httpx.ConnectError("proxy1 down"),
            httpx.Response(200, json={"ok": True}, request=httpx.Request("GET", "https://example.com")),
        ])
        with patch("src.sources.base_fetcher.get_http_client", return_value=fake_client):
            resp = await f.http_get("https://example.com")
            assert resp.status_code == 200
            assert fake_client.request.call_count == 2

    asyncio.run(_run())

