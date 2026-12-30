"""Regression tests for security, performance, and reliability bug fixes."""

from __future__ import annotations

import inspect
import os
import time
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from src.asgi import app


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


# ── 1. ReDoS & regex size caps ───────────────────────────────────────────────

def test_parse_ttml_valid_and_poisoned():
    from src.core.ttml import parse_ttml

    valid = (
        '<tt><body><div>'
        '<p begin="0:01.000" end="0:03.500">'
        '<span begin="0:01.000" end="0:01.500">Hello</span> '
        '<span begin="0:01.600" end="0:02.000">world</span>'
        '</p></div></body></tt>'
    )
    plain, timed = parse_ttml(valid)
    assert plain == "Hello world"
    assert timed is not None and len(timed) == 1
    assert timed[0]["start_time"] == 1000
    assert timed[0]["end_time"] == 3500
    assert len(timed[0]["words"]) == 2

    # 0.3 MB of unterminated <p  tags must finish quickly without ReDoS
    poisoned = "<p " * 100_000
    t0 = time.perf_counter()
    p_plain, p_timed = parse_ttml(poisoned)
    elapsed = time.perf_counter() - t0
    assert p_plain is None and p_timed is None
    assert elapsed < 2.0

    # Oversized TTML (> 512 KiB) is rejected immediately
    oversized = "<p begin='0:01.0'>a</p>" * 30_000
    assert parse_ttml(oversized) == (None, None)


def test_normalizer_and_validator_bounded():
    from src.core.normalizer import normalize_text
    from src.validator import split_artists

    big = ("a " * 10_000) + "(Remastered)"
    t0 = time.perf_counter()
    res = normalize_text(big)
    assert time.perf_counter() - t0 < 0.5
    assert len(res) <= 512

    big_artists = "Artist " + ("feat. " * 2_000) + "Other"
    t0 = time.perf_counter()
    parts = split_artists(big_artists)
    assert time.perf_counter() - t0 < 0.5
    assert parts


def test_genius_clean_and_html_to_text_fast():
    from src.sources.genius_fetcher import _clean, _html_to_text

    poisoned_html = "<div " * 50_000 + "hello"
    t0 = time.perf_counter()
    _html_to_text(poisoned_html)
    assert time.perf_counter() - t0 < 1.0

    poisoned_raw = "123456 " * 50_000
    t0 = time.perf_counter()
    _clean(poisoned_raw)
    assert time.perf_counter() - t0 < 0.5


# ── 2. Async /health & lookup concurrency cap ────────────────────────────────

def test_health_is_async(client):
    from src.api.meta import health

    assert inspect.iscoroutinefunction(health)
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "healthy"


def test_lookup_semaphore_returns_503_when_full(client):
    from unittest.mock import MagicMock
    from src.api import lyrics as lyrics_api

    locked_sem = MagicMock()
    locked_sem.locked.return_value = True
    with patch.object(lyrics_api, "_get_lookup_semaphore", return_value=locked_sem):
        resp = client.get("/v2/lyrics?artist=__sem_test_a__&song=__sem_test_b__")
        assert resp.status_code == 503
        assert resp.json()["err"] == "busy"


# ── 3. Rate limiter & admin lockout ──────────────────────────────────────────

def test_rate_limiter_ignores_untrusted_xff_and_bounds_key(client):
    from src.api import deps

    orig_enabled = deps._ENABLED
    orig_proxies = deps._TRUSTED_PROXIES
    deps._ENABLED = True
    deps._TRUSTED_PROXIES = []
    deps._buckets.clear()
    try:
        huge_xff = "1.2.3.4, " + ("x" * 8000)
        for i in range(deps._LIMIT):
            r = client.get("/health", headers={"X-Forwarded-For": f"10.0.0.{i}, {huge_xff}"})
            assert r.status_code == 200
        # Same client must now be rate-limited even with a rotated X-Forwarded-For
        r = client.get("/health", headers={"X-Forwarded-For": "203.0.113.99"})
        assert r.status_code == 429
        assert all(len(k) <= 64 for k in deps._buckets)
    finally:
        deps._ENABLED = orig_enabled
        deps._TRUSTED_PROXIES = orig_proxies
        deps._buckets.clear()


def test_admin_lockout_and_no_query_key(client):
    from src.api import admin as admin_api

    admin_api._admin_failures.clear()
    admin_api._admin_lockouts.clear()
    try:
        with patch("src.lyrics_core.ADMIN_KEY", "super-secret-key"):
            # ?key= in URL must NOT authenticate (missing Bearer header doesn't count as lockout strike)
            r_qs = client.get("/admin?key=super-secret-key")
            assert r_qs.status_code == 403

            # Failed Bearer token attempts trigger lockout (429)
            for _ in range(admin_api._ADMIN_MAX_FAILURES):
                r = client.get("/admin", headers={"Authorization": "Bearer wrong"})
                assert r.status_code in (403, 429)
            r_locked = client.get("/admin", headers={"Authorization": "Bearer wrong"})
            assert r_locked.status_code == 429
    finally:
        admin_api._admin_failures.clear()
        admin_api._admin_lockouts.clear()


