"""Meta endpoints: capabilities, health probes, provider/cache health."""

from __future__ import annotations

import asyncio
import os
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, Response

from src.cache import cache_stats, get_redis_client
from src.core import providers
from src.core.negative_cache import negative_cache
from src.core.singleflight import singleflight
from src.core.tiers import TIERS
from src.groq_key_manager import get_key_manager
from src.sources import ALL_FETCHERS
from src.sources.base_fetcher import fetcher_tiers, tier_code

from .deps import rate_limit

router = APIRouter()

_STARTED_AT = time.time()


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _is_production() -> bool:
    return os.getenv("LYRICA_ENV", "").lower() == "production"


def redis_status() -> str:
    """Return Redis connectivity status: 'connected', 'disconnected', or 'error'."""
    rc = get_redis_client()
    if rc is None:
        return "disconnected"
    try:
        rc.ping()
        return "connected"
    except Exception:
        return "error"


async def aredis_status() -> str:
    """Async off-loop wrapper around ``redis_status()``."""
    return await asyncio.to_thread(redis_status)


def _active_provider_count() -> int:
    from src.sources import ALL_FETCHERS

    snap = providers.snapshot()
    count = 0
    for name in ALL_FETCHERS:
        info = snap.get(name)
        if info is None or (info.get("state") != "disabled" and not info.get("disabled")):
            count += 1
    return count


def build_cache_stats_payload(*, include_details: bool = False) -> dict:
    """Build cache statistics payload; only admins see cache or Redis details."""
    if not include_details:
        return {}
    return dict(cache_stats())


def build_providers_health_payload(*, include_details: bool = False) -> dict:
    """Build provider health map; only admins see per-provider states, quotas, or errors."""
    if not include_details:
        return {}
    return providers.snapshot()


def build_health_v2_payload(*, include_details: bool = False) -> dict:
    """Build health payload: public callers see only status + active_providers."""
    if not include_details:
        return {
            "status": "healthy",
            "active_providers": _active_provider_count(),
        }
    return {
        "v": 2,
        "status": "ok",
        "active_providers": _active_provider_count(),
        "redis": redis_status(),
        "providers": build_providers_health_payload(include_details=True),
        "cache": build_cache_stats_payload(include_details=True),
        "singleflight": singleflight.stats(),
        "negative_cache": negative_cache.stats(),
        "timestamp": _now(),
    }


def provider_details() -> dict:
    """Per-provider sync capability, priority, and live health status."""
    from src.fetch_controller import _SOURCE_BY_ID, _SOURCE_ORDER

    id_by_name = {name: sid for sid, name in _SOURCE_BY_ID.items()}
    prio_by_name = {name: idx for idx, name in enumerate(_SOURCE_ORDER)}
    details: dict = {}
    for name, fetcher in sorted(ALL_FETCHERS.items()):
        st = providers.get_state(name)
        status = st.state
        details[name] = {
            "id": id_by_name.get(name),
            "name": name,
            "tiers": list(fetcher_tiers(fetcher)),
            "code": tier_code(fetcher),
            "priority": prio_by_name.get(name, 999),
            "status": status,
            "enabled": status != "disabled",
        }
    return details


def _compute_health_status(details: dict) -> tuple[str, int]:
    """Compute ('healthy' | 'unhealthy' | 'critical', active_count).

    - healthy: most providers are working, cache is working, and AI works
      (including BYOK when no server Groq key is configured).
    - unhealthy: some providers are degraded/held/disabled or cache pressure is high.
    - critical: no working providers or cache subsystem failure.
    """
    total = len(details)
    active = sum(1 for info in details.values() if info.get("enabled"))
    healthy = sum(1 for info in details.values() if info.get("status") == "healthy")

    cache_ok = True
    try:
        cs = cache_stats()
        l1_max = cs.get("l1_max_bytes") or 0
        l1_bytes = cs.get("l1_bytes") or 0
        if l1_max > 0 and l1_bytes >= l1_max * 0.98:
            cache_ok = False
    except Exception:
        return "critical", active

    if total == 0 or active == 0:
        return "critical", active
    if not cache_ok or healthy < max(1, int(total * 0.7)):
        return "unhealthy", active
    return "healthy", active


@router.get("/health", tags=["Meta"], summary="System health and provider capabilities", dependencies=[Depends(rate_limit)])
async def health():
    """Public health & capabilities check (healthy | unhealthy | critical).

    Reports overall status, active providers, and supported tiers without
    exposing internal Redis, cache breakdown, or sensitive configuration.
    """
    details = provider_details()
    status, active = _compute_health_status(details)
    try:
        server_ai = get_key_manager().has_keys
    except Exception:
        server_ai = False
    return {
        "status": status,
        "active_providers": active,
        "tiers": list(TIERS),
        "providers": [name for name, info in details.items() if info["enabled"]],
        "provider_details": details,
        "ai": server_ai or True,  # BYOK works even without a server Groq key
        "byok": True,
        "compression": os.getenv("LYRICA_COMPRESS", "false").lower() in ("1", "true", "yes"),
    }


@router.head("/health", include_in_schema=False, dependencies=[Depends(rate_limit)])
async def health_head():
    await health()
    return Response(status_code=200)


@router.get("/cache", tags=["Meta"], summary="Public cached request count", dependencies=[Depends(rate_limit)])
async def public_cache():
    """Public cache summary: returns only total cached requests (no backend/Redis/L1/L3 breakdown)."""
    try:
        cs = await asyncio.to_thread(cache_stats)
        l1 = int(cs.get("l1_entries") or 0)
        disk = int(cs.get("disk_l3_files") or 0)
        redis_l2 = cs.get("redis_l2") or {}
        if "lyrics_keys" in redis_l2:
            redis_keys = int(redis_l2.get("lyrics_keys") or 0)
        else:
            redis_keys = int(redis_l2.get("keys") or 0)
        total = max(l1, disk, redis_keys)
    except Exception:
        total = 0
    return {"total_cached_requests": total}
