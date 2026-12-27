"""Wave 2 Group E — Shared Provider Tests (Issue 38).

One parametrized shared test suite covering every registered provider in
``ALL_FETCHERS`` (``src/sources/__init__.py``). Makes NO live network calls.

Scenarios tested:
1. Wrong song      — provider returns "Taylor Swift" - "Blank Space" for "Coldplay" - "Yellow"
                     (must either return None or be rejected by verify_result()).
2. Other script    — cross-script mismatch (Hindi/Punjabi/Tamil/Korean vs unrelated Latin/other-script).
3. Missing metadata— result missing artist or title must be rejected by verify_result().
4. HTML garbage    — upstream returns ``<html><body>502 Bad Gateway</body></html>`` with HTTP 200;
                     fetch_outcome() must return status == "error".
5. Timeout         — http_get / http_post raises ProviderTimeout; fetch_outcome() must return status == "error".
6. HTTP 429        — http_get / http_post raises ProviderRateLimited; fetch_outcome() must return status == "error".
7. Broken JSON     — upstream returns ``"{not valid json"`` with HTTP 200; fetch_outcome() must return status == "error".
8. Multilingual    — Hindi (पालट, केसरिया), Punjabi (ਕਾਲਾ ਚਸ਼ਮਾ), Tamil (கண்ணம்மா),
                     and Korean (사랑했다) titles in normalize_identity() and matching checks.
"""

from __future__ import annotations

import asyncio
import base64
import zlib
from unittest.mock import AsyncMock

import httpx
import pytest

from src.core.normalizer import normalize_identity, normalize_text
from src.core.verifier import verify_result
from src.sources import ALL_FETCHERS
from src.sources.base_fetcher import (
    ProviderRateLimited,
    ProviderTimeout,
)
from src.validator import validate_lyrics_match

_PROVIDER_NAMES = sorted(ALL_FETCHERS.keys())

_WRONG_ARTIST = "Taylor Swift"
_WRONG_TITLE = "Blank Space"
_WRONG_LYRICS = "Nice to meet you, where you been\nI could show you incredible things"
_HTML_GARBAGE = "<html><body>502 Bad Gateway</body></html>"
_BROKEN_JSON = "{not valid json"


def _make_response(
    url: str,
    *,
    status_code: int = 200,
    text: str | None = None,
    json_data=None,
    headers: dict[str, str] | None = None,
) -> httpx.Response:
    req = httpx.Request("GET", url)
    hdrs = dict(headers or {})
    if json_data is not None:
        return httpx.Response(status_code=status_code, json=json_data, headers=hdrs, request=req)
    return httpx.Response(status_code=status_code, text=text or "", headers=hdrs, request=req)


def _encode_krc(krc_text: str) -> str:
    key = bytes([0x40, 0x47, 0x61, 0x77, 0x5E, 0x32, 0x74, 0x47, 0x51, 0x36, 0x31, 0x2D, 0xCE, 0xD2, 0x6E, 0x69])
    compressed = zlib.compress(krc_text.encode("utf-8"))
    xored = bytes(b ^ key[i % len(key)] for i, b in enumerate(compressed))
    return base64.b64encode(b"krc1" + xored).decode("ascii")


