"""Regression tests for B26, B27, B28, and B29."""

from __future__ import annotations

import asyncio
import base64
import json
import zlib
from unittest.mock import AsyncMock, MagicMock, patch

from src.sources import ALL_FETCHERS
from src.sources.kugou_fetcher import (
    _KRC_HEADER,
    _KRC_XOR_KEY,
    KugouFetcher,
    _parse_krc,
    _xor_decrypt,
)
from src.sources.ytmusic_fetcher import YTMusicFetcher


class _Resp:
    status_code = 200

    def __init__(self, *, text: str = "", data=None):
        self.text = text
        self._data = data

    def json(self):
        if self._data is None:
            raise ValueError("not json")
        return self._data


def _encode_krc(text: str) -> str:
    raw = zlib.compress(text.encode("utf-8"))
    xored = bytes(b ^ _KRC_XOR_KEY[i % len(_KRC_XOR_KEY)] for i, b in enumerate(raw))
    return base64.b64encode(_KRC_HEADER + xored).decode("ascii")


# ---------------------------------------------------------------------------
# B26 — KRC word timestamps are relative to the line start
# ---------------------------------------------------------------------------


def test_krc_word_timestamps_include_line_start():
    krc = "[60000,2000]<0,500,0>Hello <500,500,0>world\n"
    plain, timed = _parse_krc(krc)

    assert plain == "Hello world"
    assert timed is not None
    line = timed[0]
    assert line["start_time"] == 60000
    assert line["end_time"] == 62000
    assert [(w["start"], w["end"]) for w in line["words"]] == [
        (60000, 60500),
        (60500, 61000),
    ]


def test_krc_provider_word_timestamps_include_line_start():
    from src.providers.kugou import _parse_krc as provider_parse_krc

    plain, timed = provider_parse_krc("[60000,1000]<250,300,0>Hi\n")
    assert plain == "Hi"
    assert timed is not None
    assert timed[0]["words"] == [{"text": "Hi", "start": 60250, "end": 60550}]


# ---------------------------------------------------------------------------
# B27 — ytmusic declares only the plain tier
# ---------------------------------------------------------------------------


def test_ytmusic_declares_plain_tier_only():
    fetcher = YTMusicFetcher()
    assert tuple(fetcher.tiers) == ("plain",)
    assert tuple(ALL_FETCHERS["ytmusic"].tiers) == ("plain",)

    from src.providers.ytmusic import YTMusicProvider

    assert YTMusicProvider().tiers == frozenset({"plain"})


# ---------------------------------------------------------------------------
# B28 — Apple Music ranks search hits with candidate_ranking
# ---------------------------------------------------------------------------


def test_apple_music_ranks_hits_before_fetching(monkeypatch):
    pytest = __import__("pytest")
    am = pytest.importorskip("src.sources.apple_music_fetcher")
    monkeypatch.setenv("APPLE_MUSIC_DEVELOPER_TOKEN", "test-token")
    monkeypatch.delenv("APPLE_MUSIC_USER_TOKEN", raising=False)
    monkeypatch.delenv("MUSIC_USER_TOKEN", raising=False)

    fetcher = am.AppleMusicFetcher()
    requested_urls: list[str] = []
    songs = [
        {"id": "bad-id", "name": "Completely Different", "artistName": "Someone Else"},
        {"id": "good-id", "name": "Requested Song", "artistName": "Requested Artist"},
    ]
    ttml = (
        '<tt xmlns="http://www.w3.org/ns/ttml"><body><div>'
        '<p begin="0:00.000" end="0:02.000">Made up line</p>'
        "</div></body></tt>"
    )

    async def fake_search(client, headers, storefront, term, limit=10, *, http_get=None):
        return list(songs)

    async def fake_request(client, url, headers, params=None, *args, **kwargs):
        requested_urls.append(url)
        if "good-id" in url:
            return {"data": [{"attributes": {"ttml": ttml}}]}
        return {"data": [{"attributes": {"ttml": ttml}}]}

    with (
        patch.object(am, "_am_search_songs", new=AsyncMock(side_effect=fake_search)),
        patch.object(am, "_am_request", new=AsyncMock(side_effect=fake_request)),
    ):
        result = asyncio.run(fetcher.fetch("Requested Artist", "Requested Song", timestamps=True))

    assert result is not None
    assert result["title"] == "Requested Song"
    assert result["artist"] == "Requested Artist"
    assert "Made up line" in result["lyrics"]
    assert all("bad-id" not in url for url in requested_urls)
    assert any("good-id" in url for url in requested_urls)


