"""Wave 1 Group A regression tests: providers, timeouts, outcomes, persistence, quotas, HTTP audit."""

from __future__ import annotations

import asyncio
import json
import pathlib
import re
import threading
import time
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest

from src.core import provider_store, providers
from src.sources import ALL_FETCHERS
from src.sources.base_fetcher import (
    BaseFetcher,
    ProviderBadResponse,
    ProviderHTTPError,
    ProviderOutcome,
)
from src.sources.better_lyrics_fetcher import BetterLyricsFetcher
from src.sources.lrcmux_fetcher import LrcmuxFetcher
from src.sources.lyricsovh_fetcher import LyricsOvhFetcher
from src.sources.petitlyrics_fetcher import PetitLyricsFetcher



class _DummyFetcher(BaseFetcher):
    source_name = "wave1_dummy"


# ── Issue 22: Short, configurable timeout per provider ──────────────────────

def test_issue22_provider_timeout_env_precedence(monkeypatch):
    fetcher = _DummyFetcher()
    monkeypatch.delenv("LYRICA_PROVIDER_WAVE1_DUMMY_TIMEOUT", raising=False)
    monkeypatch.delenv("LYRICA_PROVIDER_TIMEOUT", raising=False)
    monkeypatch.delenv("LYRICA_HTTP_READ_TIMEOUT", raising=False)

    # Default should be short (<= 10s)
    assert fetcher._configured_timeout_seconds() <= 10.0

    monkeypatch.setenv("LYRICA_HTTP_READ_TIMEOUT", "7.5")
    assert fetcher._configured_timeout_seconds() == pytest.approx(7.5)

    monkeypatch.setenv("LYRICA_PROVIDER_TIMEOUT", "5.5")
    assert fetcher._configured_timeout_seconds() == pytest.approx(5.5)

    monkeypatch.setenv("LYRICA_PROVIDER_WAVE1_DUMMY_TIMEOUT", "2.5")
    assert fetcher._configured_timeout_seconds() == pytest.approx(2.5)


def test_issue22_http_request_passes_configured_timeout(monkeypatch):
    fetcher = _DummyFetcher()
    monkeypatch.setenv("LYRICA_PROVIDER_WAVE1_DUMMY_TIMEOUT", "3.2")

    captured: dict = {}

    class _FakeClient:
        async def request(self, method, url, **kwargs):
            captured["kwargs"] = kwargs
            return MagicMock(status_code=200, headers={}, text="ok")

    providers.reset()
    with patch("src.sources.base_fetcher.get_http_client", return_value=_FakeClient()):
        asyncio.run(fetcher.http_get("https://example.invalid/test"))

    to = captured["kwargs"]["timeout"]
    assert isinstance(to, httpx.Timeout)
    assert to.read == pytest.approx(3.2)


def test_issue22_adaptive_timeout_capped_by_provider_timeout(monkeypatch):
    fetcher = _DummyFetcher()
    monkeypatch.setenv("LYRICA_PROVIDER_WAVE1_DUMMY_TIMEOUT", "4.0")
    providers.reset()
    st = providers.get_state("wave1_dummy")
    st.latencies.clear()
    for _ in range(20):
        st.latencies.append(10.0)
    to = fetcher._adaptive_timeout()
    assert to is not None
    assert to.read == pytest.approx(4.0)


# ── Issue 23: fetch_outcome + HTML garbage rejection ────────────────────────

