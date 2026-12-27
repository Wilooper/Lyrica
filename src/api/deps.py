"""FastAPI dependency helpers: native in-process rate limiting.

Deliberately dependency-light: the rate limiter is a small per-worker sliding
window instead of pulling in slowapi / fastapi-limiter and their Redis hard
dependency. For strict multi-worker limits, enforce limits at the reverse proxy.
"""

from __future__ import annotations

import ipaddress
import os
import threading
import time
from collections import deque

from fastapi import HTTPException, Request, Response

# v1 defaults: 60 per minute in production, 15 otherwise.
_DEFAULT_LIMIT = "60" if os.getenv("LYRICA_ENV", "").strip().lower() == "production" else "15"
_LIMIT = int(os.getenv("LYRICA_RATELIMIT_LIMIT", _DEFAULT_LIMIT))
_WINDOW = int(os.getenv("LYRICA_RATELIMIT_WINDOW", "60"))
_MAX_BUCKETS = max(100, int(os.getenv("LYRICA_RATELIMIT_MAX_BUCKETS", "10000")))
_MAX_KEY_LEN = 64
_ENABLED = os.getenv("LYRICA_RATELIMIT_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")

_buckets: dict[str, deque] = {}
_lock = threading.Lock()
_ops_since_evict = 0


def _parse_trusted_proxies(raw: str) -> list[ipaddress.IPv4Network | ipaddress.IPv6Network]:
    nets = []
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        try:
            nets.append(ipaddress.ip_network(item, strict=False))
        except ValueError:
            continue
    return nets


_TRUSTED_PROXIES = _parse_trusted_proxies(os.getenv("TRUSTED_PROXIES", ""))


def _is_trusted_proxy(host: str) -> bool:
    if not _TRUSTED_PROXIES or not host:
        return False
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(addr in net for net in _TRUSTED_PROXIES)


def _normalize_ip_key(raw: str) -> str:
    """Normalize IPv6 addresses to /64 so interface-ID rotation cannot bypass limits."""
    try:
        addr = ipaddress.ip_address(raw)
        if isinstance(addr, ipaddress.IPv6Address):
            return str(ipaddress.IPv6Network((addr, 64), strict=False))
        return str(addr)
    except ValueError:
        return raw[:_MAX_KEY_LEN]


def _client_key(request: Request) -> str:
    """Return a bounded client identifier; only trust X-Forwarded-For from known proxies."""
    peer = (request.client.host if request.client else "") or "unknown"
    if _is_trusted_proxy(peer):
        forwarded = request.headers.get("x-forwarded-for")
        if forwarded:
            hops = [h.strip()[:_MAX_KEY_LEN] for h in forwarded.split(",") if h.strip()]
            last_valid: str | None = None
            for candidate in reversed(hops):
                try:
                    ipaddress.ip_address(candidate)
                except ValueError:
                    continue
                last_valid = candidate
                if not _is_trusted_proxy(candidate):
                    return _normalize_ip_key(candidate)
            if last_valid is not None:
                return _normalize_ip_key(last_valid)
    return _normalize_ip_key(peer)


def _evict_expired_buckets_locked(cutoff: float) -> None:
    stale = [k for k, dq in _buckets.items() if not dq or dq[-1] <= cutoff]
    for k in stale:
        _buckets.pop(k, None)
    while len(_buckets) > _MAX_BUCKETS:
        _buckets.pop(next(iter(_buckets)), None)


async def rate_limit(request: Request, response: Response) -> None:
    """Sliding-window limiter. No-op when disabled (e.g. parity runs)."""
    global _ops_since_evict
    if not _ENABLED:
        return
    key = _client_key(request)
    now = time.time()
    cutoff = now - _WINDOW
    with _lock:
        _ops_since_evict += 1
        if len(_buckets) > _MAX_BUCKETS or _ops_since_evict >= 256:
            _evict_expired_buckets_locked(cutoff)
            _ops_since_evict = 0

        dq = _buckets.setdefault(key, deque())
        while dq and dq[0] <= cutoff:
            dq.popleft()
        reset = int(dq[0] + _WINDOW) if dq else int(now + _WINDOW)
        if len(dq) >= _LIMIT:
            retry = max(1, int(dq[0] + _WINDOW - now))
            raise HTTPException(
                status_code=429,
                headers={
                    "Retry-After": str(retry),
                    "X-RateLimit-Limit": str(_LIMIT),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": str(reset),
                },
                detail={"message": f"Rate limit exceeded. Please wait {retry} seconds before retrying."},
            )
        dq.append(now)
        remaining = _LIMIT - len(dq)
    response.headers["X-RateLimit-Limit"] = str(_LIMIT)
    response.headers["X-RateLimit-Remaining"] = str(remaining)
    response.headers["X-RateLimit-Reset"] = str(reset)