def _wrong_song_handler(name: str):
    """Return an async (url, **kwargs) mock returning Taylor Swift - Blank Space."""
    ttml_wrong = (
        '<tt xmlns="http://www.w3.org/ns/ttml"><body><div>'
        '<p begin="00:00:01.000" end="00:00:04.000">Nice to meet you, where you been</p>'
        '<p begin="00:00:04.000" end="00:00:08.000">I could show you incredible things</p>'
        "</div></body></tt>"
    )
    lrc_wrong = "[00:01.00]Nice to meet you, where you been\n[00:04.00]I could show you incredible things"
    krc_wrong = "[1000,3000]<1000,500,0>Nice <1500,500,0>to <2000,500,0>meet <2500,500,0>you\n"

    async def handler(url: str, **kwargs) -> httpx.Response:
        if name == "lrclib":
            return _make_response(
                url,
                json_data={
                    "id": 999,
                    "artistName": _WRONG_ARTIST,
                    "trackName": _WRONG_TITLE,
                    "albumName": "1989",
                    "duration": 231,
                    "plainLyrics": _WRONG_LYRICS,
                    "syncedLyrics": lrc_wrong,
                },
            )
        if name == "lrcmux":
            return _make_response(
                url,
                json_data={
                    "track": {"artist": _WRONG_ARTIST, "title": _WRONG_TITLE, "duration": 231},
                    "meta": {"level": "line"},
                    "lines": [
                        {"text": "Nice to meet you, where you been", "start": 1000, "end": 4000},
                        {"text": "I could show you incredible things", "start": 4000, "end": 8000},
                    ],
                },
            )
        if name == "genius":
            if "api.genius.com/search" in url or "api/search/multi" in url:
                hit = {
                    "type": "song",
                    "result": {
                        "id": 123,
                        "url": "https://genius.com/taylor-swift-blank-space-lyrics",
                        "title": _WRONG_TITLE,
                        "primary_artist": {"name": _WRONG_ARTIST},
                    },
                }
                if "api/search/multi" in url:
                    return _make_response(
                        url,
                        json_data={"response": {"sections": [{"type": "song", "hits": [hit]}]}},
                    )
                return _make_response(url, json_data={"response": {"hits": [hit]}})
            html = (
                '<html><body><div data-lyrics-container="true">'
                "Nice to meet you, where you been<br/>"
                "I could show you incredible things"
                "</div></body></html>"
            )
            return _make_response(url, text=html)
        if name == "kugou":
            if "mobileservice.kugou.com" in url:
                return _make_response(
                    url,
                    json_data={
                        "data": {
                            "info": [
                                {
                                    "hash": "abc123",
                                    "filename": _WRONG_TITLE,
                                    "singername": _WRONG_ARTIST,
                                    "duration": 231,
                                }
                            ]
                        }
                    },
                )
            if "krcs.kugou.com" in url:
                return _make_response(
                    url,
                    json_data={"candidates": [{"id": "1", "accesskey": "k1"}]},
                )
            return _make_response(url, json_data={"content": _encode_krc(krc_wrong)})
        if name == "better_lyrics":
            # Better Lyrics API echoes no artist/title metadata; it only returns lyrics/ttml.
            return _make_response(url, json_data={"ttml": ttml_wrong, "songId": "bl-wrong"})
        if name == "lrc_red":
            if "search.json" in url:
                return _make_response(
                    url,
                    json_data={
                        "hits": [
                            {
                                "isrc": "USCJY1431309",
                                "artist": _WRONG_ARTIST,
                                "title": _WRONG_TITLE,
                                "duration": 231,
                            }
                        ]
                    },
                )
            return _make_response(
                url,
                json_data={
                    "lyrics": {
                        "lines": [
                            {"text": "Nice to meet you, where you been", "begin": 1.0, "end": 4.0},
                            {"text": "I could show you incredible things", "begin": 4.0, "end": 8.0},
                        ]
                    }
                },
            )
        if name == "ytmusic":
            if url.endswith("/search"):
                return _make_response(
                    url,
                    json_data={
                        "contents": {
                            "tabbedSearchResultsRenderer": {
                                "tabs": [
                                    {
                                        "tabRenderer": {
                                            "content": {
                                                "sectionListRenderer": {
                                                    "contents": [
                                                        {
                                                            "musicCardShelfRenderer": {
                                                                "videoId": "vid123",
                                                                "title": {"runs": [{"text": _WRONG_TITLE}]},
                                                                "subtitle": {
                                                                    "runs": [
                                                                        {"text": "Song"},
                                                                        {"text": " • "},
                                                                        {"text": _WRONG_ARTIST},
                                                                    ]
                                                                },
                                                            }
                                                        }
                                                    ]
                                                }
                                            }
                                        }
                                    }
                                ]
                            }
                        }
                    },
                )
            if url.endswith("/next"):
                return _make_response(
                    url,
                    json_data={
                        "contents": {
                            "singleColumnMusicWatchNextResultsRenderer": {
                                "tabbedRenderer": {
                                    "watchNextTabbedResultsRenderer": {
                                        "tabs": [
                                            {
                                                "tabRenderer": {
                                                    "title": "Lyrics",
                                                    "endpoint": {"browseEndpoint": {"browseId": "MPLYt_1"}},
                                                }
                                            }
                                        ]
                                    }
                                }
                            }
                        }
                    },
                )
            return _make_response(
                url,
                json_data={
                    "contents": {
                        "sectionListRenderer": {
                            "contents": [
                                {
                                    "musicDescriptionShelfRenderer": {
                                        "description": {"runs": [{"text": _WRONG_LYRICS}]}
                                    }
                                }
                            ]
                        }
                    }
                },
            )
        if name == "qqmusic":
            if "smartbox_new.fcg" in url:
                return _make_response(
                    url,
                    json_data={
                        "data": {
                            "song": {
                                "itemlist": [
                                    {"mid": "m1", "name": _WRONG_TITLE, "singer": _WRONG_ARTIST}
                                ]
                            }
                        }
                    },
                )
            return _make_response(url, json_data={"lyric": lrc_wrong})
        if name == "kuwo":
            if "search.kuwo.cn" in url:
                return _make_response(
                    url,
                    json_data={
                        "abslist": [
                            {
                                "DC_TARGETID": "101",
                                "SONGNAME": _WRONG_TITLE,
                                "ARTIST": _WRONG_ARTIST,
                                "DURATION": "231",
                            }
                        ]
                    },
                )
            return _make_response(
                url,
                json_data={
                    "data": {
                        "lrclist": [
                            {"lineLyric": "Nice to meet you, where you been", "time": "1.0"},
                            {"lineLyric": "I could show you incredible things", "time": "4.0"},
                        ]
                    }
                },
            )
        if name == "petitlyrics":
            if "search_lyrics" in url:
                return _make_response(url, text=f'<a href="/lyrics/99">{_WRONG_TITLE}</a>')
            return _make_response(url, text=f'<canvas id="lyrics">{_WRONG_LYRICS}</canvas>')
        if name == "vibe":
            if "search/track" in url:
                return _make_response(
                    url,
                    text=(
                        f"<track><trackId>55</trackId>"
                        f"<trackTitle>{_WRONG_TITLE}</trackTitle>"
                        f"<artistName>{_WRONG_ARTIST}</artistName></track>"
                    ),
                )
            return _make_response(
                url,
                text=(
                    "<lyric><![CDATA["
                    "1.0|Nice to meet you, where you been#"
                    "4.0|I could show you incredible things"
                    "]]></lyric>"
                ),
            )
        if name == "lyricsovh":
            if "/suggest/" in url:
                return _make_response(
                    url,
                    json_data={
                        "data": [{"title": _WRONG_TITLE, "artist": {"name": _WRONG_ARTIST}}]
                    },
                )
            return _make_response(url, json_data={"lyrics": _WRONG_LYRICS})
        if name == "genie":
            if "searchSong" in url:
                return _make_response(
                    url,
                    text=(
                        '<tr class="list" songid="77">'
                        f'<a class="title ellipsis" title="{_WRONG_TITLE}">{_WRONG_TITLE}</a>'
                        f'<a class="artist ellipsis">{_WRONG_ARTIST}</a>'
                        "</tr>"
                    ),
                )
            return _make_response(
                url,
                text=f'<pre id="pLyrics"><p>{_WRONG_LYRICS}</p></pre>',
            )
        if name == "unison":
            if "/search" in url:
                return _make_response(
                    url,
                    json_data={
                        "data": [
                            {
                                "id": "u1",
                                "artist": _WRONG_ARTIST,
                                "title": _WRONG_TITLE,
                                "duration": 231,
                            }
                        ]
                    },
                )
            return _make_response(
                url,
                json_data={
                    "success": True,
                    "data": {
                        "artist": _WRONG_ARTIST,
                        "title": _WRONG_TITLE,
                        "lyrics": ttml_wrong,
                    },
                },
            )
        return _make_response(url, status_code=404)

    return handler


