"""Regression tests for Unison wrong-song matching, Lrcmux 400, and subtitle verification."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from src.core.verifier import verify_result
from src.sources.lrcmux_fetcher import LrcmuxFetcher
from src.sources.unison_fetcher import UnisonFetcher
from src.validator import validate_lyrics_match


def test_lrcmux_omits_removed_musixmatch_sources_filter():
    fetcher = LrcmuxFetcher()
    fake_resp = MagicMock(status_code=404)
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, return_value=fake_resp) as mock_get:
        res = asyncio.run(fetcher.fetch("Arijit Singh", "Palat", timestamps=True, word_level=True))
    assert res is None
    call_kwargs = mock_get.call_args.kwargs
    assert "sources" not in call_kwargs["params"]
    assert call_kwargs["params"]["level"] == "word"


def test_unison_rejects_unrelated_candidate_and_does_not_echo_request():
    fetcher = UnisonFetcher()
    search_resp = MagicMock(
        status_code=200,
        json=lambda: {
            "data": [
                {
                    "id": 16100,
                    "song": 'Mangal Rang (From "Ramayana")',
                    "artist": "A.R. Rahman, Arijit Singh, Shreya Ghoshal",
                    "duration": 277,
                }
            ]
        },
    )
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, return_value=search_resp) as mock_get:
        res = asyncio.run(fetcher.fetch("Arijit Singh", "Palat", timestamps=True))
    assert res is None
    # Should never fetch lyrics for a rejected unrelated candidate.
    assert mock_get.call_count == 1


def test_unison_reports_provider_metadata_not_requested_names():
    fetcher = UnisonFetcher()
    search_resp = MagicMock(
        status_code=200,
        json=lambda: {
            "data": [
                {
                    "id": 99,
                    "song": "Palat - Tera Hero Idhar Hai",
                    "artist": "Arijit Singh",
                    "duration": 271,
                }
            ]
        },
    )
    ttml = (
        '<tt><body><div><p begin="0:01.000" end="0:04.000">'
        '<span begin="0:01.000" end="0:02.000">Palat</span> '
        '<span begin="0:02.000" end="0:04.000">tera hero</span>'
        "</p></div></body></tt>"
    )
    lyrics_resp = MagicMock(
        status_code=200,
        json=lambda: {
            "success": True,
            "data": {"lyrics": ttml, "artist": "Arijit Singh", "song": "Palat - Tera Hero Idhar Hai"},
        },
    )
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, side_effect=[search_resp, lyrics_resp]):
        res = asyncio.run(fetcher.fetch("Arijit Singh", "Palat", timestamps=True))
    assert res is not None
    assert res["title"] == "Palat - Tera Hero Idhar Hai"
    assert res["artist"] == "Arijit Singh"


def test_subtitle_prefix_accepts_soundtrack_titles_with_high_confidence():
    for title in ("Palat - Tera Hero Idhar Hai", "Palat (Tera Hero Idhar Hai)"):
        res = {
            "source": "lrclib",
            "artist": "Arijit Singh",
            "title": title,
            "lyrics": "Palat tera hero idhar hai\nPalat tera hero idhar hai",
            "hasTimestamps": True,
            "timed_lyrics": [{"id": "lrc_0", "text": "Palat tera hero idhar hai", "start_time": 1000, "end_time": 4000}],
        }
        v = verify_result("Arijit Singh", "Palat", res)
        assert v["valid"] is True
        assert v["accepted"] is True
        assert v["confidence"] >= 0.85, f"Expected high confidence for {title!r}, got {v['confidence']}"


def test_subtitle_prefix_does_not_falsely_match_different_words_or_songs():
    from src.validator import _is_subtitle_prefix

    for req, ret in (
        ("Star", "Starlight"),
        ("Hello", "Hello World"),
        ("Palat", 'Mangal Rang (From "Ramayana")'),
    ):
        assert _is_subtitle_prefix(ret, req) is False, f"Expected subtitle prefix False for {req!r} vs {ret!r}"

    m = validate_lyrics_match("Arijit Singh", "Palat", {"artist": "Arijit Singh", "title": 'Mangal Rang (From "Ramayana")'})
    assert m["valid"] is False


def test_better_lyrics_treats_anonymous_401_as_miss_and_raises_with_key(monkeypatch):
    import pytest
    from src.sources.base_fetcher import ProviderAuthError
    from src.sources.better_lyrics_fetcher import BetterLyricsFetcher

    fetcher = BetterLyricsFetcher()
    monkeypatch.delenv("BETTER_LYRICS_API_KEY", raising=False)
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, side_effect=ProviderAuthError(401, "HTTP 401")):
        assert asyncio.run(fetcher.fetch("Arijit Singh", "Palat")) is None

    monkeypatch.setenv("BETTER_LYRICS_API_KEY", "test-key")
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, side_effect=ProviderAuthError(401, "HTTP 401")):
        with pytest.raises(ProviderAuthError):
            asyncio.run(fetcher.fetch("Arijit Singh", "Palat"))


def test_etag_response_supports_weak_if_none_match():
    from types import SimpleNamespace
    from src.api.lyrics import _etag_response

    strong = '"abc123def456"'
    req = SimpleNamespace(headers={"if-none-match": f"W/{strong}"})
    resp = _etag_response(req, b'{"ok":true}', cache_label="HIT", etag=strong)
    assert resp.status_code == 304


def test_rate_limit_retry_after_is_at_least_one_second(monkeypatch):
    import time
    from collections import deque
    from types import SimpleNamespace
    import pytest
    from fastapi import HTTPException
    from src.api import deps

    monkeypatch.setattr(deps, "_ENABLED", True)
    monkeypatch.setattr(deps, "_LIMIT", 1)
    monkeypatch.setattr(deps, "_WINDOW", 60)
    monkeypatch.setattr(deps, "_get_redis_client", lambda: None)
    with deps._lock:
        deps._buckets.clear()
        # Simulate an entry expiring in 0.2s (would previously yield Retry-After: 0).
        deps._buckets["127.0.0.1"] = deque([time.time() - 59.8])
    req = SimpleNamespace(client=SimpleNamespace(host="127.0.0.1"), headers={})
    resp = SimpleNamespace(headers={})
    with pytest.raises(HTTPException) as exc_info:
        asyncio.run(deps.rate_limit(req, resp))
    assert exc_info.value.status_code == 429
    assert int(exc_info.value.headers["Retry-After"]) >= 1
    with deps._lock:
        deps._buckets.clear()
