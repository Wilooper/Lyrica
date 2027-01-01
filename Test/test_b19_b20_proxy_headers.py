"""Regression tests for audit B19 and B20 (multi-line X-Forwarded-For / Fly hops)."""

from __future__ import annotations

import ipaddress
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.datastructures import Headers

from src.api import deps

_ROOT = Path(__file__).resolve().parents[1]


def _req(headers, host="203.0.113.10"):
    return SimpleNamespace(headers=headers, client=SimpleNamespace(host=host))


@pytest.fixture(autouse=True)
def _reset_proxy_state(monkeypatch):
    orig_proxies = deps._TRUSTED_PROXIES
    orig_hops = deps._TRUSTED_PROXY_HOPS
    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    deps._TRUSTED_PROXIES = []
    deps._TRUSTED_PROXY_HOPS = 0
    yield
    deps._TRUSTED_PROXIES = orig_proxies
    deps._TRUSTED_PROXY_HOPS = orig_hops


def test_b19_multiple_xff_header_lines_are_joined_before_hops_resolution():
    deps._TRUSTED_PROXY_HOPS = 1
    headers = Headers(
        raw=[
            (b"x-forwarded-for", b"9.9.9.9"),
            (b"x-forwarded-for", b"198.51.100.7"),
        ]
    )
    req = _req(headers, host="10.0.0.1")
    assert deps._client_key(req) == "198.51.100.7"
    info = deps.client_ip_info(req)
    assert info["header"] == "9.9.9.9, 198.51.100.7"
    assert info["resolved_key"] == "198.51.100.7"


def test_b19_multiple_xff_lines_with_trusted_proxy():
    deps._TRUSTED_PROXIES = [ipaddress.ip_network("10.0.0.1/32")]
    headers = Headers(
        raw=[
            (b"x-forwarded-for", b"9.9.9.9"),
            (b"x-forwarded-for", b"198.51.100.7"),
        ]
    )
    req = _req(headers, host="10.0.0.1")
    assert deps._client_key(req) == "198.51.100.7"


def test_b19_fake_requests_without_getlist_still_work():
    deps._TRUSTED_PROXY_HOPS = 1
    req = _req({"x-forwarded-for": "9.9.9.9, 198.51.100.7"}, host="10.0.0.1")
    assert deps._client_key(req) == "198.51.100.7"


def test_b20_fly_template_uses_two_trusted_proxy_hops():
    text = (_ROOT / "fly.toml").read_text(encoding="utf-8")
    assert 'TRUSTED_PROXY_HOPS = "2"' in text
