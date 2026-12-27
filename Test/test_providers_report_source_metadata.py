"""A provider must never label a search hit with the caller's artist and title."""
import asyncio
import json

from src.core.verifier import verify_result
from src.sources.qqmusic_fetcher import QQMusicFetcher


class _Resp:
    status_code = 200

    def __init__(self, data):
        self.text = json.dumps(data)
        self._data = data

    def json(self):
        return self._data


def test_wrong_search_hit_is_rejected():
    fetcher = QQMusicFetcher()

    async def search(query):
        return [{"mid": "1", "title": "Bohemian Rhapsody", "artist": "Queen"}]

    async def get(*args, **kwargs):
        return _Resp({"lyric": "[00:01.00]Is this the real life\n[00:05.00]Is this just fantasy"})

    fetcher._search_smartbox = search
    fetcher.http_get = get
    result = asyncio.run(fetcher.fetch("Adele", "Hello", True))
    assert result["title"] == "Bohemian Rhapsody"
    assert verify_result("Adele", "Hello", result)["accepted"] is False
