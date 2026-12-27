"""Real-parser tests feeding sanitized captured HTTP responses directly into real fetchers.

No production code changes. Each test patches only `http_get` on the real fetcher instance
to return an `httpx.Response` loaded from `Test/fixtures/providers/raw/`.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx

from src.core.tiers import detect_tier
from src.sources.lrclib_fetcher import LRCLIBFetcher
from src.sources.lyricsovh_fetcher import LyricsOvhFetcher

RAW_DIR = Path(__file__).parent / "fixtures" / "providers" / "raw"


def test_real_parser_lrclib_captured_fixture(monkeypatch):
    raw_text = (RAW_DIR / "lrclib_get.json").read_text(encoding="utf-8")
    fetcher = LRCLIBFetcher()

    async def fake_http_get(url, **kwargs):
        return httpx.Response(200, text=raw_text, request=httpx.Request("GET", url))

    monkeypatch.setattr(fetcher, "http_get", fake_http_get)
    res = asyncio.run(fetcher.fetch("Coldplay", "Yellow", timestamps=True, word_level=True))
    assert res is not None
    assert res["source"] == "lrclib"
    assert res["title"] == "Yellow"
    assert res["artist"] == "Coldplay"
    assert res["duration"] == 267
    assert "Placeholder line 01" in res["lyrics"]
    assert detect_tier(res) in ("word", "line")


def test_real_parser_lyricsovh_captured_fixture(monkeypatch):
    raw_text = (RAW_DIR / "lyricsovh_get.json").read_text(encoding="utf-8")
    fetcher = LyricsOvhFetcher()

    async def fake_http_get(url, **kwargs):
        return httpx.Response(200, text=raw_text, request=httpx.Request("GET", url))

    monkeypatch.setattr(fetcher, "http_get", fake_http_get)
    res = asyncio.run(fetcher.fetch("Coldplay", "Yellow", timestamps=False))
    assert res is not None
    assert res["source"] == "lyricsovh"
    assert "Placeholder line 01" in res["lyrics"]
    assert detect_tier(res) == "plain"
