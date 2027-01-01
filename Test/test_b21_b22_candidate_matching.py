"""Regression tests for B21 (page-derived artist metadata) and B22 (candidate ranking)."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from src.sources.genie_fetcher import GenieFetcher
from src.sources.lrc_red_fetcher import LrcRedFetcher
from src.sources.petitlyrics_fetcher import PetitLyricsFetcher
from src.sources.qqmusic_fetcher import QQMusicFetcher
from src.sources.utanet_fetcher import UtanetFetcher
from src.sources.vibe_fetcher import VibeFetcher

HTML_FIXTURES = Path(__file__).parent / "fixtures" / "providers" / "html"


class _Resp:
    status_code = 200

    def __init__(self, *, text: str = "", data=None):
        self.text = text
        self._data = data

    def json(self):
        if self._data is None:
            raise ValueError("not json")
        return self._data


# ---------------------------------------------------------------------------
# B21 — parse artist from the real saved search/song HTML, never echo request
# ---------------------------------------------------------------------------


def test_melon_artist_comes_from_saved_search_and_song_html():
    search_html = (HTML_FIXTURES / "melon_search.html").read_text(encoding="utf-8")
    song_html = (HTML_FIXTURES / "melon_song.html").read_text(encoding="utf-8")
    fetcher = UtanetFetcher()
    responses = [_Resp(text=search_html), _Resp(text=song_html)]

    with patch.object(fetcher, "http_get", new_callable=AsyncMock, side_effect=responses):
        result = asyncio.run(fetcher.fetch("Not The Real Artist", "Yellow"))

    assert result is not None
    assert result["source"] == "melon"
    assert result["artist"] == "Coldplay"
    assert result["artist"] != "Not The Real Artist"
    assert result["title"] == "Yellow"


def test_melon_falls_back_to_song_page_artist_when_search_row_has_none():
    song_html = (HTML_FIXTURES / "melon_song.html").read_text(encoding="utf-8")
    search_html = (
        '<html><body><a href="javascript:melon.link.goSongDetail(\'2264460\');">'
        "Yellow</a></body></html>"
    )
    fetcher = UtanetFetcher()
    responses = [_Resp(text=search_html), _Resp(text=song_html)]

    with patch.object(fetcher, "http_get", new_callable=AsyncMock, side_effect=responses):
        result = asyncio.run(fetcher.fetch("Requested Name", "Yellow"))

    assert result is not None
    assert result["artist"] == "Coldplay"
    assert result["artist"] != "Requested Name"


def test_petitlyrics_artist_comes_from_saved_search_html():
    search_html = (HTML_FIXTURES / "petitlyrics_search.html").read_text(encoding="utf-8")
    song_html = (HTML_FIXTURES / "petitlyrics_song.html").read_text(encoding="utf-8")
    fetcher = PetitLyricsFetcher()
    responses = [_Resp(text=search_html), _Resp(text=song_html)]

    with patch.object(fetcher, "http_get", new_callable=AsyncMock, side_effect=responses):
        result = asyncio.run(fetcher.fetch("Not Kenshi", "Lemon"))

    assert result is not None
    assert result["source"] == "petitlyrics"
    assert result["artist"] == "米津玄師"
    assert result["artist"] != "Not Kenshi"
    assert result["title"] == "Lemon"


def test_petitlyrics_falls_back_to_song_page_artist_when_search_row_has_none():
    song_html = (HTML_FIXTURES / "petitlyrics_song.html").read_text(encoding="utf-8")
    search_html = '<a href="/lyrics/2727903"><span class="lyrics-list-title">Lemon</span></a>'
    fetcher = PetitLyricsFetcher()
    responses = [_Resp(text=search_html), _Resp(text=song_html)]

    with patch.object(fetcher, "http_get", new_callable=AsyncMock, side_effect=responses):
        result = asyncio.run(fetcher.fetch("Requested Name", "Lemon"))

    assert result is not None
    assert result["artist"] == "米津玄師"
    assert result["artist"] != "Requested Name"


# ---------------------------------------------------------------------------
# B22 — rank/check search candidates before fetching lyrics
# ---------------------------------------------------------------------------


def test_lrc_red_prefers_matching_candidate_before_fetching_lyrics():
    fetcher = LrcRedFetcher()
    requested_urls: list[str] = []

    async def handler(url, **kwargs):
        requested_urls.append(url)
        if "search.json" in url:
            return _Resp(data={"hits": [
                {"isrc": "BAD1", "title": "Completely Different", "artist": "Someone Else"},
                {"isrc": "GOOD1", "title": "Requested Song", "artist": "Requested Artist"},
            ]})
        if "BAD1" in url:
            return _Resp(data={"lyrics": {"lines": [{"text": "wrong lyrics line", "begin": 1.0, "end": 2.0}]}})
        if "GOOD1" in url:
            return _Resp(data={"lyrics": {"lines": [
                {"text": "Correct line one", "begin": 1.0, "end": 2.0},
                {"text": "Correct line two", "begin": 2.0, "end": 3.0},
            ]}})
        return _Resp()
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, side_effect=handler):
        result = asyncio.run(fetcher.fetch("Requested Artist", "Requested Song"))

    assert result is not None
    assert result["song_id"] == "GOOD1"
    assert result["title"] == "Requested Song"
    assert "Correct line one" in result["lyrics"]
    assert not any("BAD1" in url for url in requested_urls)


def test_genie_prefers_matching_candidate_before_fetching_lyrics():
    fetcher = GenieFetcher()
    requested_urls: list[str] = []
    search_html = (
        '<table>'
        '<tr class="list" songid="111">'
        '<a class="title ellipsis" title="Completely Different">Completely Different</a>'
        '<a class="artist ellipsis">Someone Else</a></tr>'
        '<tr class="list" songid="222">'
        '<a class="title ellipsis" title="Requested Song">Requested Song</a>'
        '<a class="artist ellipsis">Requested Artist</a></tr>'
        "</table>"
    )

    async def handler(url, **kwargs):
        requested_urls.append(url)
        if "searchSong" in url:
            return _Resp(text=search_html)
        if "xgnm=111" in url:
            return _Resp(text='<pre id="pLyrics"><p>wrong lyrics line</p></pre>')
        if "xgnm=222" in url:
            return _Resp(text='<pre id="pLyrics"><p>Correct line one</p><p>Correct line two</p></pre>')
        return _Resp()
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, side_effect=handler):
        result = asyncio.run(fetcher.fetch("Requested Artist", "Requested Song"))

    assert result is not None
    assert result["song_id"] == "222"
    assert result["artist"] == "Requested Artist"
    assert "Correct line one" in result["lyrics"]
    assert not any("xgnm=111" in url for url in requested_urls)


def test_qqmusic_prefers_matching_candidate_before_fetching_lyrics():
    fetcher = QQMusicFetcher()
    requested_urls: list[str] = []

    async def handler(url, **kwargs):
        params = kwargs.get("params") or {}
        requested_urls.append(f"{url}?{params.get('songmid', '')}")
        if "smartbox_new" in url:
            payload = {"data": {"song": {"itemlist": [
                {"mid": "bad1", "name": "Completely Different", "singer": "Someone Else"},
                {"mid": "good1", "name": "Requested Song", "singer": "Requested Artist"},
            ]}}}
            return _Resp(text=json.dumps(payload), data=payload)
        if params.get("songmid") == "bad1":
            return _Resp(data={"lyric": "[00:01.00]wrong lyrics line"})
        if params.get("songmid") == "good1":
            return _Resp(data={"lyric": "[00:01.00]Correct line one\n[00:03.00]Correct line two"})
        return _Resp()
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, side_effect=handler):
        result = asyncio.run(fetcher.fetch("Requested Artist", "Requested Song"))

    assert result is not None
    assert result["song_id"] == "good1"
    assert result["artist"] == "Requested Artist"
    assert "Correct line one" in result["lyrics"]
    assert not any(url.endswith("?bad1") for url in requested_urls)


def test_vibe_prefers_matching_candidate_before_fetching_lyrics():
    fetcher = VibeFetcher()
    requested_urls: list[str] = []
    search_xml = (
        "<tracks>"
        "<track><trackId>111</trackId><trackTitle>Completely Different</trackTitle>"
        "<artistName>Someone Else</artistName></track>"
        "<track><trackId>222</trackId><trackTitle>Requested Song</trackTitle>"
        "<artistName>Requested Artist</artistName></track>"
        "</tracks>"
    )

    async def handler(url, **kwargs):
        requested_urls.append(url)
        if "search/track" in url:
            return _Resp(text=search_xml)
        if "/lyric/111" in url:
            return _Resp(text="<lyric><![CDATA[1.0|wrong lyrics line]]></lyric>")
        if "/lyric/222" in url:
            return _Resp(text="<lyric><![CDATA[1.0|Correct line one#3.0|Correct line two]]></lyric>")
        return _Resp()
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, side_effect=handler):
        result = asyncio.run(fetcher.fetch("Requested Artist", "Requested Song"))

    assert result is not None
    assert result["song_id"] == "222"
    assert result["artist"] == "Requested Artist"
    assert "Correct line one" in result["lyrics"]
    assert not any("/lyric/111" in url for url in requested_urls)


def test_petitlyrics_prefers_matching_candidate_before_fetching_lyrics():
    fetcher = PetitLyricsFetcher()
    requested_urls: list[str] = []
    search_html = (
        '<table>'
        '<tr><td><a href="/lyrics/111"><span class="lyrics-list-title">Completely Different</span></a>'
        '<br><a href="/lyrics/artist/1"><span class="lyrics-list-artist">Someone Else</span></a></td></tr>'
        '<tr><td><a href="/lyrics/222"><span class="lyrics-list-title">Requested Song</span></a>'
        '<br><a href="/lyrics/artist/2"><span class="lyrics-list-artist">Requested Artist</span></a></td></tr>'
        "</table>"
    )

    async def handler(url, **kwargs):
        requested_urls.append(url)
        if "search_lyrics" in url:
            return _Resp(text=search_html)
        if url.endswith("/lyrics/111"):
            return _Resp(text='<canvas id="lyrics">wrong lyrics line</canvas>')
        if url.endswith("/lyrics/222"):
            return _Resp(text='<canvas id="lyrics">Correct line one\nCorrect line two</canvas>')
        return _Resp()
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, side_effect=handler):
        result = asyncio.run(fetcher.fetch("Requested Artist", "Requested Song"))

    assert result is not None
    assert result["song_id"] == "222"
    assert result["artist"] == "Requested Artist"
    assert "Correct line one" in result["lyrics"]
    assert not any(url.endswith("/lyrics/111") for url in requested_urls)


def test_melon_prefers_matching_candidate_before_fetching_lyrics():
    fetcher = UtanetFetcher()
    requested_urls: list[str] = []
    search_html = (
        "<table>"
        '<tr><td><a href="javascript:melon.link.goSongDetail(\'111\');" class="fc_gray" '
        'title="Completely Different">Completely Different</a></td>'
        '<td><div id="artistName"><a href="javascript:melon.link.goArtistDetail(\'1\')">'
        "Someone Else</a></div></td></tr>"
        '<tr><td><a href="javascript:melon.link.goSongDetail(\'222\');" class="fc_gray" '
        'title="Requested Song">Requested Song</a></td>'
        '<td><div id="artistName"><a href="javascript:melon.link.goArtistDetail(\'2\')">'
        "Requested Artist</a></div></td></tr>"
        "</table>"
    )

    async def handler(url, **kwargs):
        requested_urls.append(url)
        if "search" in url:
            return _Resp(text=search_html)
        if "songId=111" in url:
            return _Resp(text='<div class="lyric">wrong lyrics line</div>')
        if "songId=222" in url:
            return _Resp(
                text=(
                    '<div class="song_name">Requested Song</div>'
                    '<div class="artist"><a class="artist_name"><span>Requested Artist</span></a></div>'
                    '<div class="lyric">Correct line one<br>Correct line two</div>'
                )
            )
        return _Resp()
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, side_effect=handler):
        result = asyncio.run(fetcher.fetch("Requested Artist", "Requested Song"))

    assert result is not None
    assert result["song_id"] == "222"
    assert result["artist"] == "Requested Artist"
    assert "Correct line one" in result["lyrics"]
    assert not any("songId=111" in url for url in requested_urls)


def test_lrc_red_skips_lyrics_when_all_identifiable_candidates_mismatch():
    fetcher = LrcRedFetcher()
    requested_urls: list[str] = []

    async def handler(url, **kwargs):
        requested_urls.append(url)
        if "search.json" in url:
            return _Resp(data={"hits": [
                {"isrc": "BAD1", "title": "Blank Space", "artist": "Taylor Swift"},
                {"isrc": "BAD2", "title": "Shape of You", "artist": "Ed Sheeran"},
            ]})
        return _Resp(data={"lyrics": {"lines": [{"text": "wrong lyrics line", "begin": 1.0, "end": 2.0}]}})
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, side_effect=handler):
        result = asyncio.run(fetcher.fetch("Requested Artist", "Requested Song"))

    assert result is None
    assert len(requested_urls) == 1