def test_issue23_fetch_outcome_classifies_results():
    class _FoundFetcher(BaseFetcher):
        source_name = "f_found"

        async def fetch(self, artist, song, timestamps=False):
            return {"source": "f_found", "artist": artist, "title": song, "lyrics": "Hello world line\nSecond line"}

    class _MissFetcher(BaseFetcher):
        source_name = "f_miss"

        async def fetch(self, artist, song, timestamps=False):
            return None

    class _HtmlFetcher(BaseFetcher):
        source_name = "f_html"

        async def fetch(self, artist, song, timestamps=False):
            return {
                "source": "f_html",
                "artist": artist,
                "title": song,
                "lyrics": "<!DOCTYPE html><html><head><title>403 Forbidden</title></head><body>Blocked</body></html>",
            }

    class _BadTypeFetcher(BaseFetcher):
        source_name = "f_badtype"

        async def fetch(self, artist, song, timestamps=False):
            return "not a dict"

    class _ErrFetcher(BaseFetcher):
        source_name = "f_err"

        async def fetch(self, artist, song, timestamps=False):
            raise ProviderHTTPError(503, "upstream down")

    class _TimeoutFetcher(BaseFetcher):
        source_name = "f_timeout"

        async def fetch(self, artist, song, timestamps=False):
            raise httpx.ReadTimeout("timed out")

    class _ConnectFetcher(BaseFetcher):
        source_name = "f_conn"

        async def fetch(self, artist, song, timestamps=False):
            raise httpx.ConnectError("refused")

    o_found = asyncio.run(_FoundFetcher().fetch_outcome("A", "B"))
    assert isinstance(o_found, ProviderOutcome)
    assert o_found.status == "found" and o_found.data is not None

    o_miss = asyncio.run(_MissFetcher().fetch_outcome("A", "B"))
    assert o_miss.status == "not_found" and o_miss.data is None

    o_html = asyncio.run(_HtmlFetcher().fetch_outcome("A", "B"))
    assert o_html.status == "error" and o_html.error_type == "ProviderBadResponse"

    o_bad = asyncio.run(_BadTypeFetcher().fetch_outcome("A", "B"))
    assert o_bad.status == "error" and o_bad.error_type == "ProviderBadResponse"

    o_err = asyncio.run(_ErrFetcher().fetch_outcome("A", "B"))
    assert o_err.status == "error" and o_err.error_type == "ProviderHTTPError"

    o_to = asyncio.run(_TimeoutFetcher().fetch_outcome("A", "B"))
    assert o_to.status == "error" and o_to.error_type == "ProviderTimeout"

    o_conn = asyncio.run(_ConnectFetcher().fetch_outcome("A", "B"))
    assert o_conn.status == "error" and o_conn.error_type == "ProviderConnectError"


def test_issue23_better_lyrics_rejects_html_garbage():
    fetcher = BetterLyricsFetcher()
    fake_resp = MagicMock(
        status_code=200,
        json=lambda: {"lyrics": "<!DOCTYPE html><html><body>Just a moment...</body></html>"},
    )
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, return_value=fake_resp):
        with pytest.raises(ProviderBadResponse):
            asyncio.run(fetcher.fetch("Coldplay", "Yellow"))


# ── Issue 25: Persist breaker state on every transition ─────────────────────

def test_issue25_every_transition_persists_to_redis_and_disk(monkeypatch):
    providers.reset()
    redis_saves: list[tuple[str, str]] = []
    disk_saves: list[dict] = []

    monkeypatch.setattr(
        providers,
        "save_provider_state_redis",
        lambda name, st, win, lim: redis_saves.append((name, st["state"])),
    )
    monkeypatch.setattr(
        providers,
        "save_all_disk",
        lambda payload: disk_saves.append(json.loads(json.dumps(payload))),
    )
    monkeypatch.setattr(providers, "_trigger_suspect_probes", lambda name: None)
    monkeypatch.setattr(providers, "_trigger_hold_probe", lambda name: None)
    monkeypatch.setattr(providers, "load_all_disk", lambda: {})
    monkeypatch.setattr(providers, "load_provider_state_redis", lambda name: None)
    monkeypatch.setattr(providers, "redis_try_acquire_bucket", lambda *a, **k: None)

    st = providers.get_state("t25_prov")

    # healthy -> stays healthy on 1-2 failures -> degraded after repeated failures
    st.record_outcome("fail", error="boom")
    assert st.state == "healthy"
    st.record_outcome("fail", error="boom")
    assert st.state == "healthy"
    st.record_outcome("fail", error="boom")
    assert st.state == "degraded"
    assert ("t25_prov", "degraded") in redis_saves
    assert disk_saves and disk_saves[-1]["t25_prov"]["state"]["state"] == "degraded"

    # degraded -> suspect
    for _ in range(st.window.maxlen):
        st.record_outcome("fail", error="boom")
    assert st.state == "suspect"
    assert ("t25_prov", "suspect") in redis_saves
    assert disk_saves[-1]["t25_prov"]["state"]["state"] == "suspect"

    # suspect -> held (via hold_provider)
    providers.hold_provider("t25_prov", seconds=1, reason="manual hold")
    assert st.state == "held"
    assert ("t25_prov", "held") in redis_saves
    assert disk_saves[-1]["t25_prov"]["state"]["state"] == "held"

    # held -> probing (on hold expiry inside try_acquire)
    with st.lock:
        st.hold_until = time.time() - 10
    allowed, reason = st.try_acquire()
    assert not allowed and reason == "probing"
    assert st.state == "probing"
    assert ("t25_prov", "probing") in redis_saves
    assert disk_saves[-1]["t25_prov"]["state"]["state"] == "probing"

    # probing -> disabled
    providers.disable_provider("t25_prov", reason="max strikes")
    assert st.state == "disabled"
    assert ("t25_prov", "disabled") in redis_saves
    assert disk_saves[-1]["t25_prov"]["state"]["state"] == "disabled"


