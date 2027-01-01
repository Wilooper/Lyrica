"""Regression tests for audit B06 (LRCLIB retry) and B08 (upgrade docs)."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from src.sources.base_fetcher import (
    ProviderConnectError,
    ProviderHTTPError,
    ProviderRateLimited,
    ProviderTimeout,
)
from src.sources.lrclib_fetcher import LRCLIBFetcher

_ROOT = Path(__file__).resolve().parents[1]


class _Response:
    def __init__(self, status_code: int, payload: dict | None = None):
        self.status_code = status_code
        self._payload = payload or {}
        self.headers: dict[str, str] = {}

    def json(self):
        return self._payload


def _fetcher_with(script):
    """Build a fetcher whose http_get follows *script* (exceptions or responses)."""
    fetcher = LRCLIBFetcher()
    calls = {"count": 0}

    async def fake_http_get(url, **kwargs):
        calls["count"] += 1
        item = script[calls["count"] - 1]
        if isinstance(item, BaseException):
            raise item
        return item

    fetcher.http_get = fake_http_get
    return fetcher, calls


@pytest.mark.parametrize(
    "error,expected_exc",
    [
        (ProviderTimeout("read timed out"), ProviderTimeout),
        (ProviderConnectError("connection reset"), ProviderConnectError),
        (ProviderHTTPError(500), ProviderHTTPError),
        (ProviderHTTPError(503), ProviderHTTPError),
    ],
)
def test_b06_retries_timeouts_connection_errors_and_5xx(error, expected_exc):
    fetcher, calls = _fetcher_with([error, _Response(200, {"plainLyrics": "hello"})])
    result = asyncio.run(fetcher._get(None, {"track_name": "x", "artist_name": "y"}))
    assert result == {"plainLyrics": "hello"}
    assert calls["count"] == 2


@pytest.mark.parametrize(
    "status",
    [500, 502, 503],
)
def test_b06_retries_5xx_responses_when_http_get_returns_them(status):
    fetcher, calls = _fetcher_with([_Response(status), _Response(200, {"plainLyrics": "ok"})])
    result = asyncio.run(fetcher._get(None, {}))
    assert result == {"plainLyrics": "ok"}
    assert calls["count"] == 2


@pytest.mark.parametrize(
    "error,expected_exc",
    [
        (ProviderTimeout("still timing out"), ProviderTimeout),
        (ProviderConnectError("still down"), ProviderConnectError),
        (ProviderHTTPError(500), ProviderHTTPError),
    ],
)
def test_b06_retry_stops_after_two_attempts_and_raises_last_error(error, expected_exc):
    fetcher, calls = _fetcher_with([error, error])
    with pytest.raises(expected_exc):
        asyncio.run(fetcher._get(None, {}))
    assert calls["count"] == 2


def test_b06_does_not_retry_404():
    fetcher, calls = _fetcher_with([_Response(404), _Response(200, {"plainLyrics": "unused"})])
    assert asyncio.run(fetcher._get(None, {})) is None
    assert calls["count"] == 1


@pytest.mark.parametrize(
    "error,expected_exc",
    [
        (ProviderHTTPError(400), ProviderHTTPError),
        (ProviderHTTPError(401), ProviderHTTPError),
        (ProviderHTTPError(403), ProviderHTTPError),
        (ProviderRateLimited(retry_after=1.0), ProviderRateLimited),
    ],
)
def test_b06_does_not_retry_other_4xx(error, expected_exc):
    fetcher, calls = _fetcher_with([error, _Response(200, {"plainLyrics": "unused"})])
    with pytest.raises(expected_exc):
        asyncio.run(fetcher._get(None, {}))
    assert calls["count"] == 1


def test_b06_400_response_does_not_retry():
    fetcher, calls = _fetcher_with([_Response(400), _Response(200, {"plainLyrics": "unused"})])
    assert asyncio.run(fetcher._get(None, {})) is None
    assert calls["count"] == 1


def test_b08_upgrade_docs_describe_v2_lyrics_slash_and_ignored_flags():
    for rel in ("UPGRADING.md", "docs/UPGRADING.md"):
        text = (_ROOT / rel).read_text(encoding="utf-8")
        assert "/lyrics/" in text
        assert "v2 format" in text
        assert "not the v1" in text or "not v1" in text
        assert "word=true" in text
        assert "syllabus=true" in text
        assert "ignored" in text
