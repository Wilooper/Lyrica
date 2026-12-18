"""
Test/test_limits_and_negative.py

Offline tests for:
  * per-provider rate caps (each provider keeps its own limit, with headroom)
  * the L2 disk layer of the negative cache
"""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from src.core import providers


class TestProviderCaps:
    def test_default_rpm_table(self):
        from src.core.providers import _DEFAULT_RPM
        assert _DEFAULT_RPM["apple_music"] == 20
        assert all(v == 15 for k, v in _DEFAULT_RPM.items() if k != "apple_music")

    def test_user_config_defaults(self):
        from src.user_config import UserConfig
        cfg = UserConfig()
        assert cfg.apple_music_rpm == 20
        for attr in ("genius_rpm", "lrclib_rpm", "netease_rpm", "megalobiz_rpm",
                     "musixmatch_rpm", "lrcmux_rpm"):
            assert getattr(cfg, attr) == 15

    def test_caps_are_per_provider_not_normalised(self, monkeypatch):
        monkeypatch.setenv("LYRICA_PROVIDER_LOWCAP_RPM", "15")
        monkeypatch.setenv("LYRICA_PROVIDER_HICAP_RPM", "30")
        providers.reset()

        def cap(name):
            return max(1, int(round(providers.get_state(name).capacity)))

        low, high = cap("lowcap"), cap("hicap")
        assert low == 13          # 15 * 0.85 rounded
        assert high == 26         # 30 * 0.85 rounded, NOT clamped to 13
        assert high > low

    def test_headroom_below_limit(self, monkeypatch):
        monkeypatch.setenv("LYRICA_PROVIDER_HEADROOM_RPM", "20")
        providers.reset()
        state = providers.get_state("headroom")
        assert state.capacity < 20  # safety factor leaves headroom

    def test_local_bucket_exhausts(self, monkeypatch):
        monkeypatch.setenv("LYRICA_PROVIDER_BUCKETTEST_RPM", "1")
        providers.reset()
        state = providers.get_state("buckettest")
        assert state.try_acquire()[0] is True
        allowed, reason = state.try_acquire()
        assert allowed is False and reason == "quota_exhausted"


class TestCachePromotion:
    def test_promotion_updates_l1_l2_and_overwrites_l3(self, tmp_path, monkeypatch):
        import json
        import src.cache as cache

        monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
        cache._MEMORY_CACHE.clear()
        key = "promo_key"
        line_doc = {"lyrics": "LINE", "timed_lyrics": [{"text": "LINE", "start_time": 0, "end_time": 1000}]}
        word_doc = {"lyrics": "WORD", "timed_lyrics": [{"text": "WORD", "start_time": 0, "end_time": 1000, "words": [{"text": "WORD", "start": 0, "end": 500}]}]}
        cache.save_raw(key, line_doc, "line")
        cache.save_raw(key, word_doc, "word")

        assert cache.load_raw(key)[1] == "word"
        disk = json.load(open(cache._get_cache_path(key)))
        assert disk.get("tier") == "word"
        assert disk.get("upgraded_from") == "line"

    def test_downgrade_never_replaces_richer(self, tmp_path, monkeypatch):
        import json
        import src.cache as cache

        monkeypatch.setattr(cache, "CACHE_DIR", str(tmp_path))
        cache._MEMORY_CACHE.clear()
        key = "promo_downgrade"
        word_doc = {"lyrics": "WORD", "timed_lyrics": [{"text": "WORD", "start_time": 0, "end_time": 1000, "words": [{"text": "WORD", "start": 0, "end": 500}]}]}
        line_doc = {"lyrics": "LINE", "timed_lyrics": [{"text": "LINE", "start_time": 0, "end_time": 1000}]}
        cache.save_raw(key, word_doc, "word")
        cache.save_raw(key, line_doc, "line")

        assert cache.load_raw(key)[1] == "word"
        assert json.load(open(cache._get_cache_path(key))).get("tier") == "word"

    def test_disk_l2_roundtrip(self, tmp_path, monkeypatch):
        import src.core.negative_cache as ncmod

        monkeypatch.setattr(ncmod, "_DISK_DIR", str(tmp_path))
        writer = ncmod._NegativeCache()
        writer.set("miss:key", "not_found", ttl=60)

        reader = ncmod._NegativeCache()  # empty memory -> must read from disk
        assert reader.get("miss:key") == "not_found"

        writer.clear()
        assert list(tmp_path.iterdir()) == []

    def test_expired_disk_entry_is_dropped(self, tmp_path, monkeypatch):
        import src.core.negative_cache as ncmod

        monkeypatch.setattr(ncmod, "_DISK_DIR", str(tmp_path))
        writer = ncmod._NegativeCache()
        writer.set("expired:key", "not_found", ttl=-1)  # already expired

        reader = ncmod._NegativeCache()
        assert reader.get("expired:key") is None


class TestProxyPolicy:
    def test_defaults(self, monkeypatch):
        monkeypatch.setenv("PROXY_URL", "http://p:1")
        monkeypatch.delenv("LYRICA_PROXY_SOURCES", raising=False)
        from src.core.proxy_policy import should_use_proxy, proxy_url_for
        assert should_use_proxy("qqmusic") is True
        assert should_use_proxy("kuwo") is True
        assert should_use_proxy("better_lyrics") is False
        assert should_use_proxy("unison") is False
        assert should_use_proxy("lrclib") is False
        assert should_use_proxy("lrcmux") is False
        assert proxy_url_for("qqmusic") == "http://p:1"
        assert proxy_url_for("unison") is None

    def test_override(self, monkeypatch):
        monkeypatch.setenv("PROXY_URL", "http://p:1")
        monkeypatch.setenv("LYRICA_PROXY_SOURCES", "better_lyrics,unison")
        from src.core.proxy_policy import should_use_proxy
        assert should_use_proxy("better_lyrics") is True
        assert should_use_proxy("unison") is True
        assert should_use_proxy("qqmusic") is False