def test_issue25_load_provider_state_redis_decodes_bytes(monkeypatch):
    fake_cli = MagicMock()
    fake_cli.hgetall.side_effect = [
        {b"state": b"disabled", b"strikes": b"5"},
        {b"configured_rpm": b"15"},
    ]
    fake_cli.lrange.return_value = [b"fail", b"fail"]
    monkeypatch.setattr(provider_store, "_redis", lambda: fake_cli)

    loaded = provider_store.load_provider_state_redis("demo")
    assert loaded is not None
    assert loaded["state"]["state"] == "disabled"
    assert loaded["state"]["strikes"] == "5"
    assert loaded["window"] == ["fail", "fail"]
    assert loaded["limits"]["configured_rpm"] == "15"


# ── Issue 26: No blocking Redis/disk calls on event loop ────────────────────

def test_issue26_async_wrappers_exist_and_work(monkeypatch):
    monkeypatch.setattr(provider_store, "_redis", lambda: None)
    assert asyncio.run(provider_store.aredis_try_acquire_bucket("x", 10.0)) is None
    assert asyncio.run(provider_store.aload_provider_state_redis("x")) is None
    assert asyncio.run(provider_store.aswrr_next_redis("line", {"a": 1.0})) is None
    assert asyncio.run(provider_store.aacquire_probe_lock("x")) is True
    asyncio.run(provider_store.arelease_probe_lock("x"))
    asyncio.run(provider_store.aredis_refund_token("x", 10.0))
    asyncio.run(provider_store.asave_provider_state_redis("x", {}, [], {}))

    providers.reset()
    ok, _ = asyncio.run(providers.atry_acquire("async_test_p"))
    assert ok is True
    assert asyncio.run(providers.aavailable("async_test_p")) is True
    assert asyncio.run(providers.arank("line", ["async_test_p"])) == ["async_test_p"]
    asyncio.run(providers.arecord_outcome("async_test_p", "ok", 0.1))
    asyncio.run(providers.arefund_token("async_test_p"))


def test_issue26_disk_and_redis_persist_run_off_event_loop(monkeypatch):
    providers.reset()
    loop_thread_id: list[int] = []
    redis_threads: list[int] = []
    disk_threads: list[int] = []
    done_disk = threading.Event()
    done_redis = threading.Event()

    def fake_redis_save(*args, **kwargs):
        redis_threads.append(threading.get_ident())
        done_redis.set()

    def fake_disk_save(*args, **kwargs):
        disk_threads.append(threading.get_ident())
        done_disk.set()

    monkeypatch.setattr(providers, "save_provider_state_redis", fake_redis_save)
    monkeypatch.setattr(providers, "save_all_disk", fake_disk_save)

    async def _run():
        loop_thread_id.append(threading.get_ident())
        providers.record_outcome("offloop_p", "ok", 0.1)
        await asyncio.sleep(0.05)

    asyncio.run(_run())
    assert done_redis.wait(timeout=2.0), "Redis save did not complete"
    assert done_disk.wait(timeout=2.0), "Disk save did not complete"
    assert loop_thread_id[0] not in redis_threads
    assert loop_thread_id[0] not in disk_threads


# ── Issue 28: Configurable quotas via LYRICA_PROVIDER_<NAME>_RPM ────────────

def test_issue28_all_registered_providers_respect_rpm_env(monkeypatch):
    providers.reset()
    assert len(ALL_FETCHERS) > 0
    for name in ALL_FETCHERS:
        assert name in providers._DEFAULT_RPM, f"{name} missing from _DEFAULT_RPM"
        env_key = f"LYRICA_PROVIDER_{name.upper()}_RPM"
        monkeypatch.setenv(env_key, "42")
        assert providers._configured_rpm(name) == 42
        providers.reset()
        st = providers.get_state(name)
        assert st.configured_rpm == 42


# ── Issue 35: All src/sources/* HTTP goes through BaseFetcher ───────────────

def test_issue35_no_direct_http_clients_in_sources():
    sources_dir = pathlib.Path("src/sources")
    forbidden = re.compile(
        r"\b(httpx\.AsyncClient\s*\(|httpx\.Client\s*\(|httpx\.get\s*\(|httpx\.post\s*\(|requests\.(?:get|post|Session)|get_http_client\s*\()"
    )
    violations: list[str] = []
    for path in sorted(sources_dir.glob("*.py")):
        if path.name == "base_fetcher.py":
            continue
        text = path.read_text(encoding="utf-8")
        for lineno, line in enumerate(text.splitlines(), 1):
            stripped = line.lstrip()
            if stripped.startswith("#"):
                continue
            if forbidden.search(line):
                violations.append(f"{path.name}:{lineno}: {stripped}")
    assert not violations, "Direct HTTP client usage found:\n" + "\n".join(violations)


