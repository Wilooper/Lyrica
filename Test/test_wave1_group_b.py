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
        monkeypatch.setattr(deps, "_USE_REDIS_RATELIMIT", True)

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


# ── Issue 12: Removed endpoints & query params ──────────────────────────────


class TestRemovedEndpointsAndParams:
    @pytest.mark.parametrize("path", ["/suggestion", "/suggestion/"])
    def test_suggestion_returns_404(self, client, path):
        resp = client.get(path)
        assert resp.status_code == 404

    @pytest.mark.parametrize("path", ["/api/jiosaavn/search", "/api/jiosaavn/play"])
    def test_jiosaavn_returns_410_gone(self, client, path):
        resp = client.get(path)
        assert resp.status_code == 410

    def test_removed_key_query_param_rejected(self, client):
        resp = client.get("/lyrics?artist=Coldplay&song=Yellow&key=secret123")
        assert resp.status_code == 400
        msg = resp.json()["error"]["message"]
        assert "Authorization: Bearer" in msg or "X-ADMIN-KEY" in msg

    def test_removed_proxy_query_param_rejected(self, client):
        resp = client.get("/lyrics?artist=Coldplay&song=Yellow&proxy=http://127.0.0.1:8080")
        assert resp.status_code == 400
        msg = resp.json()["error"]["message"]
        assert "PROXY_URL" in msg

    def test_lyrics_records_user_query(self, client, monkeypatch):
        record_mock = MagicMock()
        monkeypatch.setattr(trending_engine, "record_user_query", record_mock)

        resp = client.get(
            "/lyrics?artist=Coldplay&song=Yellow",
            headers={"CF-IPCountry": "DE"},
        )
        assert resp.status_code == 200
        record_mock.assert_called_once()
        _uid, query, country = record_mock.call_args[0]
        assert query == "Coldplay - Yellow"
        # Untrusted TestClient peer must not have CF-IPCountry trusted.
        assert country == "US"
