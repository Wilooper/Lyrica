"""Wave 3 Group F tests: Security redaction (Issue 33) and endpoint deduplication (Issue 36)."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from src.asgi import create_app


_ADMIN_KEY = "wave3-group-f-test-key"

_SENSITIVE_PROVIDER_KEYS = {
    "effective_rpm",
    "rpm_capacity",
    "tokens",
    "headroom",
    "weight",
    "window",
    "last_error",
    "strikes",
    "successes",
    "errors",
    "not_found",
    "rejected",
    "p50_ms",
    "p95_ms",
    "hold_until",
}

_SENSITIVE_CACHE_KEYS = {
    "cache_dir",
    "memory_l1_items",
    "l1_entries",
    "l1_bytes",
    "l1_max_bytes",
    "l1_evictions",
    "disk_l3_files",
    "cache_files",
    "ttl_seconds",
    "negative",
}


@pytest.fixture
def client():
    from src.api import admin as admin_api, deps

    admin_api._admin_failures.clear()
    admin_api._admin_lockouts.clear()
    with deps._lock:
        deps._buckets.clear()
    app = create_app()
    with TestClient(app) as c:
        yield c
    admin_api._admin_failures.clear()
    admin_api._admin_lockouts.clear()
    with deps._lock:
        deps._buckets.clear()


def _fake_cache_stats():
    return {
        "backend": "redis+memory+disk",
        "memory_l1_items": 42,
        "l1_entries": 42,
        "l1_bytes": 123456,
        "l1_max_bytes": 67108864,
        "l1_evictions": 7,
        "redis_l2": {"connected": True, "keys": 99},
        "disk_l3_files": 15,
        "cache_files": 15,
        "cache_dir": "/var/secret/lyrica/cache",
        "ttl_seconds": 86400,
        "version": "v8",
        "negative": {"entries": 5, "hits": 3, "writes": 8, "ttl_seconds": 3600},
    }


def _fake_provider_snapshot():
    return {
        "lrclib": {
            "state": "degraded",
            "disabled": False,
            "hold_until": 123456.0,
            "strikes": 3,
            "effective_rpm": 15,
            "rpm_capacity": 12.8,
            "tokens": 4.2,
            "headroom": 0.33,
            "weight": 0.5,
            "window": [True, False],
            "successes": 10,
            "errors": 2,
            "not_found": 1,
            "rejected": 0,
            "p50_ms": 120.5,
            "p95_ms": 480.2,
            "last_error": "ProviderHTTPError: 500 secret upstream trace",
        }
    }


# ── Consolidated /health, /cache, /admin, /admin/cache, /reload tests ────────


def test_public_health_and_cache_redact_internals(client):
    with (
        patch("src.lyrics_core.ADMIN_KEY", _ADMIN_KEY),
        patch("src.api.meta.cache_stats", side_effect=_fake_cache_stats),
        patch("src.core.providers.snapshot", side_effect=_fake_provider_snapshot),
    ):
        r = client.get("/health")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] in ("healthy", "unhealthy", "critical")
        assert isinstance(body["active_providers"], int)
        assert "tiers" in body
        assert "providers" in body
        assert "provider_details" in body
        assert body["byok"] is True
        assert body["ai"] is True
        assert "redis" not in body
        assert "cache" not in body
        assert "secret upstream trace" not in r.text
        assert "/var/secret/lyrica/cache" not in r.text

        rc = client.get("/cache")
        assert rc.status_code == 200
        cbody = rc.json()
        assert set(cbody.keys()) == {"total_cached_requests"}
        assert cbody["total_cached_requests"] == 99


def test_admin_endpoint_full_details_with_bearer_token(client):
    with (
        patch("src.lyrics_core.ADMIN_KEY", _ADMIN_KEY),
        patch("src.api.meta.cache_stats", side_effect=_fake_cache_stats),
        patch("src.core.providers.snapshot", side_effect=_fake_provider_snapshot),
    ):
        # X-ADMIN-KEY is no longer accepted; only Authorization: Bearer
        r_legacy_hdr = client.get("/admin", headers={"X-ADMIN-KEY": _ADMIN_KEY})
        assert r_legacy_hdr.status_code == 403

        r = client.get("/admin", headers={"Authorization": f"Bearer {_ADMIN_KEY}"})
        assert r.status_code == 200
        body = r.json()
        assert "singleflight" in body
        assert "negative_cache" in body
        assert "proxies" in body
        assert "config" in body
        prov = body["providers"]["health"]["lrclib"]
        assert prov["effective_rpm"] == 15
        assert prov["tokens"] == 4.2
        assert prov["last_error"] == "ProviderHTTPError: 500 secret upstream trace"
        cache = body["cache"]
        assert cache["l1_bytes"] == 123456
        assert cache["l1_evictions"] == 7
        assert cache["redis_l2"]["keys"] == 99


def test_admin_cache_requires_bearer_token(client):
    with (
        patch("src.lyrics_core.ADMIN_KEY", _ADMIN_KEY),
        patch("src.api.meta.cache_stats", side_effect=_fake_cache_stats),
    ):
        r = client.get("/admin/cache")
        assert r.status_code in (403, 429)
        assert "/var/secret/lyrica/cache" not in r.text
        assert "redis_l2" not in r.text

        from src.api import admin as admin_api

        admin_api._admin_failures.clear()
        admin_api._admin_lockouts.clear()

        r_ok = client.get("/admin/cache", headers={"Authorization": f"Bearer {_ADMIN_KEY}"})
        assert r_ok.status_code == 200
        body = r_ok.json()
        assert body["status"] == "success"
        assert body["l1_bytes"] == 123456
        assert body["redis_l2"] == {"connected": True, "keys": 99}


def test_public_endpoints_do_not_trigger_admin_lockout(client):
    with (
        patch("src.lyrics_core.ADMIN_KEY", _ADMIN_KEY),
        patch("src.api.meta.cache_stats", side_effect=_fake_cache_stats),
        patch("src.core.providers.snapshot", side_effect=_fake_provider_snapshot),
    ):
        for _ in range(10):
            assert client.get("/health").status_code == 200
            assert client.get("/cache").status_code == 200
        # Legitimate admin call must still work
        r = client.get("/admin/cache", headers={"Authorization": f"Bearer {_ADMIN_KEY}"})
        assert r.status_code == 200


def test_admin_endpoints_and_metrics_require_admin_key(client, monkeypatch):
    monkeypatch.setenv("LYRICA_METRICS", "true")
    monkeypatch.setenv("LYRICA_METRICS_PUBLIC", "false")
    with patch("src.lyrics_core.ADMIN_KEY", _ADMIN_KEY):
        for method, path in (
            ("GET", "/admin"),
            ("GET", "/admin/cache"),
            ("DELETE", "/admin/cache"),
            ("POST", "/reload"),
            ("GET", "/admin/providers"),
            ("GET", "/admin/doctor"),
            ("GET", "/admin/index/stats"),
            ("GET", "/metrics"),
        ):
            r_unauth = client.request(method, path)
            assert r_unauth.status_code in (403, 429), f"{method} {path} should require admin key"

        from src.api import admin as admin_api

        admin_api._admin_failures.clear()
        admin_api._admin_lockouts.clear()

        for method, path in (
            ("GET", "/admin"),
            ("GET", "/admin/cache"),
            ("POST", "/reload"),
            ("GET", "/admin/providers"),
            ("GET", "/admin/doctor"),
            ("GET", "/admin/index/stats"),
            ("GET", "/metrics"),
        ):
            r_auth = client.request(method, path, headers={"Authorization": f"Bearer {_ADMIN_KEY}"})
            assert r_auth.status_code == 200, f"{method} {path} should succeed with admin key"


def test_docs_protected_in_production(client, monkeypatch):
    monkeypatch.setenv("LYRICA_ENV", "production")
    with patch("src.lyrics_core.ADMIN_KEY", _ADMIN_KEY):
        assert client.get("/docs").status_code == 403
        assert client.get("/openapi.json").status_code == 403
        assert client.get("/docs", headers={"Authorization": f"Bearer {_ADMIN_KEY}"}).status_code == 200
        assert client.get("/openapi.json", headers={"Authorization": f"Bearer {_ADMIN_KEY}"}).status_code == 200


def test_shared_health_and_cache_helpers_exist():
    from src.api import meta

    assert callable(getattr(meta, "build_cache_stats_payload", None))
    assert callable(getattr(meta, "build_providers_health_payload", None))
    assert callable(getattr(meta, "redis_status", None))

    with (
        patch("src.api.meta.cache_stats", side_effect=_fake_cache_stats),
        patch("src.core.providers.snapshot", side_effect=_fake_provider_snapshot),
    ):
        pub_cache = meta.build_cache_stats_payload(include_details=False)
        adm_cache = meta.build_cache_stats_payload(include_details=True)
        assert pub_cache == {}
        assert adm_cache["l1_bytes"] == 123456

        pub_prov = meta.build_providers_health_payload(include_details=False)
        adm_prov = meta.build_providers_health_payload(include_details=True)
        assert pub_prov == {}
        assert adm_prov["lrclib"]["effective_rpm"] == 15
