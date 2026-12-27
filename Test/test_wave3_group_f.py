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
    from src.api import admin as admin_api

    admin_api._admin_failures.clear()
    admin_api._admin_lockouts.clear()
    app = create_app()
    with TestClient(app) as c:
        yield c
    admin_api._admin_failures.clear()
    admin_api._admin_lockouts.clear()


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


# ── Issue 33: Public vs Admin redaction ──────────────────────────────────────


def test_v2_health_redacts_internals_without_admin_key(client):
    with (
        patch("src.lyrics_core.ADMIN_KEY", _ADMIN_KEY),
        patch("src.api.meta.cache_stats", side_effect=_fake_cache_stats),
        patch("src.core.providers.snapshot", side_effect=_fake_provider_snapshot),
    ):
        r = client.get("/v2/health")
        assert r.status_code == 200
        body = r.json()
        assert body["v"] == 2
        assert body["status"] == "ok"

        # No singleflight or negative_cache internals
        assert "singleflight" not in body
        assert "negative_cache" not in body

        # Provider quotas/RPM/tokens/errors must not leak
        prov = body["providers"]["lrclib"]
        assert prov["state"] == "degraded"
        assert prov["disabled"] is False
        assert not (_SENSITIVE_PROVIDER_KEYS & set(prov.keys()))
        assert "secret upstream trace" not in r.text

        # Cache paths/sizes/evictions/keys must not leak
        cache = body["cache"]
        assert not (_SENSITIVE_CACHE_KEYS & set(cache.keys()))
        assert "keys" not in str(cache)
        assert "/var/secret/lyrica/cache" not in r.text


def test_v2_health_full_details_with_admin_key(client):
    with (
        patch("src.lyrics_core.ADMIN_KEY", _ADMIN_KEY),
        patch("src.api.meta.cache_stats", side_effect=_fake_cache_stats),
        patch("src.core.providers.snapshot", side_effect=_fake_provider_snapshot),
    ):
        for headers in (
            {"Authorization": f"Bearer {_ADMIN_KEY}"},
            {"X-ADMIN-KEY": _ADMIN_KEY},
        ):
            r = client.get("/v2/health", headers=headers)
            assert r.status_code == 200
            body = r.json()
            assert "singleflight" in body
            assert "negative_cache" in body
            prov = body["providers"]["lrclib"]
            assert prov["effective_rpm"] == 15
            assert prov["tokens"] == 4.2
            assert prov["last_error"] == "ProviderHTTPError: 500 secret upstream trace"
            cache = body["cache"]
            assert cache["l1_bytes"] == 123456
            assert cache["l1_evictions"] == 7
            assert cache["redis_l2"]["keys"] == 99


def test_cache_stats_redacts_internals_without_admin_key(client):
    with (
        patch("src.lyrics_core.ADMIN_KEY", _ADMIN_KEY),
        patch("src.api.meta.cache_stats", side_effect=_fake_cache_stats),
    ):
        r = client.get("/cache/stats")
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "success"
        assert body["backend"] == "redis+memory+disk"
        assert body["redis_l2"] == {"connected": True}
        assert not (_SENSITIVE_CACHE_KEYS & set(body.keys()))
        assert "/var/secret/lyrica/cache" not in r.text


def test_cache_stats_full_details_with_admin_key(client):
    with (
        patch("src.lyrics_core.ADMIN_KEY", _ADMIN_KEY),
        patch("src.api.meta.cache_stats", side_effect=_fake_cache_stats),
    ):
        r = client.get("/cache/stats", headers={"Authorization": f"Bearer {_ADMIN_KEY}"})
        assert r.status_code == 200
        body = r.json()
        assert body["status"] == "success"
        assert body["l1_bytes"] == 123456
        assert body["l1_evictions"] == 7
        assert body["disk_l3_files"] == 15
        assert body["redis_l2"] == {"connected": True, "keys": 99}
        assert body["cache_dir"] == "/var/secret/lyrica/cache"


