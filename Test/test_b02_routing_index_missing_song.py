"""Regression test for audit B02.

A missing song whose providers are all recorded as negative in the routing
index must stay ``not_found`` instead of becoming a 503 (``error``).
"""

from __future__ import annotations

import asyncio

from src import fetch_controller
from src.core import providers
from src.core.provider_index import get_provider_index
from src.sources import ALL_FETCHERS


class _MissingFetcher:
    source_name = "prov_b02"
    tiers = ("line", "plain")
    regions = ()
    scripts = ()

    def __init__(self):
        self.calls = 0

    async def fetch(self, artist, song, timestamps=False, **kwargs):
        self.calls += 1
        return None


def test_b02_index_skipped_miss_remains_not_found(monkeypatch):
    saved = dict(ALL_FETCHERS)
    fake = _MissingFetcher()
    idx = get_provider_index()
    providers.reset()
    idx.clear()
    try:
        monkeypatch.setattr(fetch_controller, "_SOURCE_ORDER", ["prov_b02"])
        ALL_FETCHERS.clear()
        ALL_FETCHERS["prov_b02"] = fake

        meta1: dict = {}
        out1 = asyncio.run(
            fetch_controller.fetch_lyrics_controller(
                "B02 Artist",
                "B02 Missing Song",
                timestamps=True,
                sequence=["prov_b02"],
                fast_timeout=5,
                meta=meta1,
            )
        )
        assert out1["status"] == "error"
        assert meta1["outcome"] == "not_found"
        assert fake.calls == 1

        idx.flush()

        meta2: dict = {}
        out2 = asyncio.run(
            fetch_controller.fetch_lyrics_controller(
                "B02 Artist",
                "B02 Missing Song",
                timestamps=True,
                sequence=["prov_b02"],
                fast_timeout=5,
                meta=meta2,
            )
        )
        assert fake.calls == 1
        assert out2["status"] == "error"
        assert meta2["outcome"] == "not_found"
    finally:
        ALL_FETCHERS.clear()
        ALL_FETCHERS.update(saved)
        idx.clear()
        providers.reset()
