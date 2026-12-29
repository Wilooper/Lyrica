"""Step 3 tests for Provider contract, ScopedHttp, executor, hedging, and LegacyFetcherAdapter."""

from __future__ import annotations

import asyncio

import pytest

from src.core import providers
from src.manager.executor import execute_provider, execute_with_hedging
from src.manager.http import ScopedHttp, resolve_credentials
from src.providers.contract import (
    Candidate,
    CredentialSpec,
    Provider,
    ProviderTimeout,
    Query,
    RawLyrics,
)


@pytest.fixture(autouse=True)
def _clean_providers(monkeypatch):
    monkeypatch.setattr(providers, "_ensure_disk_loaded", lambda: None)
    monkeypatch.setattr(providers, "load_provider_state_redis", lambda name: None)
    monkeypatch.setattr(providers, "save_provider_state_redis", lambda *a, **k: None)
    monkeypatch.setattr(providers, "redis_try_acquire_bucket", lambda *a, **k: None)
    monkeypatch.setattr(providers, "redis_refund_token", lambda *a, **k: None)
    providers.reset()
    yield
    providers.reset()


def test_scoped_http_injects_auth_only_on_allowed_hosts(monkeypatch):
    monkeypatch.setenv("TEST_PROV_TOKEN", "secret-token-12345")
    spec = CredentialSpec(
        name="test_token",
        env_vars=("TEST_PROV_TOKEN",),
        allowed_hosts=("api.example.com",),
        header="Authorization",
        scheme="Bearer",
        required=True,
    )
    assert resolve_credentials((spec,)) == (True, [])
    http = ScopedHttp("test_prov", credentials=(spec,), proxy_url="")

    h_ok = http._build_headers("https://api.example.com/v1/search", None)
    assert h_ok["Authorization"] == "Bearer secret-token-12345"

    h_sub = http._build_headers("https://sub.api.example.com/v1/search", None)
    assert h_sub["Authorization"] == "Bearer secret-token-12345"

    h_other = http._build_headers("https://evil.example.org/redirect", None)
    assert "Authorization" not in h_other


def test_optional_vs_required_credentials(monkeypatch):
    monkeypatch.delenv("OPT_TOKEN", raising=False)
    monkeypatch.delenv("REQ_TOKEN", raising=False)
    opt = CredentialSpec(
        name="genius_token",
        env_vars=("OPT_TOKEN",),
        allowed_hosts=("api.genius.com",),
        header="Authorization",
        scheme="Bearer",
        required=False,
    )
    req = CredentialSpec(
        name="apple_dev_token",
        env_vars=("REQ_TOKEN",),
        allowed_hosts=("amp-api.music.apple.com",),
        header="Authorization",
        scheme="Bearer",
        required=True,
    )
    assert resolve_credentials((opt,)) == (True, [])
    assert resolve_credentials((req,)) == (False, ["apple_dev_token"])


class _DummyProvider:
    name = "dummy_new"
    sequence_id = 99
    tiers = frozenset({"line", "plain"})
    regions = ()
    scripts = ()
    default_rpm = 60
    default_timeout_s = 5.0
    default_concurrency = 4
    proxy_default = False
    credentials = ()

    def __init__(self, mode: str):
        self.mode = mode

    async def search(self, query: Query, http):
        if self.mode == "timeout":
            raise ProviderTimeout("upstream timeout")
        if self.mode == "miss":
            return []
        if self.mode == "wrong":
            return [Candidate(id="1", title="Other Song", artists=("Other Artist",), lyrics=RawLyrics(text="x\ny"))]
        if self.mode == "slow_ok":
            await asyncio.sleep(2.0)
        return [
            Candidate(
                id="42",
                title=query.song,
                artists=(query.artist,),
                duration_ms=267_000,
                lyrics=RawLyrics(
                    text="Look at the stars\nLook how they shine for you",
                    timed_lines=[
                        {"id": "lrc_0", "text": "Look at the stars", "start_time": 1000, "end_time": 4000},
                        {"id": "lrc_1", "text": "Look how they shine for you", "start_time": 4000, "end_time": 8000},
                    ],
                    tier="line",
                ),
            )
        ]

    async def get_lyrics(self, candidate: Candidate, tier: str, http):
        return candidate.lyrics


def test_executor_manager_result_found_not_found_incomplete():
    q = Query(artist="Coldplay", song="Yellow", want_tier="line")

    assert isinstance(_DummyProvider("ok"), Provider)

    found = asyncio.run(execute_provider(_DummyProvider("ok"), q))
    assert found.status == "found"
    assert found.source == "dummy_new"
    assert found.tier == "line"

    miss = asyncio.run(execute_provider(_DummyProvider("miss"), q))
    assert miss.status == "not_found"

    err = asyncio.run(execute_provider(_DummyProvider("timeout"), q))
    assert err.status == "incomplete"

    wrong = asyncio.run(execute_provider(_DummyProvider("wrong"), q))
    assert wrong.status == "incomplete"


def test_executor_hedges_to_second_provider():
    slow = _DummyProvider("slow_ok")
    slow.name = "slow_p"
    fast = _DummyProvider("ok")
    fast.name = "fast_p"

    res = asyncio.run(
        execute_with_hedging(
            [slow, fast],
            Query(artist="Coldplay", song="Yellow", want_tier="line"),
            deadline_s=3.0,
            hedge_delay_s=0.1,
            max_parallel=2,
        )
    )
    assert res.status == "found"
    assert res.source == "fast_p"