def test_public_endpoints_do_not_trigger_admin_lockout(client):
    with (
        patch("src.lyrics_core.ADMIN_KEY", _ADMIN_KEY),
        patch("src.api.meta.cache_stats", side_effect=_fake_cache_stats),
        patch("src.core.providers.snapshot", side_effect=_fake_provider_snapshot),
    ):
        for _ in range(10):
            assert client.get("/v2/health").status_code == 200
            assert client.get("/v2/health", headers={"X-ADMIN-KEY": "wrong"}).status_code == 200
            assert client.get("/cache/stats").status_code == 200
        # Legitimate admin call must still work
        r = client.get("/admin/cache/stats", headers={"X-ADMIN-KEY": _ADMIN_KEY})
        assert r.status_code == 200


def test_admin_endpoints_and_metrics_require_admin_key(client, monkeypatch):
    monkeypatch.setenv("LYRICA_METRICS", "true")
    monkeypatch.setenv("LYRICA_METRICS_PUBLIC", "false")
    with patch("src.lyrics_core.ADMIN_KEY", _ADMIN_KEY):
        for path in (
            "/config/status",
            "/admin/cache/stats",
            "/admin/status.json",
            "/admin/providers",
            "/admin/doctor",
            "/admin/index/stats",
            "/metrics",
        ):
            r_unauth = client.get(path)
            assert r_unauth.status_code in (403, 429), f"{path} should require admin key"

        # Verify valid key grants access (reset lockout state from above)
        from src.api import admin as admin_api

        admin_api._admin_failures.clear()
        admin_api._admin_lockouts.clear()

        for path in (
            "/config/status",
            "/admin/cache/stats",
            "/admin/status.json",
            "/admin/providers",
            "/admin/doctor",
            "/admin/index/stats",
            "/metrics",
        ):
            r_auth = client.get(path, headers={"Authorization": f"Bearer {_ADMIN_KEY}"})
            assert r_auth.status_code == 200, f"{path} should succeed with admin key"


def test_lightweight_health_probes_remain_public(client):
    r_live = client.get("/health")
    assert r_live.status_code == 200
    body_live = r_live.json()
    assert body_live["status"] == "healthy"
    assert not (_SENSITIVE_CACHE_KEYS & set(body_live.keys()))
    assert "providers" not in body_live

    r_ready = client.get("/health/ready")
    assert r_ready.status_code == 200
    body_ready = r_ready.json()
    assert body_ready["status"] == "ready"
    assert "providers" not in body_ready


# ── Issue 36: Shared helpers and all v1/v2 routes preserved ──────────────────


def test_shared_health_and_cache_helpers_exist():
    from src.api import meta

    assert callable(getattr(meta, "build_cache_stats_payload", None))
    assert callable(getattr(meta, "build_providers_health_payload", None))
    assert callable(getattr(meta, "build_health_v2_payload", None))
    assert callable(getattr(meta, "redis_status", None))

    with (
        patch("src.api.meta.cache_stats", side_effect=_fake_cache_stats),
        patch("src.core.providers.snapshot", side_effect=_fake_provider_snapshot),
    ):
        pub_cache = meta.build_cache_stats_payload(include_details=False)
        adm_cache = meta.build_cache_stats_payload(include_details=True)
        assert not (_SENSITIVE_CACHE_KEYS & set(pub_cache.keys()))
        assert adm_cache["l1_bytes"] == 123456

        pub_prov = meta.build_providers_health_payload(include_details=False)
        adm_prov = meta.build_providers_health_payload(include_details=True)
        assert not (_SENSITIVE_PROVIDER_KEYS & set(pub_prov["lrclib"].keys()))
        assert adm_prov["lrclib"]["effective_rpm"] == 15


def test_all_v1_and_v2_routes_preserved(client):
    with (
        patch("src.lyrics_core.ADMIN_KEY", _ADMIN_KEY),
        patch("src.api.meta.cache_stats", side_effect=_fake_cache_stats),
        patch("src.core.providers.snapshot", side_effect=_fake_provider_snapshot),
    ):
        assert client.get("/health").status_code == 200
        assert client.get("/health/ready").status_code == 200
        assert client.get("/v2/health").status_code == 200
        assert client.get("/cache/stats").status_code == 200
        assert client.get("/admin/status").status_code == 200
        assert client.get("/admin/cache/stats", headers={"Authorization": f"Bearer {_ADMIN_KEY}"}).status_code == 200
        assert client.get("/admin/status.json", headers={"Authorization": f"Bearer {_ADMIN_KEY}"}).status_code == 200