# ── Echoed metadata markers ─────────────────────────────────────────────────

def test_echoed_metadata_better_lyrics():
    fetcher = BetterLyricsFetcher()
    fake_resp = MagicMock(
        status_code=200,
        json=lambda: {"lyrics": "Look at the stars\nLook how they shine for you"},
    )
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, return_value=fake_resp):
        res = asyncio.run(fetcher.fetch("Coldplay", "Yellow"))
    assert res is not None
    assert res.get("metadata_echoed") is True
    assert res.get("unverified_metadata") is True


def test_echoed_metadata_lrcmux():
    fetcher = LrcmuxFetcher()
    resp_missing = MagicMock(
        status_code=200,
        json=lambda: {"lines": [{"text": "Hello world"}], "track": {}, "meta": {}},
    )
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, return_value=resp_missing):
        res_echoed = asyncio.run(fetcher.fetch("Adele", "Hello"))
    assert res_echoed is not None
    assert res_echoed["artist"] == ""
    assert res_echoed["title"] == ""
    assert res_echoed.get("metadata_echoed") is False
    assert res_echoed.get("unverified_metadata") is True

    resp_present = MagicMock(
        status_code=200,
        json=lambda: {
            "lines": [{"text": "Hello world"}],
            "track": {"artist": "Adele", "title": "Hello"},
            "meta": {},
        },
    )
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, return_value=resp_present):
        res_verified = asyncio.run(fetcher.fetch("Adele", "Hello"))
    assert res_verified is not None
    assert not res_verified.get("metadata_echoed")
    assert not res_verified.get("unverified_metadata")


def test_echoed_metadata_lyricsovh():
    fetcher = LyricsOvhFetcher()
    direct_resp = MagicMock(status_code=200, json=lambda: {"lyrics": "Hello from the other side"})
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, return_value=direct_resp):
        res = asyncio.run(fetcher.fetch("Adele", "Hello"))
    assert res is not None
    assert res.get("metadata_echoed") is True
    assert res.get("unverified_metadata") is True


# ── PetitLyrics & Melon: reject HTML garbage, never echo artist ─────────────

def test_petitlyrics_and_melon_do_not_echo_artist_and_reject_html():
    pl = PetitLyricsFetcher()
    search_resp = MagicMock(status_code=200, text='<a href="/lyrics/12345">Sample Song</a>')
    lyrics_resp = MagicMock(status_code=200, text='<canvas id="lyrics">line one\nline two</canvas>')
    with patch.object(pl, "http_get", new_callable=AsyncMock, side_effect=[search_resp, lyrics_resp]):
        res = asyncio.run(pl.fetch("Requested Artist", "Sample Song"))
    assert res is not None
    assert res["artist"] == ""

    try:
        from src.sources.utanet_fetcher import UtanetFetcher
    except ImportError:
        return  # optional dependency selectolax not installed in this env

    ml = UtanetFetcher()
    melon_search = MagicMock(status_code=200, text='<a href="javascript:goSongDetail(\'999\')">Sample Song</a>')
    melon_detail = MagicMock(status_code=200, text='<div class="lyric">line one<br>line two</div>')
    with patch.object(ml, "http_get", new_callable=AsyncMock, side_effect=[melon_search, melon_detail]):
        res_ml = asyncio.run(ml.fetch("Requested Artist", "Sample Song"))
    assert res_ml is not None
    assert res_ml["artist"] == ""


# ── Issue 32 (handoff from Group C): APPLE_MUSIC_USER_TOKEN alias ───────────

def test_issue32_apple_music_user_token_env_alias(monkeypatch):
    from src.sources import apple_music_fetcher

    monkeypatch.delenv("APPLE_MUSIC_USER_TOKEN", raising=False)
    monkeypatch.delenv("MUSIC_USER_TOKEN", raising=False)
    assert apple_music_fetcher._resolve_user_token() is None

    monkeypatch.setenv("MUSIC_USER_TOKEN", "legacy-tok")
    assert apple_music_fetcher._resolve_user_token() == "legacy-tok"

    monkeypatch.setenv("APPLE_MUSIC_USER_TOKEN", "new-tok")
    assert apple_music_fetcher._resolve_user_token() == "new-tok"
