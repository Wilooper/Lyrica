"""Regression tests for Phase 4 swarm fixes."""

from __future__ import annotations

import asyncio
import io
import json
import tarfile
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from src import cache, cli, trending_analytics
from src.asgi import create_app
from src.core import profiles, providers
from src.core.tiers import detect_tier
from src.sources.base_fetcher import ProviderBadResponse
from src.sources.genius_fetcher import GeniusFetcher
from src.sources.kugou_fetcher import _decrypt_krc, _parse_krc
from src.validator import split_artists


def test_allow_lower_false_not_poisoned_by_cached_allow_lower_true():
    """A cached line-tier view from allow_lower=true must not satisfy word+allow_lower=false."""
    cache.clear_cache()
    app = create_app()
    client = TestClient(app)

    fake_raw = {
        "status": "success",
        "data": {
            "artist": "SwarmArtist2",
            "title": "SwarmSong2",
            "lyrics": "[00:01.00] Hello world\n[00:03.00] Second line",
            "plainLyrics": "Hello world\nSecond line",
            "syncedLyrics": "[00:01.00] Hello world\n[00:03.00] Second line",
            "source": "lrclib",
            "duration": 180,
            "durationMs": 180000,
            "hasTimestamps": True,
            "timed_lyrics": [
                {"text": "Hello world", "start_time": 1000, "end_time": 2000},
                {"text": "Second line", "start_time": 3000, "end_time": 4000},
            ],
        },
    }
    raw_tuple = (fake_raw, "line", "raw:swarm_allow_lower_2", {"tier_achieved": "line"})

    with patch("src.api.lyrics._get_raw_lyrics_async", new=AsyncMock(return_value=raw_tuple)):
        r1 = client.get(
            "/v2/lyrics",
            params={"artist": "SwarmArtist2", "song": "SwarmSong2", "tier": "word", "allow_lower": "true"},
        )
        assert r1.status_code == 200
        assert r1.json()["tier"] == "line"

        r2 = client.get(
            "/v2/lyrics",
            params={"artist": "SwarmArtist2", "song": "SwarmSong2", "tier": "word", "allow_lower": "false"},
        )
        assert r2.status_code == 404
        assert r2.json()["err"] == "tier_unavailable"
        assert r2.json()["tier"] == "line"


def test_split_artists_word_boundaries():
    """Names containing 'and', 'with', 'ft.' as substrings must not be split."""
    assert split_artists("Anderson .Paak") == ["anderson paak"]
    assert split_artists("Brandi Carlile") == ["brandi carlile"]
    assert split_artists("Miranda Lambert") == ["miranda lambert"]
    assert split_artists("The Band") == ["the band"]
    assert split_artists("Adele & Drake") == ["adele", "drake"]
    assert split_artists("Post Malone feat. 21 Savage") == ["post malone", "21 savage"]


def test_detect_tier_empty_words_and_line2_syllables():
    """Empty words: [] is not word-tier; syllables on line 2+ still yield syllable-tier."""
    empty_words = {
        "data": {
            "timed_lyrics": [
                {"text": "Hello", "start_time": 1000, "end_time": 2000, "words": []},
                {"text": "World", "start_time": 2000, "end_time": 3000, "words": []},
            ],
        }
    }
    assert detect_tier(empty_words) == "line"

    line2_syllables = {
        "data": {
            "timed_lyrics": [
                {"text": "Hello", "start_time": 1000, "end_time": 2000, "words": [{"text": "Hello", "start": 1000, "end": 1500}]},
                {
                    "text": "World",
                    "start_time": 2000,
                    "end_time": 3000,
                    "words": [
                        {
                            "text": "World",
                            "start": 2000,
                            "end": 2500,
                            "syllables": [{"text": "Wor", "start": 2000, "end": 2250}],
                        }
                    ],
                },
            ],
        }
    }
    assert detect_tier(line2_syllables) == "syllable"


def test_get_top_queries_preserves_country_with_days():
    """Country filter must remain applied when days window is also specified."""
    engine = trending_analytics.TrendingAnalyticsEngine()
    engine.record_user_query("u1", "US Song", country="US")
    engine.record_user_query("u2", "GB Song", country="GB")

    us_top = engine.get_top_queries(limit=10, country="US", days=7)
    queries = [q for q, _ in us_top]
    assert "us song" in queries
    assert "gb song" not in queries


