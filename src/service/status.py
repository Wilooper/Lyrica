"""Service façade for status, health, cache stats, and admin actions.

Allows ``api/`` to reach provider health, Redis status, and admin controls
without importing ``manager/`` or ``infra/`` directly.
"""

from __future__ import annotations

import asyncio
from typing import Any

from src.cache import cache_stats, redis_status
from src.core import providers
from src.infra.proxy import proxy_pool_status
from src.infra.redis_client import redis_ping


def get_cache_stats() -> dict[str, Any]:
    return dict(cache_stats())


def get_redis_status() -> dict[str, Any]:
    return dict(redis_status())


async def aget_redis_status() -> dict[str, Any]:
    return await asyncio.to_thread(get_redis_status)


def is_redis_healthy() -> bool:
    return redis_ping()


def get_provider_snapshot() -> dict[str, Any]:
    return providers.snapshot()


def admin_hold_provider(name: str, seconds: int = 3600, reason: str = "admin") -> None:
    providers.hold_provider(name, seconds=seconds, reason=reason)


def admin_reset_providers() -> None:
    providers.reset()


def get_proxy_pool_status() -> dict[str, Any]:
    return proxy_pool_status()
