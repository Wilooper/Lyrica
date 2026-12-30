"""Replay captured real HTTP request/response traces through the real fetchers.

Zero production code changes and zero live network calls. Each capture in
`Test/fixtures/providers/captures/<name>.json` was recorded from normal `fetch()`
with secrets/tokens redacted and lyric text replaced by placeholders.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from src.sources import ALL_FETCHERS

CAP_DIR = Path(__file__).parent / "fixtures" / "providers" / "captures"
CAP_FILES = sorted(p.name for p in CAP_DIR.glob("*.json"))


@pytest.mark.parametrize("filename", CAP_FILES)
def test_replay_captured_trace_through_real_parser(filename: str, monkeypatch):
    rec = json.loads((CAP_DIR / filename).read_text(encoding="utf-8"))
    prov = rec["provider"]
    fetcher = ALL_FETCHERS.get(prov)
    if fetcher is None:
        pytest.skip(f"provider {prov} unavailable in this environment")

    steps = list(rec["steps"])
    idx = {"i": 0}
    orig_send = httpx.AsyncClient.send

    async def replay_send(self, request: httpx.Request, *args, **kwargs):
        pos = idx["i"]
        if pos >= len(steps):
            return httpx.Response(404, text="unexpected extra request", request=request)
        step = steps[pos]
        idx["i"] = pos + 1
        headers = {"content-type": step["content_type"]} if step.get("content_type") else {}
        return httpx.Response(
            int(step["status_code"]),
            headers=headers,
            text=step["body"],
            request=request,
        )

    monkeypatch.setattr(httpx.AsyncClient, "send", replay_send)
    # Only kuwo remains truncated from the first capture pass (upstream timed out on retry).
    if prov == "kuwo":
        try:
            asyncio.run(fetcher.fetch(rec["artist"], rec["song"], timestamps=rec["timestamps"]))
        except Exception:
            pass
        finally:
            monkeypatch.setattr(httpx.AsyncClient, "send", orig_send)
        assert idx["i"] >= 1
        return

    try:
        res = asyncio.run(fetcher.fetch(rec["artist"], rec["song"], timestamps=rec["timestamps"]))
    finally:
        monkeypatch.setattr(httpx.AsyncClient, "send", orig_send)

    assert res is not None, f"{prov} real parser returned None when replaying captured trace"
    assert res["source"] == rec["result_meta"]["source"]
    assert res["title"] == rec["result_meta"]["title"]


@pytest.mark.parametrize("filename", [f for f in CAP_FILES if f != "kuwo.json"])
def test_replay_captured_trace_through_new_provider(filename: str):
    from src.providers.contract import Query
    from src.providers.registry import PROVIDERS_BY_NAME

    rec = json.loads((CAP_DIR / filename).read_text(encoding="utf-8"))
    prov_name = rec["provider"]
    prov = PROVIDERS_BY_NAME[prov_name]
    steps = list(rec["steps"])
    idx = {"i": 0}

    class _ReplayHttp:
        async def get(self, url, *, params=None, headers=None, timeout=None, allow_404=False):
            pos = idx["i"]
            if pos >= len(steps):
                return httpx.Response(404, text="unexpected extra request", request=httpx.Request("GET", url))
            step = steps[pos]
            idx["i"] = pos + 1
            hdrs = {"content-type": step["content_type"]} if step.get("content_type") else {}
            return httpx.Response(int(step["status_code"]), headers=hdrs, text=step["body"], request=httpx.Request("GET", url))

        async def post(self, url, *, json=None, data=None, headers=None, timeout=None, allow_404=False):
            return await self.get(url, headers=headers, timeout=timeout, allow_404=allow_404)

    want_tier = "word" if (prov_name == "kugou") else ("line" if rec["timestamps"] else "plain")
    cands = asyncio.run(prov.search(Query(artist=rec["artist"], song=rec["song"], want_tier=want_tier), _ReplayHttp()))
    assert cands, f"{prov_name} new Provider.search() returned empty on captured trace"

    raw = None
    for cand in cands[:3]:
        raw = asyncio.run(prov.get_lyrics(cand, want_tier, _ReplayHttp()))
        if raw is not None:
            break
    assert raw is not None, f"{prov_name} new Provider.get_lyrics() returned None on captured trace"
    assert raw.text.strip()
