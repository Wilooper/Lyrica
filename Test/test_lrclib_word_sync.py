"""
Test/test_lrclib_word_sync.py

Unit tests for the upgraded LRCLIB fetcher's sync levels:
  * word  — from ``lyricsfile`` (Lyricsfile YAML) when ``hasWordSync`` and
            ``word_level=True``
  * line  — from ``syncedLyrics`` (LRC)
  * plain — from ``plainLyrics``

Network is mocked at ``_get``; no real requests are made.
"""

from __future__ import annotations

import asyncio
import os
import sys
from unittest.mock import MagicMock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from src.sources.lrclib_fetcher import LRCLIBFetcher

_LYRICSFILE = (
    "version: '1.0'\n"
    "metadata:\n"
    "  title: Yellow\n"
    "  artist: Coldplay\n"
    "  duration_ms: 267000\n"
    "lines:\n"
    "- text: Look at the stars\n"
    "  start_ms: 33370\n"
    "  end_ms: 34667\n"
    "  words:\n"
    "  - text: 'Look '\n"
    "    start_ms: 33370\n"
    "  - text: 'at '\n"
    "    start_ms: 33803\n"
    "  - text: stars\n"
    "    start_ms: 34152\n"
    "- text: And everything you do\n"
    "  start_ms: 41810\n"
    "  end_ms: 43867\n"
    "  words:\n"
    "  - text: 'And '\n"
    "    start_ms: 41810\n"
    "  - text: 'everything '\n"
    "    start_ms: 42200\n"
    "  - text: do\n"
    "    start_ms: 43182\n"
)


def _record(**overrides):
    base = {
        "artistName": "Coldplay",
        "trackName": "Yellow",
        "albumName": "Parachutes",
        "duration": 267,
        "hasWordSync": False,
        "syncedLyrics": "[00:33.37]Look at the stars\n[00:36.16]Look how they shine for you",
        "plainLyrics": "Look at the stars\nLook how they shine for you",
        "lyricsfile": "",
        "instrumental": False,
    }
    base.update(overrides)
    return base


def _run(record, word_level, timestamps=True):
    fetcher = LRCLIBFetcher()

    async def fake_get(client, params):
        return record

    fetcher._get = fake_get
    return asyncio.run(
        fetcher._fetch_with_client(MagicMock(), "Coldplay", "Yellow", timestamps, word_level=word_level)
    )


def test_word_sync_from_lyricsfile():
    result = _run(_record(hasWordSync=True, lyricsfile=_LYRICSFILE), word_level=True)
    assert result is not None
    assert result["sync_level"] == "word"
    assert result["hasTimestamps"] is True
    timed = result["timed_lyrics"]
    assert len(timed) == 2
    first = timed[0]
    assert first["text"] == "Look at the stars"
    assert first["start_time"] == 33370
    assert first["end_time"] == 34667
    assert [w["text"] for w in first["words"]] == ["Look ", "at ", "stars"]
    # word end inferred from the next word's start
    assert first["words"][0]["start"] == 33370
    assert first["words"][0]["end"] == 33803
    # last word ends at the line end
    assert first["words"][2]["end"] == 34667


def test_word_sync_requires_word_level():
    # Without word_level, even a word-synced record returns line sync.
    result = _run(_record(hasWordSync=True, lyricsfile=_LYRICSFILE), word_level=False)
    assert result is not None
    assert result["sync_level"] == "line"
    assert all("words" not in line for line in result["timed_lyrics"])


def test_line_sync_when_no_word_sync():
    result = _run(_record(hasWordSync=False), word_level=True)
    assert result is not None
    assert result["sync_level"] == "line"
    assert result["timed_lyrics"][0]["start_time"] == 33370


def test_plain_only():
    result = _run(
        _record(syncedLyrics=None, plainLyrics="just plain text", hasWordSync=False),
        word_level=False,
        timestamps=False,
    )
    assert result is not None
    assert result["lyrics"] == "just plain text"
    assert result["hasTimestamps"] is False
    assert "sync_level" not in result


def test_word_sync_falls_back_when_lyricsfile_unparseable():
    result = _run(_record(hasWordSync=True, lyricsfile="not: [valid: yaml"), word_level=True)
    assert result is not None
    # Falls back to the line-synced LRC.
    assert result["sync_level"] == "line"
