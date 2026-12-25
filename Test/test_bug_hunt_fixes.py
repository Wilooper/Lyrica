"""Regression tests for the full bug hunt findings."""

from __future__ import annotations

import asyncio
import io
import json
import sys
import tarfile
import types
from unittest.mock import AsyncMock, MagicMock, patch

import httpx
import pytest
from fastapi.testclient import TestClient

from src.asgi import create_app
from src.cli import main as cli_main
from src.core import provider_store, providers
from src.sources.base_fetcher import ProviderHTTPError, ProviderTimeout
from src.sources.genie_fetcher import GenieFetcher
from src.sources.genius_fetcher import GeniusFetcher
from src.sources.petitlyrics_fetcher import PetitLyricsFetcher
from src.sources.qqmusic_fetcher import QQMusicFetcher


def test_admin_status_escapes_dynamic_html():
    app = create_app()
    with TestClient(app) as client:
        r = client.get("/admin/status")
        assert r.status_code == 200
        html = r.text
        assert "function esc(" in html
        assert "esc(p.last_error||'-')" in html
        assert "esc(n)" in html
        assert "esc(d.profile.reason)" in html
        assert "onclick=\"act('${n}'" not in html


def test_melon_fetcher_returns_canonical_source_name():
    class _FakeNode:
        def __init__(self, text="", attrs=None):
            self._text = text
            self.attributes = attrs or {}

        def text(self, deep=True, separator="", strip=False):
            return self._text.strip() if strip else self._text

    class _FakeHTMLParser:
        def __init__(self, html):
            self._html = html

        def css(self, sel):
            return [_FakeNode("Yellow", {"href": "goSongDetail('12345')"})]

        def css_first(self, sel):
            return _FakeNode("Look at the stars\nLook how they shine")

    fake_selectolax = types.ModuleType("selectolax")
    fake_lexbor_mod = types.ModuleType("selectolax.lexbor")
    fake_lexbor_mod.LexborHTMLParser = _FakeHTMLParser
    fake_selectolax.__path__ = []
    fake_selectolax.lexbor = fake_lexbor_mod

    with patch.dict(sys.modules, {"selectolax": fake_selectolax, "selectolax.lexbor": fake_lexbor_mod}):
        from src.sources import utanet_fetcher

        fetcher = utanet_fetcher.UtanetFetcher()
        fake_resp = MagicMock(status_code=200, text="<html></html>")
        with (
            patch.object(utanet_fetcher, "HTMLParser", _FakeHTMLParser),
            patch.object(fetcher, "http_get", new_callable=AsyncMock, return_value=fake_resp),
        ):
            res = asyncio.run(fetcher.fetch("Coldplay", "Yellow"))
        assert res is not None
        assert res["source"] == "melon"


@pytest.mark.parametrize(
    "fetcher_cls",
    [QQMusicFetcher, GenieFetcher, PetitLyricsFetcher],
)
def test_regional_fetchers_use_http_get_and_propagate_errors(fetcher_cls):
    fetcher = fetcher_cls()
    with patch.object(
        fetcher,
        "http_get",
        new_callable=AsyncMock,
        side_effect=ProviderHTTPError(503),
    ):
        with pytest.raises(ProviderHTTPError):
            asyncio.run(fetcher.fetch("Artist", "Song"))


def test_genius_propagates_timeout_instead_of_not_found():
    fetcher = GeniusFetcher()
    with patch.object(
        fetcher,
        "_public_search",
        new_callable=AsyncMock,
        side_effect=httpx.ReadTimeout("timed out"),
    ):
        with pytest.raises(ProviderTimeout):
            asyncio.run(fetcher.fetch("Artist", "Song"))


def test_probe_lock_ownership_and_fail_closed():
    fake_redis = MagicMock()
    fake_redis.set.return_value = True
    fake_redis.eval.return_value = 1
    with patch.object(provider_store, "_redis", return_value=fake_redis):
        assert provider_store.acquire_probe_lock("lrclib", token="tok-1") is True
        provider_store.release_probe_lock("lrclib", token="tok-1")
        fake_redis.eval.assert_called_once()
        args = fake_redis.eval.call_args.args
        assert args[1] == 1
        assert args[3] == "tok-1"

    bad_redis = MagicMock()
    bad_redis.set.side_effect = RuntimeError("redis blip")
    with patch.object(provider_store, "_redis", return_value=bad_redis):
        assert provider_store.acquire_probe_lock("lrclib", token="tok-2") is False


def test_swrr_next_redis_uses_atomic_lua():
    fake_redis = MagicMock()
    fake_redis.eval.return_value = "lrclib"
    with patch.object(provider_store, "_redis", return_value=fake_redis):
        chosen = provider_store.swrr_next_redis("line", {"lrclib": 1.0, "lrcmux": 1.0})
        assert chosen == "lrclib"
        fake_redis.eval.assert_called_once()
        fake_redis.hgetall.assert_not_called()


def test_record_aborted_does_not_clear_active_probe_flag():
    st = providers.get_state("_test_probe_abort_guard")
    with st.lock:
        st.probe_inflight = True
    st.record_aborted()  # cancelled user request
    assert st.probe_inflight is True
    st.record_aborted(from_probe=True)
    assert st.probe_inflight is False


def test_cli_import_rejects_disallowed_member(tmp_path):
    archive = tmp_path / "evil.tar.gz"
    manifest = json.dumps({"version": 1, "checksums": {}}).encode("utf-8")
    with tarfile.open(archive, "w:gz") as tf:
        for name, data in [("manifest.json", manifest), ("../../evil.txt", b"boom")]:
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))

    rc = cli_main(["import", str(archive)])
    assert rc == 1
