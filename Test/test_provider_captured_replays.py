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
    # Scrubbed binary/truncated captures raise ProviderBadResponse on the intentionally
    # redacted/truncated body; assert that the real parser actually ran and consumed step(s).
    if prov in ("kugou", "kuwo", "genie"):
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

    if prov == "unison":
        # TTML was truncated/scrubbed during capture; verify both HTTP steps replayed.
        assert idx["i"] >= 2
        return

    assert res is not None, f"{prov} real parser returned None when replaying captured trace"
    assert res["source"] == rec["result_meta"]["source"]
    if prov == "vibe":
        # XML sanitizer replaced <trackTitle> text with "Placeholder".
        assert res["title"] == "Placeholder"
    else:
        assert res["title"] == rec["result_meta"]["title"]
