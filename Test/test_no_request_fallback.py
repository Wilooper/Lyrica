"""Verify Kugou, LRCMux, Unison, and Apple Music never fall back to requested artist/title."""

from __future__ import annotations

import asyncio
import base64
import zlib
from unittest.mock import AsyncMock, MagicMock, patch

from src.core.verifier import verify_result
from src.sources.kugou_fetcher import _KRC_HEADER, _KRC_XOR_KEY, KugouFetcher, _xor_decrypt
from src.sources.lrcmux_fetcher import LrcmuxFetcher
from src.sources.unison_fetcher import UnisonFetcher


def _make_krc_b64(text: str) -> str:
    return base64.b64encode(_KRC_HEADER + _xor_decrypt(zlib.compress(text.encode("utf-8")), _KRC_XOR_KEY)).decode()


def test_kugou_missing_metadata_not_echoed_and_rejected():
    fetcher = KugouFetcher()
    krc = "[0,2000]<0,500,0>Hello <500,500,0>world\n"
    resp = MagicMock(status_code=200, text="", json=lambda: {"content": _make_krc_b64(krc)})
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, return_value=resp):
        res = asyncio.run(fetcher._download_lyrics("1", "key", "Coldplay", "Yellow", {"songId": "s1"}))
    assert res is not None
    assert res["artist"] == ""
    assert res["title"] == ""
    assert verify_result("Coldplay", "Yellow", res)["accepted"] is False


def test_lrcmux_missing_metadata_not_echoed_and_rejected():
    fetcher = LrcmuxFetcher()
    resp = MagicMock(
        status_code=200,
        json=lambda: {"lines": [{"text": "Look at the stars", "start": 1000, "end": 3000}], "track": {}, "meta": {}},
    )
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, return_value=resp):
        res = asyncio.run(fetcher.fetch("Coldplay", "Yellow", timestamps=True))
    assert res is not None
    assert res["artist"] == ""
    assert res["title"] == ""
    assert verify_result("Coldplay", "Yellow", res)["accepted"] is False


def test_unison_fetch_by_id_missing_metadata_not_echoed_and_rejected():
    fetcher = UnisonFetcher()
    ttml = '<tt><body><div><p begin="0:01.000" end="0:03.000">Look at the stars</p></div></body></tt>'
    resp = MagicMock(status_code=200, json=lambda: {"success": True, "data": {"lyrics": ttml}})
    with patch.object(fetcher, "http_get", new_callable=AsyncMock, return_value=resp):
        res = asyncio.run(fetcher.fetch_by_id("123", artist="Coldplay", song="Yellow"))
    assert res is not None
    assert res["artist"] == ""
    assert res["title"] == ""
    assert verify_result("Coldplay", "Yellow", res)["accepted"] is False


def test_apple_music_source_has_no_request_metadata_fallback():
    import pathlib

    src = pathlib.Path("src/sources/apple_music_fetcher.py").read_text(encoding="utf-8")
    assert 'matched_song.get("artistName", artist)' not in src
    assert 'matched_song.get("name", song)' not in src


def test_meta_aredis_status_runs_off_event_loop():
    import threading
    from src.api import meta

    caller_tid = threading.get_ident()
    seen: list[int] = []

    def fake_status():
        seen.append(threading.get_ident())
        return "connected"

    with patch.object(meta, "redis_status", side_effect=fake_status):
        state = asyncio.run(meta.aredis_status())
    assert state == "connected"
    assert seen and seen[0] != caller_tid
