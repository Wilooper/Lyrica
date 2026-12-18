"""Meta endpoints: capabilities, health probes, provider/cache health."""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone

from fastapi import APIRouter, Depends

from src import __version__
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


def _is_production() -> bool:
    return os.getenv("LYRICA_ENV", "").lower() == "production"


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


@router.get("/v2/capabilities", tags=["Meta"], summary="Providers and what each supports", dependencies=[Depends(rate_limit)])
def capabilities():
    """Describe what this instance supports (S=syllable, W=word, L=line, P=plain)."""
    try:
        ai_available = get_key_manager().has_keys
    except Exception:
        ai_available = False
    details = provider_details()
    return {
        "v": 2,
        "tiers": list(TIERS),
        "providers": [name for name, info in details.items() if info["enabled"]],
        "provider_details": details,
        "ai": ai_available,
        "byok": False,
        "compression": os.getenv("LYRICA_COMPRESS", "false").lower() in ("1", "true", "yes"),
    }


@router.get("/v2/health", tags=["Meta"], summary="Provider breakers, quotas and cache", dependencies=[Depends(rate_limit)])
def health_v2():
    """Provider breaker/quota state, queue stats, and cache stats."""
    stats = cache_stats()
    stats.pop("cache_dir", None)
    return {
        "v": 2,
        "status": "ok",
        "providers": providers.snapshot(),
        "singleflight": singleflight.stats(),
        "negative_cache": negative_cache.stats(),
        "cache": stats,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/health", tags=["Meta"], summary="Liveness probe")
async def health():
    """Liveness probe (no network I/O, async so threadpool saturation never stalls it)."""
    return {
        "status": "healthy",
        "version": __version__,
        "service": "Lyrica",
        "mode": "production" if _is_production() else "development",
        "uptime_seconds": round(time.time() - _STARTED_AT, 1),
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }


@router.get("/health/ready", tags=["Meta"], summary="Readiness probe")
async def readiness():
    """Readiness probe: report optional Redis connectivity, never fail on it."""
    from starlette.concurrency import run_in_threadpool

    redis_ok = False
    try:
        rc = get_redis_client()
        if rc:
            await run_in_threadpool(rc.ping)
            redis_ok = True
    except Exception:
        pass
    return {
        "status": "ready",
        "version": __version__,
        "service": "Lyrica",
        "redis": "connected" if redis_ok else "unavailable",
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
