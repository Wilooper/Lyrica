"""Regression tests for second bug hunt fixes and /suggestion removal."""

from __future__ import annotations

import asyncio
import base64
import zlib
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from src.asgi import create_app
from src.core.ttml import parse_ttml
from src.proxy_manager import _mask_url
from src.sources.base_fetcher import ProviderBadResponse
from src.sources.better_lyrics_fetcher import BetterLyricsFetcher
from src.sources.kugou_fetcher import _KRC_XOR_KEY, KugouFetcher
from src.sources.vibe_fetcher import VibeFetcher
from src.sources.ytmusic_fetcher import YTMusicFetcher
from src.translation_cache import make_translation_cache_key


def _encode_krc(text: str) -> str:
    raw = zlib.compress(text.encode("utf-8"))
    xored = bytes(b ^ _KRC_XOR_KEY[i % len(_KRC_XOR_KEY)] for i, b in enumerate(raw))
    return base64.b64encode(b"krc1" + xored).decode("ascii")


def test_kugou_download_lyrics_reachable_on_200():
    fetcher = KugouFetcher()
    krc = "[0,2000]<0,500,0>Hello <500,500,0>world\n"
    resp = MagicMock(status_code=200, text=_encode_krc(krc))
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, return_value=resp):
        res = asyncio.run(
            fetcher._download_lyrics("1", "key", "Artist", "Song", {"songId": "123"})
        )
    assert res is not None
    assert res["source"] == "kugou"
    assert "Hello" in res["lyrics"]
    assert res["hasTimestamps"] is True


def test_better_lyrics_does_not_return_raw_ttml_when_parser_rejects():
    fetcher = BetterLyricsFetcher()
    huge_ttml = "<tt><body>" + ("<p>" * 200_000) + "</body></tt>"
    resp = MagicMock(status_code=200)
    resp.json.return_value = {"ttml": huge_ttml}
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, return_value=resp):
        res = asyncio.run(fetcher.fetch("Artist", "Song"))
    assert res is None


def test_ytmusic_raises_bad_response_on_invalid_browse_json():
    fetcher = YTMusicFetcher()
    bad_resp = MagicMock(status_code=200)
    bad_resp.json.side_effect = ValueError("not json")
    with (
        patch.object(fetcher, "_search", new_callable=AsyncMock, return_value=[{"videoId": "vid1"}]),
        patch.object(fetcher, "_lyrics_browse_id", new_callable=AsyncMock, return_value="MPTRt_1"),
        patch.object(fetcher, "_post", new_callable=AsyncMock, return_value=bad_resp),
    ):
        with pytest.raises(ProviderBadResponse):
            asyncio.run(fetcher.fetch("Artist", "Song"))


def test_vibe_search_parses_per_track_block():
    xml = (
        "<tracks>"
        "<track><trackId>1</trackId><trackTitle>First</trackTitle></track>"
        "<track><trackId>2</trackId><trackTitle>Second</trackTitle><artistName>ArtistTwo</artistName></track>"
        "</tracks>"
    )
    fetcher = VibeFetcher()
    resp = MagicMock(status_code=200, text=xml)
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, return_value=resp):
        cands = asyncio.run(fetcher._search("ArtistTwo", "Second"))
    assert len(cands) == 2
    assert cands[0] == {"id": "1", "title": "First", "artist": ""}
    assert cands[1] == {"id": "2", "title": "Second", "artist": "ArtistTwo"}


def test_proxy_mask_url_handles_no_port_and_ipv6():
    assert _mask_url("http://user:pass@proxy.local") == "http://****:****@proxy.local"
    assert _mask_url("http://user:pass@[::1]:8080") == "http://****:****@[::1]:8080"
    assert _mask_url("http://user:pass@proxy.local:3128") == "http://****:****@proxy.local:3128"


def test_ttml_nested_spans_preserve_outer_word_timing():
    ttml = (
        '<tt><body><div>'
        '<p begin="0:01.000" end="0:03.000">'
        '<span begin="0:01.000" end="0:02.000">Hello<span role="x-ruby">hi</span></span> '
        '<span begin="0:02.000" end="0:03.000">world</span>'
        '</p></div></body></tt>'
    )
    plain, timed = parse_ttml(ttml)
    assert plain is not None
    assert timed is not None
    assert len(timed) == 1
    words = timed[0]["words"]
    assert len(words) == 2
    assert words[0]["start"] == 1000 and words[0]["end"] == 2000
    assert words[1]["text"] == "world"


def test_translation_cache_key_normalizes_identity():
    k1 = make_translation_cache_key("The Beatles", "Hey Jude!", "lrclib", "es", True, False, False)
    k2 = make_translation_cache_key("the   beatles", "hey jude", "lrclib", "es", True, False, False)
    assert k1 == k2


def test_suggestion_route_removed():
    app = create_app()
    with TestClient(app) as client:
        assert client.get("/suggestion?q=Imagine").status_code == 404