# ---------------------------------------------------------------------------
# B29 — shared ranking in Kugou (before cutting to 3) and YouTube Music
# ---------------------------------------------------------------------------


def test_kugou_ranks_all_hits_before_cutting_to_three():
    fetcher = KugouFetcher()
    requested_hashes: list[str] = []
    info = [
        {"hash": "wrong1", "filename": "Wrong Artist - Completely Different", "singername": "Wrong Artist"},
        {"hash": "wrong2", "filename": "Wrong Artist - Other Song", "singername": "Wrong Artist"},
        {"hash": "wrong3", "filename": "Wrong Artist - Third Song", "singername": "Wrong Artist"},
        {"hash": "good", "filename": "Requested Artist - Requested Song", "singername": "Requested Artist"},
    ]
    krc = "[0,2000]<0,500,0>Made <500,500,0>up line\n"

    async def handler(url, **kwargs):
        if "mobileservice.kugou.com" in url:
            payload = {"data": {"info": list(info)}}
            return _Resp(
                text="<!--KG_TAG_RES_START-->" + json.dumps(payload) + "<!--KG_TAG_RES_END-->",
                data=payload,
            )
        if "krcs.kugou.com" in url:
            requested_hashes.append((kwargs.get("params") or {}).get("hash", ""))
            payload = {"candidates": [{"id": "lyric1", "accesskey": "key1"}]}
            return _Resp(text=json.dumps(payload), data=payload)
        if "lyrics.kugou.com" in url:
            payload = {"content": _encode_krc(krc)}
            return _Resp(text=json.dumps(payload), data=payload)
        return _Resp()

    with patch.object(fetcher, "http_get", new_callable=AsyncMock, side_effect=handler):
        result = asyncio.run(fetcher.fetch("Requested Artist", "Requested Song"))

    assert result is not None
    assert result["title"] == "Requested Artist - Requested Song"
    assert result["artist"] == "Requested Artist"
    assert "Made up line" in result["lyrics"]
    assert requested_hashes == ["good"]


def test_ytmusic_ranks_hits_before_cutting_to_three():
    fetcher = YTMusicFetcher()
    candidates = [
        {"title": "Completely Different", "artist": "Someone Else", "videoId": "v1"},
        {"title": "Another Song", "artist": "Other Artist", "videoId": "v2"},
        {"title": "Third Song", "artist": "Wrong Artist", "videoId": "v3"},
        {"title": "Requested Song", "artist": "Requested Artist", "videoId": "good-video"},
    ]
    attempted: list[str] = []
    browse_resp = _Resp(data={
        "contents": {
            "sectionListRenderer": {
                "contents": [{
                    "musicDescriptionShelfRenderer": {
                        "description": {"runs": [{"text": "Made up line one"}]}
                    }
                }]
            }
        }
    })

    async def fake_browse_id(client, video_id):
        attempted.append(video_id)
        return "browse-good" if video_id == "good-video" else "browse-" + video_id

    with (
        patch.object(fetcher, "_search", new=AsyncMock(return_value=list(candidates))),
        patch.object(fetcher, "_lyrics_browse_id", new=AsyncMock(side_effect=fake_browse_id)),
        patch.object(fetcher, "_post", new=AsyncMock(return_value=browse_resp)),
    ):
        result = asyncio.run(fetcher.fetch("Requested Artist", "Requested Song"))

    assert result is not None
    assert result["title"] == "Requested Song"
    assert result["artist"] == "Requested Artist"
    assert "Made up line one" in result["lyrics"]
    assert attempted == ["good-video"]