def test_sample_provider_executes_without_editing_manager():
    """Prove a brand-new Provider runs through execute_provider() with zero manager edits."""

    class _SampleNewProvider:
        name = "sample_worked_example"
        sequence_id = 99
        tiers = frozenset({"line", "plain"})
        regions = ()
        scripts = ()
        default_rpm = 30
        default_timeout_s = 15.0
        default_concurrency = 4
        proxy_default = False
        credentials = ()

        async def search(self, query: Query, http):
            return [
                Candidate(
                    id="sample_1",
                    title=query.song,
                    artists=(query.artist,),
                    duration_ms=200_000,
                    lyrics=RawLyrics(
                        text="First line of lyrics\nSecond line of lyrics",
                        timed_lines=[
                            {"id": "lrc_0", "text": "First line of lyrics", "start_time": 1000, "end_time": 3000},
                            {"id": "lrc_1", "text": "Second line of lyrics", "start_time": 3000, "end_time": 5000},
                        ],
                        tier="line",
                    ),
                )
            ]

        async def get_lyrics(self, candidate: Candidate, tier: str, http):
            return candidate.lyrics

    sample = _SampleNewProvider()
    assert isinstance(sample, Provider)
    res = asyncio.run(execute_provider(sample, Query(artist="Coldplay", song="Yellow", want_tier="line")))
    assert res.status == "found"
    assert res.source == "sample_worked_example"
    assert res.tier == "line"


def test_unified_proxy_policy_and_override(monkeypatch):
    from src.infra.proxy import should_use_proxy

    monkeypatch.delenv("LYRICA_PROXY_SOURCES", raising=False)
    assert should_use_proxy("qqmusic", proxy_default=True) is True
    assert should_use_proxy("lrclib", proxy_default=False) is False

    monkeypatch.setenv("LYRICA_PROXY_SOURCES", "lrclib,unison")
    assert should_use_proxy("lrclib", proxy_default=False) is True
    assert should_use_proxy("qqmusic", proxy_default=True) is False


def test_qqmusic_provider_replays_captured_trace(monkeypatch):
    import json
    from pathlib import Path
    import httpx
    from src.providers.qqmusic import QQMusicProvider

    cap = json.loads(
        (Path(__file__).parent / "fixtures" / "providers" / "captures" / "qqmusic.json").read_text(
            encoding="utf-8"
        )
    )
    prov = QQMusicProvider()
    assert isinstance(prov, Provider)
    steps = list(cap["steps"])
    idx = {"i": 0}

    class _MockHttp:
        async def get(self, url, *, params=None, headers=None, timeout=None, allow_404=False):
            s = steps[idx["i"]]
            idx["i"] += 1
            return httpx.Response(
                int(s["status_code"]),
                headers={"content-type": s.get("content_type", "")},
                text=s["body"],
                request=httpx.Request("GET", url),
            )

        async def post(self, url, *, json=None, data=None, headers=None, timeout=None, allow_404=False):
            return await self.get(url, headers=headers, timeout=timeout, allow_404=allow_404)

    q = Query(artist=cap["artist"], song=cap["song"], want_tier="line")
    cands = asyncio.run(prov.search(q, _MockHttp()))
    assert cands
    assert cands[0].title == "Yellow"
    assert "Coldplay" in cands[0].artists

    raw = asyncio.run(prov.get_lyrics(cands[0], "line", _MockHttp()))
    assert raw is not None
    assert raw.tier == "line"
    assert len(raw.timed_lines) >= 40
    assert "Placeholder line" in raw.text


def test_kugou_provider_replays_captured_trace():
    import json
    from pathlib import Path
    import httpx
    from src.providers.kugou import KugouProvider

    cap = json.loads(
        (Path(__file__).parent / "fixtures" / "providers" / "captures" / "kugou.json").read_text(
            encoding="utf-8"
        )
    )
    prov = KugouProvider()
    assert isinstance(prov, Provider)
    steps = list(cap["steps"])
    idx = {"i": 0}

    class _MockHttp:
        async def get(self, url, *, params=None, headers=None, timeout=None, allow_404=False):
            s = steps[idx["i"]]
            idx["i"] += 1
            return httpx.Response(
                int(s["status_code"]),
                headers={"content-type": s.get("content_type", "")},
                text=s["body"],
                request=httpx.Request("GET", url),
            )

        async def post(self, url, *, json=None, data=None, headers=None, timeout=None, allow_404=False):
            return await self.get(url, headers=headers, timeout=timeout, allow_404=allow_404)

    q = Query(artist=cap["artist"], song=cap["song"], want_tier="word")
    cands = asyncio.run(prov.search(q, _MockHttp()))
    assert cands
    assert cands[0].title == cap["result_meta"]["title"]

    raw = asyncio.run(prov.get_lyrics(cands[0], "word", _MockHttp()))
    assert raw is not None
    assert raw.tier == "word"
    assert raw.timed_lines and raw.timed_lines[0]["words"]
    assert "Placeholder line 01" in raw.text


def test_all_16_registered_providers_satisfy_protocol():
    from src.providers.registry import ALL_PROVIDERS, PROVIDERS_BY_ID, PROVIDERS_BY_NAME

    assert len(ALL_PROVIDERS) == 16
    assert len(PROVIDERS_BY_NAME) == 16
    assert len(PROVIDERS_BY_ID) == 16
    for prov in ALL_PROVIDERS:
        assert isinstance(prov, Provider)
        assert prov.sequence_id > 0
        assert prov.default_rpm > 0
        assert prov.default_timeout_s > 0
        assert prov.default_concurrency > 0
        assert isinstance(prov.proxy_default, bool)
