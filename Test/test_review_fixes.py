"""Regression tests for bugs identified in the v2.0.0b1 code review."""

from __future__ import annotations

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

from src.api.deps import _normalize_ip_key
from src.core import providers
from src.groq_key_manager import GroqKeyManager
from src.groq_processor import _validate_output
from src.sources.lrc_red_fetcher import LrcRedFetcher


def test_lrc_red_fetcher_single_class_with_parse_lines():
    fetcher = LrcRedFetcher()
    assert hasattr(fetcher, "_parse_lines")
    assert fetcher.not_found_is_404 is True
    assert fetcher.cost_per_fetch == 2

    plain, timed = fetcher._parse_lines({
        "lines": [
            {"text": "Hello world", "begin": 1.0, "end": 2.5, "words": [[{"text": "Hello", "begin": 1.0, "end": 1.5}]]},
        ]
    })
    assert plain == ["Hello world"]
    assert len(timed) == 1
    assert timed[0]["words"][0]["text"] == "Hello"

    search_resp = MagicMock(status_code=200)
    search_resp.json.return_value = {"hits": [{"isrc": "US1234567890", "duration": 180}]}
    lyrics_resp = MagicMock(status_code=200)
    lyrics_resp.json.return_value = {"lyrics": {"lines": [{"text": "Line one", "begin": 0.5, "end": 2.0}]}}

    async def _run():
        with patch.object(fetcher, "http_get", new_callable=AsyncMock, side_effect=[search_resp, lyrics_resp]):
            return await fetcher.fetch("Artist", "Song", timestamps=True)

    res = asyncio.run(_run())
    assert res is not None
    assert res["source"] == "lrc_red"
    assert res["lyrics"] == "Line one"


def test_env_example_uses_groq_api_key():
    content = Path(".env.example").read_text(encoding="utf-8")
    assert "GROQ_API_KEY=" in content
    assert "GROQ_API_KEYS=" not in content


def test_suspect_state_triggers_reprobe_on_try_acquire():
    name = "_test_suspect_reprobe"
    st = providers.get_state(name)
    with st.lock:
        st.state = "suspect"
        st.suspect_probing = False
    with patch("src.core.providers._trigger_suspect_probes") as mock_probe:
        ok, reason = st.try_acquire()
        assert ok is False
        assert reason == "suspect"
        mock_probe.assert_called_once_with(name)


def test_ytmusic_rpm_mapping():
    assert providers._RPM_ATTR.get("ytmusic") == "youtube_rpm"


def test_groq_has_keys_false_when_all_quarantined():
    km = GroqKeyManager()
    km._keys = ["sk-test-1234567890"]
    km._cooldowns.clear()
    assert km.has_keys is True
    assert km.has_configured_keys is True
    km.report_failure("sk-test-1234567890", 401)
    assert km.has_keys is False
    assert km.has_configured_keys is True


def test_redis_client_retries_after_failure():
    from src import cache as cache_mod

    orig_client = cache_mod._REDIS_CLIENT
    orig_init = cache_mod._REDIS_INITIALIZED
    orig_retry = cache_mod._REDIS_NEXT_RETRY_AT
    orig_backoff = cache_mod._REDIS_RETRY_BACKOFF
    orig_url = cache_mod.REDIS_URL
    try:
        cache_mod._REDIS_CLIENT = None
        cache_mod._REDIS_INITIALIZED = False
        cache_mod._REDIS_NEXT_RETRY_AT = 0.0
        cache_mod._REDIS_RETRY_BACKOFF = 5.0
        cache_mod.REDIS_URL = "redis://127.0.0.1:1/0"

        import sys
        import types

        fake_redis_mod = types.ModuleType("redis")
        fake_redis_mod.from_url = MagicMock(side_effect=ConnectionError("down"))
        with patch.dict(sys.modules, {"redis": fake_redis_mod}):
            assert cache_mod.get_redis_client() is None
            assert cache_mod._REDIS_NEXT_RETRY_AT > 0
            assert cache_mod._REDIS_RETRY_BACKOFF > 5.0

        # Simulate backoff elapsed and Redis recovered
        fake_cli = MagicMock()
        fake_cli.ping.return_value = True
        fake_redis_mod.from_url = MagicMock(return_value=fake_cli)
        cache_mod._REDIS_NEXT_RETRY_AT = 0.0
        with patch.dict(sys.modules, {"redis": fake_redis_mod}):
            assert cache_mod.get_redis_client() is fake_cli
    finally:
        cache_mod._REDIS_CLIENT = orig_client
        cache_mod._REDIS_INITIALIZED = orig_init
        cache_mod._REDIS_NEXT_RETRY_AT = orig_retry
        cache_mod._REDIS_RETRY_BACKOFF = orig_backoff
        cache_mod.REDIS_URL = orig_url


def test_ipv6_normalized_to_slash_64():
    a = _normalize_ip_key("2001:db8:abcd:0012::1")
    b = _normalize_ip_key("2001:db8:abcd:0012:ffff:ffff:ffff:ffff")
    assert a == b == "2001:db8:abcd:12::/64"
    assert _normalize_ip_key("192.0.2.1") == "192.0.2.1"


def test_validate_output_strips_outer_blanks_only():
    assert _validate_output(["a", "", "b"], "\n\na\n\nb\n\n") == ["a", "", "b"]
