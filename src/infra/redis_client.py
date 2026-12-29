"""Single shared Redis client factory with fail-open health checks.

Used by ``service/`` (cache, rate limiting) and ``manager/`` (provider state,
shared token buckets). Never imports higher layers.
"""

from __future__ import annotations

import os
import threading
import time
from typing import Any

try:
    import redis  # type: ignore[import-untyped]
except Exception:  # pragma: no cover - optional dependency
    redis = None  # type: ignore[assignment]

_LOCK = threading.Lock()
_CLIENT: Any = None
_LAST_URL: str | None = None
_FAIL_UNTIL: float = 0.0
_FAIL_BACKOFF_S = 10.0


def configured_redis_url() -> str:
    return (
        os.getenv("REDIS_URL", "").strip()
        or os.getenv("RATE_LIMIT_STORAGE_URI", "").strip()
    )


def get_redis_client(url: str | None = None) -> Any | None:
    """Return a shared pooled Redis client, or ``None`` when unavailable/backing off."""
    global _CLIENT, _LAST_URL, _FAIL_UNTIL
    if redis is None:
        return None
    target = (url if url is not None else configured_redis_url()).strip()
    if not target or not target.startswith(("redis://", "rediss://")):
        return None
    now = time.monotonic()
    with _LOCK:
        if _CLIENT is not None and _LAST_URL == target:
            return _CLIENT
        if now < _FAIL_UNTIL and _LAST_URL == target:
            return None
        try:
            cli = redis.Redis.from_url(
                target,
                socket_connect_timeout=1.5,
                socket_timeout=1.5,
                health_check_interval=30,
                retry_on_timeout=False,
            )
            _CLIENT = cli
            _LAST_URL = target
            _FAIL_UNTIL = 0.0
            return cli
        except Exception:
            _LAST_URL = target
            _FAIL_UNTIL = now + _FAIL_BACKOFF_S
            return None


def redis_ping(url: str | None = None) -> bool:
    """Fail-open Redis connectivity check."""
    cli = get_redis_client(url)
    if cli is None:
        return False
    try:
        return bool(cli.ping())
    except Exception:
        return False


def reset_redis_client() -> None:
    """Close and clear the cached client (used by tests)."""
    global _CLIENT, _LAST_URL, _FAIL_UNTIL
    with _LOCK:
        cli = _CLIENT
        _CLIENT = None
        _LAST_URL = None
        _FAIL_UNTIL = 0.0
    if cli is not None:
        try:
            cli.close()
        except Exception:
            pass
