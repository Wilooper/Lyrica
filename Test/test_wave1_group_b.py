"""Wave 1 Group B tests: API, rate limiting, v1 compatibility, removed endpoints/params.

Offline only — no live network calls.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from src.api import deps
from src.asgi import app
from src.cache import clear_cache
from src.engines import trending_engine
from src.groq_key_manager import get_key_manager
from src.sources import ALL_FETCHERS
from src.translation_cache import clear_translation_cache


@pytest.fixture
def client(monkeypatch):
    async def fake_fetch(artist, song, timestamps=False, **kwargs):
        if song == "Missing":
            return None
        if song == "Positive":
            text = "love happy joy bright smile love love"
        elif song == "Negative":
            text = "hate pain tears broken sad hate hate"
        else:
            text = "Look at the stars\nLook how they shine for you"
        result = {
            "source": "lrclib",
            "artist": artist,
            "title": song,
            "lyrics": text,
            "hasTimestamps": bool(timestamps),
        }
        if timestamps:
            lines = text.split("\n")
            result["timed_lyrics"] = [
                {"id": f"lrc_{i}", "text": line, "start_time": i * 2000, "end_time": (i + 1) * 2000}
                for i, line in enumerate(lines)
            ]
        return result

    for fetcher in ALL_FETCHERS.values():
        monkeypatch.setattr(fetcher, "fetch", fake_fetch)

    clear_cache()
    clear_translation_cache()
    with deps._lock:
        deps._buckets.clear()
    yield TestClient(app)
    clear_cache()
    clear_translation_cache()
    with deps._lock:
        deps._buckets.clear()


# ── Issues 10 & 27: Trusted proxy headers & Redis shared rate limiting ───────


class TestTrustedProxyAndRedisRateLimit:
    def _req(self, headers=None, host="203.0.113.5"):
        return SimpleNamespace(headers=headers or {}, client=SimpleNamespace(host=host))

    def test_client_country_ignores_untrusted_peer(self):
        orig = deps._TRUSTED_PROXIES
        deps._TRUSTED_PROXIES = [ipaddress.ip_network("10.0.0.1/32")]
        try:
            assert deps.client_country(self._req({"cf-ipcountry": "JP"}, host="203.0.113.5")) == "US"
        finally:
            deps._TRUSTED_PROXIES = orig

    def test_client_country_trusts_known_proxy(self):
        orig = deps._TRUSTED_PROXIES
        deps._TRUSTED_PROXIES = [ipaddress.ip_network("10.0.0.1/32")]
        try:
            assert deps.client_country(self._req({"cf-ipcountry": "jp"}, host="10.0.0.1")) == "JP"
            assert deps.client_country(self._req({"cf-ipcountry": "123"}, host="10.0.0.1")) == "US"
        finally:
            deps._TRUSTED_PROXIES = orig

    def test_production_default_limit_is_60(self):
        assert deps._compute_default_limit("production") == 60
        assert deps._compute_default_limit("development") == 15

    def test_redis_rate_limiter_used_and_enforced(self, monkeypatch):
        counts: dict[str, int] = {}

        class FakePipe:
            def __init__(self):
                self._ops = []

            def incr(self, key):
                self._ops.append(("incr", key))
                return self

            def expire(self, key, ttl):
                self._ops.append(("expire", key, ttl))
                return self

            def execute(self):
                out = []
                for op in self._ops:
                    if op[0] == "incr":
                        counts[op[1]] = counts.get(op[1], 0) + 1
                        out.append(counts[op[1]])
                    else:
                        out.append(True)
                return out

        class FakeRedis:
            def pipeline(self):
                return FakePipe()

        monkeypatch.setattr(deps, "_ENABLED", True)
        monkeypatch.setattr(deps, "_LIMIT", 2)
        monkeypatch.setattr(deps, "_get_redis_client", lambda: FakeRedis())

        to_thread_calls = []
        orig_to_thread = asyncio.to_thread

        async def spy_to_thread(fn, *args, **kwargs):
            to_thread_calls.append(fn)
            return await orig_to_thread(fn, *args, **kwargs)

        monkeypatch.setattr(deps.asyncio, "to_thread", spy_to_thread)

        async def run():
            req = self._req(host="198.51.100.7")
            r1 = SimpleNamespace(headers={})
            r2 = SimpleNamespace(headers={})
            r3 = SimpleNamespace(headers={})
            await deps.rate_limit(req, r1)
            await deps.rate_limit(req, r2)
            assert r1.headers["X-RateLimit-Remaining"] == "1"
            assert r2.headers["X-RateLimit-Remaining"] == "0"
            with pytest.raises(HTTPException) as exc:
                await deps.rate_limit(req, r3)
            assert exc.value.status_code == 429
            assert "Retry-After" in exc.value.headers

        asyncio.run(run())
        assert len(to_thread_calls) == 3

    def test_redis_rate_limiter_fails_open_to_local(self, monkeypatch):
        class BrokenRedis:
            def pipeline(self):
                raise RuntimeError("redis down")

        monkeypatch.setattr(deps, "_ENABLED", True)
        monkeypatch.setattr(deps, "_LIMIT", 2)
        monkeypatch.setattr(deps, "_get_redis_client", lambda: BrokenRedis())
        with deps._lock:
            deps._buckets.clear()

        async def run():
            req = self._req(host="198.51.100.8")
            r1 = SimpleNamespace(headers={})
            r2 = SimpleNamespace(headers={})
            r3 = SimpleNamespace(headers={})
            await deps.rate_limit(req, r1)
            await deps.rate_limit(req, r2)
            with pytest.raises(HTTPException) as exc:
                await deps.rate_limit(req, r3)
            assert exc.value.status_code == 429

        asyncio.run(run())


# ── Issue 11: mood=true and metadata=true on /lyrics/ ────────────────────────


class TestMoodAndMetadata:
    def test_mood_true_neutral_shape_matches_fixture(self, client):
        resp = client.get("/lyrics/?artist=Coldplay&song=Yellow&mood=true")
        assert resp.status_code == 200
        body = resp.json()
        mood = body["mood_analysis"]
        assert "error" not in mood
        sentiment = mood["sentiment"]
        assert set(("polarity", "subjectivity", "mood")).issubset(sentiment.keys())
        assert sentiment["mood"] == "Neutral"
        top_words = mood["top_words"]
        assert isinstance(top_words, list)
        assert len(top_words) <= 5
        assert ["look", 2] in top_words
        assert ["stars", 1] in top_words

    def test_mood_true_positive(self, client):
        body = client.get("/lyrics/?artist=A&song=Positive&mood=true").json()
        sentiment = body["mood_analysis"]["sentiment"]
        assert sentiment["polarity"] > 0
        assert sentiment["mood"] == "Positive"

    def test_mood_true_negative(self, client):
        body = client.get("/lyrics/?artist=A&song=Negative&mood=true").json()
        sentiment = body["mood_analysis"]["sentiment"]
        assert sentiment["polarity"] < 0
        assert sentiment["mood"] == "Negative"

    def test_metadata_true_returns_formatted_metadata(self, client, monkeypatch):
        async def fake_meta(artist, song):
            return {
                "success": True,
                "metadata": {
                    "title": song,
                    "artist": artist,
                    "album": "Parachutes",
                    "duration_ms": 266000,
                },
                "sources": ["MusicBrainz"],
            }

        import src.metadata_extractor as me
        monkeypatch.setattr(me, "get_song_metadata_async", fake_meta)

        resp = client.get("/lyrics/?artist=Coldplay&song=Yellow&metadata=true")
        assert resp.status_code == 200
        body = resp.json()
        assert "metadata_error" not in body
        assert body["metadata"]["title"] == "Yellow"
        assert body["metadata"]["artist"] == "Coldplay"
        assert body["metadata"]["album"] == "Parachutes"

    def test_metadata_true_upstream_failure_sets_metadata_error(self, client, monkeypatch):
        async def fail_meta(artist, song):
            raise RuntimeError("upstream boom")

        import src.metadata_extractor as me
        monkeypatch.setattr(me, "get_song_metadata_async", fail_meta)

        resp = client.get("/lyrics/?artist=Coldplay&song=Yellow&metadata=true")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "success"
        assert body["data"]["lyrics"]
        assert "metadata_error" in body


# ── Issue 12: Removed endpoints & query params ──────────────────────────────


class TestRemovedEndpointsAndParams:
    @pytest.mark.parametrize("path", ["/suggestion", "/suggestion/"])
    def test_suggestion_returns_410_gone(self, client, path):
        resp = client.get(path)
        assert resp.status_code == 410
        assert "/suggestion" in resp.json()["error"]["message"]

    @pytest.mark.parametrize("path", ["/api/jiosaavn/search", "/api/jiosaavn/play"])
    def test_jiosaavn_returns_410_gone(self, client, path):
        resp = client.get(path)
        assert resp.status_code == 410

    def test_removed_key_query_param_rejected(self, client):
        resp = client.get("/lyrics/?artist=Coldplay&song=Yellow&key=secret123")
        assert resp.status_code == 400
        msg = resp.json()["error"]["message"]
        assert "Authorization: Bearer" in msg or "X-ADMIN-KEY" in msg

    def test_removed_proxy_query_param_rejected(self, client):
        resp = client.get("/lyrics/?artist=Coldplay&song=Yellow&proxy=http://127.0.0.1:8080")
        assert resp.status_code == 400
        msg = resp.json()["error"]["message"]
        assert "PROXY_URL" in msg

    @pytest.mark.parametrize("seq", ["4", "5", "6", "netease", "megalobiz", "musixmatch", "2,4"])
    def test_removed_sequence_ids_rejected(self, client, seq):
        resp = client.get(f"/lyrics/?artist=Coldplay&song=Yellow&sequence={seq}")
        assert resp.status_code == 400
        msg = resp.json()["error"]["message"].lower()
        assert "removed" in msg or "no longer exist" in msg


# ── Translation caching & analytics on /lyrics/ ─────────────────────────────


class TestLegacyTranslationCacheAndAnalytics:
    def test_translation_cache_hit_and_miss(self, client, monkeypatch):
        km = get_key_manager()
        monkeypatch.setattr(type(km), "has_keys", property(lambda self: True))

        calls = 0

        async def fake_process(lines, language, translate=False, romanize=False):
            nonlocal calls
            calls += 1
            return {
                "translated": [f"ES:{line}" for line in lines] if translate else None,
                "romanized": None,
                "metadata": {"target_language": language, "processed_by": "mock", "cached_from": "fresh"},
            }

        import src.groq_processor as gp
        monkeypatch.setattr(gp, "process_lyrics", fake_process)

        r1 = client.get("/lyrics/?artist=Coldplay&song=Yellow&translate=true&language=es").json()
        assert r1["data"]["translated_lyrics"].startswith("ES:Look at the stars")
        assert calls == 1

        r2 = client.get("/lyrics/?artist=Coldplay&song=Yellow&translate=true&language=es").json()
        assert r2["data"]["translated_lyrics"].startswith("ES:Look at the stars")
        assert r2["data"]["translation_metadata"]["cached_from"] == "cache"
        assert calls == 1

    def test_translation_empty_result_not_cached(self, client, monkeypatch):
        km = get_key_manager()
        monkeypatch.setattr(type(km), "has_keys", property(lambda self: True))

        async def empty_process(lines, language, translate=False, romanize=False):
            return {
                "translated": [],
                "romanized": None,
                "metadata": {"target_language": language, "processed_by": "mock"},
            }

        import src.groq_processor as gp
        import src.api.legacy as legacy_mod
        monkeypatch.setattr(gp, "process_lyrics", empty_process)
        save_mock = MagicMock()
        monkeypatch.setattr(legacy_mod, "save_translation_cache", save_mock)

        resp = client.get("/lyrics/?artist=Coldplay&song=Yellow&translate=true&language=es")
        assert resp.status_code == 200
        save_mock.assert_not_called()

    def test_legacy_lyrics_records_user_query(self, client, monkeypatch):
        record_mock = MagicMock()
        monkeypatch.setattr(trending_engine, "record_user_query", record_mock)

        resp = client.get(
            "/lyrics/?artist=Coldplay&song=Yellow",
            headers={"CF-IPCountry": "DE"},
        )
        assert resp.status_code == 200
        record_mock.assert_called_once()
        _uid, query, country = record_mock.call_args[0]
        assert query == "Coldplay - Yellow"
        # Untrusted TestClient peer must not have CF-IPCountry trusted.
        assert country == "US"
