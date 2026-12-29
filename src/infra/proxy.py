"""Universal proxy pool & policy for Lyrica.

Consolidates ``src/proxy_manager.py`` (rotating pool + health cooldowns) and
``src/core/proxy_policy.py`` (``LYRICA_PROXY_SOURCES`` override + provider
``proxy_default``). Providers never read proxy env vars or pick proxies;
``manager/http.py`` calls ``acquire_proxy()`` / ``report_proxy_outcome()``.
"""

from __future__ import annotations

import os
from typing import Any

from src.proxy_manager import _mask_url, get_proxy_manager


def _configured_sources() -> set[str] | None:
    raw = os.getenv("LYRICA_PROXY_SOURCES")
    if raw is None:
        return None
    return {s.strip() for s in raw.split(",") if s.strip()}


def should_use_proxy(source: str, *, proxy_default: bool = False) -> bool:
    """Return True if ``source`` should route through the shared proxy pool."""
    override = _configured_sources()
    if override is not None:
        return source in override
    return proxy_default


def acquire_proxy(source: str, *, proxy_default: bool = False) -> str | None:
    """Return the next healthy proxy URL from the shared pool, or None for direct."""
    if not should_use_proxy(source, proxy_default=proxy_default):
        return None
    mgr = get_proxy_manager()
    return mgr.get_next()


def report_proxy_outcome(proxy_url: str | None, *, ok: bool) -> None:
    """Record proxy success or failure on the shared pool."""
    if not proxy_url:
        return
    mgr = get_proxy_manager()
    if ok:
        mgr.mark_success(proxy_url)
    else:
        mgr.mark_failure(proxy_url)


def mask_proxy_url(url: str) -> str:
    return _mask_url(url)


def proxy_pool_status() -> dict[str, Any]:
    mgr = get_proxy_manager()
    return {"pool_size": mgr.size(), "proxies": mgr.list_masked()}