# ---------------------------------------------------------------------------
# 1. Wrong song
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("provider", _PROVIDER_NAMES)
def test_wrong_song_rejected_or_none(provider, monkeypatch):
    fetcher = ALL_FETCHERS[provider]
    handler = _wrong_song_handler(provider)
    monkeypatch.setattr(fetcher, "http_get", AsyncMock(side_effect=handler))
    monkeypatch.setattr(fetcher, "http_post", AsyncMock(side_effect=handler))

    outcome = asyncio.run(fetcher.fetch_outcome("Coldplay", "Yellow", timestamps=True))
    if outcome.status == "not_found":
        return
    assert outcome.status == "found", f"{provider}: unexpected status={outcome.status} err={outcome.error}"
    verdict = verify_result("Coldplay", "Yellow", outcome.data)
    assert not verdict["valid"], (
        f"{provider}: wrong song was ACCEPTED (artist={outcome.data.get('artist')!r}, "
        f"title={outcome.data.get('title')!r}, confidence={verdict['confidence']})"
    )


# ---------------------------------------------------------------------------
# 2. Other script (cross-script mismatch)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize(
    "req_artist,req_song,ret_artist,ret_song,expect_valid",
    [
        ("Arijit Singh", "केसरिया", "Taylor Swift", "Blank Space", False),
        ("Diljit Dosanjh", "ਕਾਲਾ ਚਸ਼ਮਾ", "Ed Sheeran", "Shape of You", False),
        ("Anirudh", "கண்ணம்மா", "Coldplay", "Yellow", False),
        ("BTS", "사랑했다", "Drake", "God's Plan", False),
        ("Arijit Singh", "Kesariya", "Taylor Swift", "केसरिया", False),
        # Same artist, cross-script title -> allowed with script_mismatch flag
        ("Arijit Singh", "Kesariya", "Arijit Singh", "केसरिया", True),
        ("BTS", "Spring Day", "BTS", "봄날", True),
    ],
)
def test_cross_script_verification(req_artist, req_song, ret_artist, ret_song, expect_valid):
    result = {
        "source": "test",
        "artist": ret_artist,
        "title": ret_song,
        "lyrics": "Some valid lyrics line one\nSome valid lyrics line two",
        "duration_ms": 210_000,
    }
    if expect_valid:
        # Cross-script requires artist match AND duration or alias (Issue 4).
        assert verify_result(req_artist, req_song, result)["valid"] is False
        verdict = verify_result(req_artist, req_song, result, expected_duration_ms=210_000)
    else:
        verdict = verify_result(req_artist, req_song, result)
    assert verdict["valid"] is expect_valid, (
        f"({req_artist!r}, {req_song!r}) vs ({ret_artist!r}, {ret_song!r}): "
        f"got valid={verdict['valid']}, reason={verdict['reason']}"
    )
    if expect_valid:
        assert verdict["script_mismatch"] is True


