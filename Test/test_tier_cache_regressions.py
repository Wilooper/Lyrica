"""Tier upgrades and request merging must not serve or pin the wrong tier."""
import asyncio

import httpx
import pytest

from src.asgi import app
from src.cache import clear_cache
from src.sources import ALL_FETCHERS


@pytest.fixture
def fake_providers(monkeypatch):
    calls = []

    async def fetch(artist, song, timestamps=False, word_level=False, **kwargs):
        calls.append(word_level)
        await asyncio.sleep(0.2)
        result = {"source": "lrclib", "artist": artist, "title": song,
                  "lyrics": "la la la la\nna na na na", "hasTimestamps": bool(timestamps)}
        if timestamps:
            result["timed_lyrics"] = [
                {"text": "la la la la", "start_time": 1000, "end_time": 2000},
                {"text": "na na na na", "start_time": 2000, "end_time": 3000},
            ]
            if word_level:
                for line in result["timed_lyrics"]:
                    line["words"] = [{"text": line["text"], "start": line["start_time"], "end": line["end_time"]}]
        return result

    for fetcher in ALL_FETCHERS.values():
        monkeypatch.setattr(fetcher, "fetch", fetch)
    clear_cache()
    yield calls
    clear_cache()


def _run(scenario):
    async def main():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            async def get(song, tier):
                response = await client.get("/v2/lyrics", params={"artist": "a", "song": song, "tier": tier})
                return response.json()["tier"]
            await scenario(get)
    asyncio.run(main())


def test_word_request_searches_before_using_cached_line(fake_providers):
    async def scenario(get):
        assert await get("upgrade", "line") == "line"
        assert await get("upgrade", "word") == "word"
        assert await get("upgrade", "word") == "word"
    _run(scenario)


def test_line_request_is_not_merged_with_plain_request(fake_providers):
    async def scenario(get):
        plain = asyncio.create_task(get("race", "plain"))
        await asyncio.sleep(0.05)
        assert await get("race", "line") == "line"
        await plain
    _run(scenario)