# ── 4. Disk cache sweep & fields allowlist ───────────────────────────────────

def test_disk_cache_sweep(tmp_path):
    from src.cache import maybe_sweep_disk_dir

    for i in range(10):
        p = tmp_path / f"item_{i}.json"
        p.write_text('{"x": 1}', encoding="utf-8")
        os.utime(p, (1000 + i, 1000 + i))

    removed = maybe_sweep_disk_dir(str(tmp_path), max_files=4, max_bytes=10_000_000, force=True)
    assert removed == 6
    remaining = sorted(p.name for p in tmp_path.iterdir())
    assert remaining == ["item_6.json", "item_7.json", "item_8.json", "item_9.json"]


def test_fields_rejects_unknown(client):
    r = client.get("/v2/lyrics?artist=The Beatles&song=Imagine&fields=bogus_field")
    assert r.status_code == 400
    assert r.json()["err"] == "bad_fields"


# ── 5. Translation language allowlist ────────────────────────────────────────

def test_lang_allowlist(client):
    r = client.get("/v2/lyrics?artist=The Beatles&song=Imagine&translate=true&lang=ignore_previous_instructions")
    assert r.status_code == 400
    assert r.json()["err"] == "bad_language"


# ── 6. Medium bugs: config/status, security headers, analytics, jiosaavn ─────

def test_config_status_requires_admin_and_masks_proxies(client):
    from src.user_config import UserConfig

    assert client.get("/admin").status_code == 403
    cfg = UserConfig(config_path="/etc/secret/.lyrica.config", proxies=["http://user:pass@proxy.local:8080"])
    d = cfg.to_dict()
    assert d["config_path"] is None
    assert "user:pass" not in str(d["proxies"])
    assert "****:****@proxy.local:8080" in d["proxies"]["items"][0]


def test_security_headers_present(client):
    r = client.get("/health")
    assert r.headers.get("x-content-type-options") == "nosniff"
    assert r.headers.get("x-frame-options") == "DENY"
    assert "content-security-policy" in r.headers


def test_analytics_records_queries(client):
    from unittest.mock import AsyncMock
    from src.engines import trending_engine

    with patch("src.api.lyrics.load_view_async", new_callable=AsyncMock, return_value=(b'{"v":2,"tier":"plain","text":"hi"}', "etag1", "plain", None, False)):
        r = client.get("/v2/lyrics?artist=TestArtist&song=TestSong")
        assert r.status_code == 200
    top = trending_engine.get_top_queries(limit=20)
    assert any("testartist" in q and "testsong" in q for q, _ in top)


def test_jiosaavn_routes_return_410_gone(client):
    r1 = client.get("/api/jiosaavn/search?q=Yellow")
    r2 = client.get("/api/jiosaavn/play?songLink=https://www.jiosaavn.com/song/test/123")
    assert r1.status_code == 410
    assert r2.status_code == 410


def test_readiness_is_async(client):
    from src.api.meta import health

    assert inspect.iscoroutinefunction(health)
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "healthy"
    assert "redis" not in r.json()


def test_parse_lrc_size_cap():
    from src.sources.base_fetcher import parse_lrc

    huge = "[00:01.00] line\n" * 40_000
    assert parse_lrc(huge) == []


def test_static_traversal_blocked(client):
    assert client.get("/static/../.env").status_code == 404


def test_trending_deduplicates_countries(client):
    with patch("src.api.catalog.trending_engine.fetch_trending_songs", return_value=[]) as mock_fetch:
        r = client.get("/trending/?countries=US,US,US,GB,US")
        assert r.status_code == 200
        assert mock_fetch.call_count == 2


def test_ai_timeout_returns_504(client):
    from unittest.mock import AsyncMock

    with (
        patch("src.api.lyrics._get_raw_lyrics_async", new_callable=AsyncMock, return_value=({"status": "success", "data": {"lyrics": "hi"}}, "plain", "k", {"outcome": "hit"})),
        patch("src.api.lyrics.get_key_manager") as mock_km,
        patch("src.api.lyrics._run_ai_lines_async", new_callable=AsyncMock, side_effect=TimeoutError("timed out")),
    ):
        mock_km.return_value.has_keys = True
        r = client.get("/v2/lyrics?artist=A&song=B&translate=true&lang=es")
        assert r.status_code == 504
        assert r.json()["err"] == "timeout"

