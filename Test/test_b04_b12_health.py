"""Regression tests for audit B04/B12 (/health LRU fullness and off-loop cache_stats)."""

from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from src.api import meta
from src.asgi import create_app


def _healthy_details():
    return {
        "p1": {"enabled": True, "status": "healthy"},
        "p2": {"enabled": True, "status": "healthy"},
    }


def test_full_memory_lru_does_not_make_health_unhealthy(monkeypatch):
    monkeypatch.setattr(meta, "provider_details", _healthy_details)
    monkeypatch.setattr(
        meta,
        "cache_stats",
        lambda: {"l1_bytes": 64, "l1_max_bytes": 64},
    )
    app = create_app()
    with TestClient(app) as client:
        resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "healthy"
    assert body["active_providers"] == 2


def test_health_calls_cache_stats_through_asyncio_to_thread(monkeypatch):
    monkeypatch.setattr(meta, "provider_details", _healthy_details)
    seen: list[object] = []
    orig_to_thread = asyncio.to_thread

    async def spy_to_thread(fn, *args, **kwargs):
        seen.append(fn)
        return await orig_to_thread(fn, *args, **kwargs)

    def fake_cache_stats():
        return {"l1_bytes": 64, "l1_max_bytes": 64}

    monkeypatch.setattr(meta.asyncio, "to_thread", spy_to_thread)
    monkeypatch.setattr(meta, "cache_stats", fake_cache_stats)
    app = create_app()
    with TestClient(app) as client:
        resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "healthy"
    assert fake_cache_stats in seen


def test_cache_stats_failure_still_reports_critical(monkeypatch):
    monkeypatch.setattr(meta, "provider_details", _healthy_details)

    def boom():
        raise RuntimeError("cache stats unavailable")

    monkeypatch.setattr(meta, "cache_stats", boom)
    app = create_app()
    with TestClient(app) as client:
        resp = client.get("/health")
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "critical"
    assert body["active_providers"] == 2