def test_kugou_preserves_repeated_chorus_and_rejects_bad_krc():
    """KRC parser must retain repeated chorus lines; bad payloads raise ProviderBadResponse."""
    krc = (
        "[0,1000]<0,500,0>Chorus line\n"
        "[1000,1000]<0,500,0>Verse line\n"
        "[2000,1000]<0,500,0>Chorus line\n"
    )
    plain, timed = _parse_krc(krc)
    assert plain == "Chorus line\nVerse line\nChorus line"
    assert timed is not None and len(timed) == 3

    with pytest.raises(ProviderBadResponse):
        _decrypt_krc("!!!not-valid-base64-krc!!!")


def test_genius_no_token_does_not_raise_unbound_headers_api(monkeypatch):
    """When GENIUS_TOKEN is unset and scraping fails with song_id, no UnboundLocalError occurs."""
    import src.sources.genius_fetcher as gf

    monkeypatch.setattr(gf, "GENIUS_TOKEN", "")
    fetcher = GeniusFetcher()
    fake_hit = {
        "id": 12345,
        "url": "https://genius.com/test-song-lyrics",
        "title": "Test Song",
        "primary_artist": {"name": "Test Artist"},
    }
    monkeypatch.setattr(fetcher, "_public_search", AsyncMock(return_value=[fake_hit]))
    monkeypatch.setattr(fetcher, "_find_best_match", lambda hits, a, s: fake_hit)
    monkeypatch.setattr(fetcher, "_scrape_lyrics_page", AsyncMock(return_value=None))

    result = asyncio.run(fetcher.fetch("Test Artist", "Test Song"))
    assert result is None


def test_providers_redact_url_auth_variants():
    """providers.redact() must scrub socks5h://, redis://:pass@, and token-only URLs."""
    assert "secret" not in providers.redact("socks5h://user:secret@proxy.example:1080")
    assert "secret" not in providers.redact("redis://:secret@redis.internal:6379/0")
    assert "mytoken" not in providers.redact("https://mytoken@api.example.com/v1")
    assert "pass123" not in providers.redact("http://admin:pass123@10.0.0.1:8080")
    assert providers.redact("https://example.com/public") == "https://example.com/public"


def test_resolve_profile_512mb_is_low(monkeypatch):
    """Containers with exactly 512 MB cgroup limit must resolve to the 'low' profile."""
    monkeypatch.delenv("LYRICA_PROFILE", raising=False)
    monkeypatch.delenv("WEB_CONCURRENCY", raising=False)
    monkeypatch.setattr(profiles, "_detect_cgroup_memory_mb", lambda: 512)

    prof = profiles.resolve_profile()
    assert prof.name == "low"
    assert prof.workers == 1


def test_cache_stats_redacts_redis_error(monkeypatch):
    """cache_stats() must not leak raw Redis exception strings."""
    bad_redis = MagicMock()
    bad_redis.dbsize.side_effect = ConnectionError("redis://:s3cr3t@internal-host:6379 refused")
    monkeypatch.setattr(cache, "get_redis_client", lambda: bad_redis)

    stats = cache.cache_stats()
    redis_l2 = stats.get("redis_l2", {})
    assert redis_l2.get("connected") is False
    assert redis_l2.get("error") == "unavailable"
    assert "s3cr3t" not in json.dumps(stats)
    assert "internal-host" not in json.dumps(stats)


def test_cli_import_rejects_unchecksummed_member(tmp_path, monkeypatch):
    """CLI import must reject archives containing members absent from manifest checksums."""
    archive = tmp_path / "bad_bundle.tar.gz"
    manifest = json.dumps({"checksums": {}}).encode("utf-8")
    extra_file = b'{"key": "value"}'

    with tarfile.open(archive, "w:gz") as tf:
        for name, payload in (("manifest.json", manifest), ("provider_state.json", extra_file)):
            info = tarfile.TarInfo(name=name)
            info.size = len(payload)
            tf.addfile(info, io.BytesIO(payload))

    import src.config as cfg

    monkeypatch.setattr(cfg, "LYRICA_DATA_DIR", str(tmp_path / "data"))
    args = MagicMock(archive=str(archive))
    rc = cli._cmd_import(args)
    assert rc == 1
    assert not (Path(tmp_path) / "data" / "provider_state.json").exists()


def test_admin_status_csp_allows_inline_script_and_style():
    """/admin/status CSP must permit its inline script/style while other routes stay strict."""
    app = create_app()
    client = TestClient(app)

    r_status = client.get("/admin/status")
    assert r_status.status_code == 200
    csp_status = r_status.headers.get("content-security-policy", "")
    assert "script-src 'self' 'unsafe-inline'" in csp_status
    assert "style-src 'self' 'unsafe-inline'" in csp_status

    r_health = client.get("/health")
    assert r_health.status_code == 200
    csp_health = r_health.headers.get("content-security-policy", "")
    assert "'unsafe-inline'" not in csp_health