# ---------------------------------------------------------------------------
# 3. Missing metadata
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("provider", _PROVIDER_NAMES)
@pytest.mark.parametrize("missing_field", ["artist", "title", "both"])
def test_missing_metadata_rejected(provider, missing_field):
    result = {
        "source": provider,
        "artist": "" if missing_field in ("artist", "both") else "Coldplay",
        "title": "" if missing_field in ("title", "both") else "Yellow",
        "lyrics": "Look at the stars\nLook how they shine for you",
    }
    verdict = verify_result("Coldplay", "Yellow", result)
    assert not verdict["valid"], f"{provider}: missing {missing_field} was accepted!"


# ---------------------------------------------------------------------------
# 4. HTML page garbage (HTTP 200)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("provider", _PROVIDER_NAMES)
def test_html_garbage_returns_error(provider, monkeypatch):
    fetcher = ALL_FETCHERS[provider]

    async def handler(url: str, **kwargs) -> httpx.Response:
        return _make_response(url, status_code=200, text=_HTML_GARBAGE, headers={"Content-Type": "text/html"})

    monkeypatch.setattr(fetcher, "http_get", AsyncMock(side_effect=handler))
    monkeypatch.setattr(fetcher, "http_post", AsyncMock(side_effect=handler))

    outcome = asyncio.run(fetcher.fetch_outcome("Coldplay", "Yellow", timestamps=True))
    assert outcome.status == "error", (
        f"{provider}: expected status='error' for HTML 200 garbage, got status={outcome.status!r}"
    )


# ---------------------------------------------------------------------------
# 5. Timeout (ProviderTimeout)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("provider", _PROVIDER_NAMES)
def test_timeout_returns_error(provider, monkeypatch):
    fetcher = ALL_FETCHERS[provider]
    monkeypatch.setattr(fetcher, "http_get", AsyncMock(side_effect=ProviderTimeout("upstream timed out")))
    monkeypatch.setattr(fetcher, "http_post", AsyncMock(side_effect=ProviderTimeout("upstream timed out")))

    outcome = asyncio.run(fetcher.fetch_outcome("Coldplay", "Yellow", timestamps=True))
    assert outcome.status == "error", (
        f"{provider}: expected status='error' on ProviderTimeout, got status={outcome.status!r}"
    )


