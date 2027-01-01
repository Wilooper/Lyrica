"""Regression tests for audit B01/B18 (proxy-aware client IP resolution)."""

from __future__ import annotations

import ipaddress
import runpy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import uvicorn
from fastapi.testclient import TestClient

from src.api import deps
from src.asgi import create_app

_ROOT = Path(__file__).resolve().parents[1]
_ADMIN_KEY = "b01-b18-admin-key"


def _req(headers=None, host="203.0.113.10"):
    return SimpleNamespace(
        headers=headers or {},
        client=SimpleNamespace(host=host) if host is not None else None,
    )


@pytest.fixture(autouse=True)
def _reset_proxy_state(monkeypatch):
    orig_proxies = deps._TRUSTED_PROXIES
    orig_hops = getattr(deps, "_TRUSTED_PROXY_HOPS", 0)
    warned = getattr(deps, "_warned_untrusted_xff_peers", None)
    warned_snapshot = set(warned) if warned is not None else None
    monkeypatch.delenv("TRUSTED_PROXY_HOPS", raising=False)
    deps._TRUSTED_PROXIES = []
    if hasattr(deps, "_TRUSTED_PROXY_HOPS"):
        deps._TRUSTED_PROXY_HOPS = 0
    if warned is not None:
        warned.clear()
    yield
    deps._TRUSTED_PROXIES = orig_proxies
    if hasattr(deps, "_TRUSTED_PROXY_HOPS"):
        deps._TRUSTED_PROXY_HOPS = orig_hops
    if warned is not None and warned_snapshot is not None:
        warned.clear()
        warned.update(warned_snapshot)


def test_trusted_proxy_hops_takes_nth_entry_from_right():
    deps._TRUSTED_PROXY_HOPS = 2
    req = _req(
        {"x-forwarded-for": "198.51.100.1, 203.0.113.7, 192.0.2.5"},
        host="10.0.0.9",
    )
    assert deps._client_key(req) == "203.0.113.7"

    deps._TRUSTED_PROXY_HOPS = 1
    assert deps._client_key(req) == "192.0.2.5"


def test_trusted_proxy_hops_falls_back_to_peer_when_header_too_short():
    deps._TRUSTED_PROXY_HOPS = 2
    req = _req({"x-forwarded-for": "203.0.113.7"}, host="198.51.100.9")
    assert deps._client_key(req) == "198.51.100.9"


def test_trusted_proxies_still_works_when_hops_is_zero():
    deps._TRUSTED_PROXIES = [ipaddress.ip_network("10.0.0.1/32")]
    req = _req({"x-forwarded-for": "1.2.3.4, 5.6.7.8"}, host="10.0.0.1")
    assert deps._client_key(req) == "5.6.7.8"

    untrusted = _req({"x-forwarded-for": "1.2.3.4, 5.6.7.8"}, host="198.51.100.2")
    assert deps._client_key(untrusted) == "198.51.100.2"


def test_ports_are_stripped_and_plain_ipv6_is_preserved():
    assert deps._strip_host_port("1.2.3.4:5000") == "1.2.3.4"
    assert deps._strip_host_port("[2001:db8::1]:5000") == "2001:db8::1"
    assert deps._strip_host_port("2001:db8::1") == "2001:db8::1"

    deps._TRUSTED_PROXY_HOPS = 1
    assert deps._client_key(_req({"x-forwarded-for": "1.2.3.4:5000"}, host="10.0.0.2")) == "1.2.3.4"
    assert (
        deps._client_key(_req({"x-forwarded-for": "[2001:db8::1]:5000"}, host="10.0.0.2"))
        == "2001:db8::/64"
    )
    assert deps._client_key(_req({"x-forwarded-for": "2001:db8::1"}, host="10.0.0.2")) == "2001:db8::/64"


def test_faked_leftmost_entry_does_not_win():
    deps._TRUSTED_PROXY_HOPS = 1
    req = _req(
        {"x-forwarded-for": "9.9.9.9, 203.0.113.50"},
        host="10.0.0.3",
    )
    assert deps._client_key(req) == "203.0.113.50"

    deps._TRUSTED_PROXIES = [ipaddress.ip_network("10.0.0.3/32")]
    deps._TRUSTED_PROXY_HOPS = 0
    assert deps._client_key(req) == "203.0.113.50"


def test_warns_once_for_untrusted_xff_and_logs_peer_only(monkeypatch):
    messages: list[str] = []
    monkeypatch.setattr(
        deps.logger,
        "warning",
        lambda msg, *args: messages.append(msg % args if args else msg),
    )
    req = _req({"x-forwarded-for": "198.51.100.99"}, host="203.0.113.7")
    assert deps._client_key(req) == "203.0.113.7"
    assert deps._client_key(req) == "203.0.113.7"
    assert len(messages) == 1
    assert "203.0.113.7" in messages[0]
    assert "198.51.100.99" not in messages[0]


def test_admin_client_ip_requires_admin_and_reports_resolution():
    deps._TRUSTED_PROXY_HOPS = 1
    app = create_app()
    with (
        patch("src.lyrics_core.ADMIN_KEY", _ADMIN_KEY),
        TestClient(app, client=("10.0.0.1", 50000)) as client,
    ):
        unauth = client.get("/admin/client-ip")
        assert unauth.status_code in (403, 429)

        resp = client.get(
            "/admin/client-ip",
            headers={
                "Authorization": f"Bearer {_ADMIN_KEY}",
                "X-Forwarded-For": "198.51.100.4, 203.0.113.9",
            },
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["peer"] == "10.0.0.1"
        assert body["header"] == "198.51.100.4, 203.0.113.9"
        assert body["resolved_key"] == "203.0.113.9"


def test_run_disables_uvicorn_proxy_header_rewriting(monkeypatch):
    captured: dict = {}

    def _fake_run(app, **kwargs):
        captured["app"] = app
        captured.update(kwargs)

    monkeypatch.setattr(uvicorn, "run", _fake_run)
    runpy.run_path(str(_ROOT / "run.py"), run_name="__main__")
    assert captured["app"] == "src.asgi:app"
    assert captured["proxy_headers"] is False