# ---------------------------------------------------------------------------
# 6. HTTP 429 (ProviderRateLimited)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("provider", _PROVIDER_NAMES)
def test_rate_limited_returns_error(provider, monkeypatch):
    fetcher = ALL_FETCHERS[provider]
    monkeypatch.setattr(fetcher, "http_get", AsyncMock(side_effect=ProviderRateLimited(retry_after=5.0)))
    monkeypatch.setattr(fetcher, "http_post", AsyncMock(side_effect=ProviderRateLimited(retry_after=5.0)))

    outcome = asyncio.run(fetcher.fetch_outcome("Coldplay", "Yellow", timestamps=True))
    assert outcome.status == "error", (
        f"{provider}: expected status='error' on ProviderRateLimited, got status={outcome.status!r}"
    )


# ---------------------------------------------------------------------------
# 7. Broken JSON (HTTP 200)
# ---------------------------------------------------------------------------
@pytest.mark.parametrize("provider", _PROVIDER_NAMES)
def test_broken_json_returns_error(provider, monkeypatch):
    fetcher = ALL_FETCHERS[provider]

    async def handler(url: str, **kwargs) -> httpx.Response:
        return _make_response(url, status_code=200, text=_BROKEN_JSON, headers={"Content-Type": "application/json"})

    monkeypatch.setattr(fetcher, "http_get", AsyncMock(side_effect=handler))
    monkeypatch.setattr(fetcher, "http_post", AsyncMock(side_effect=handler))

    outcome = asyncio.run(fetcher.fetch_outcome("Coldplay", "Yellow", timestamps=True))
    assert outcome.status == "error", (
        f"{provider}: expected status='error' for broken JSON, got status={outcome.status!r}"
    )


# ---------------------------------------------------------------------------
# 8. Multilingual titles (combining marks must not collide or strip away)
# ---------------------------------------------------------------------------
_MULTILINGUAL_CASES = [
    ("Arijit Singh", "पालट", "पलट"),       # Hindi Devanagari (vowel sign ा)
    ("Arijit Singh", "केसरिया", "कसरय"),     # Hindi Devanagari (vowel signs े, ि, ा)
    ("Badshah", "ਕਾਲਾ ਚਸ਼ਮਾ", "ਕਲ ਚਸਮ"),    # Punjabi Gurmukhi
    ("Anirudh", "கண்ணம்மா", "கணணமம"),       # Tamil
    ("iKON", "사랑했다", "사랑해"),           # Korean Hangul
]


@pytest.mark.parametrize("artist,title,stripped_title", _MULTILINGUAL_CASES)
def test_multilingual_normalize_identity_preserves_marks(artist, title, stripped_title):
    norm_full = normalize_text(title)
    norm_stripped = normalize_text(stripped_title)
    assert norm_full, f"normalize_text({title!r}) became empty"
    assert norm_full != norm_stripped, (
        f"Combining marks stripped/collided: {title!r} -> {norm_full!r} == {stripped_title!r} -> {norm_stripped!r}"
    )

    id_full = normalize_identity(artist, title)
    id_stripped = normalize_identity(artist, stripped_title)
    assert id_full != id_stripped, (
        f"normalize_identity collided for {title!r} vs {stripped_title!r}: {id_full!r}"
    )


@pytest.mark.parametrize("artist,title,_stripped", _MULTILINGUAL_CASES)
def test_multilingual_exact_match_accepted(artist, title, _stripped):
    result = {
        "source": "test",
        "artist": artist,
        "title": title,
        "lyrics": f"{title}\n{title} lyrics line two",
    }
    match = validate_lyrics_match(artist, title, result)
    assert match["valid"], f"Exact multilingual match failed for {artist!r} - {title!r}: {match['reason']}"
    verdict = verify_result(artist, title, result)
    assert verdict["valid"], f"verify_result rejected exact multilingual match for {artist!r} - {title!r}: {verdict['reason']}"
