"""FastAPI dependency helpers: native in-process rate limiting.

Deliberately dependency-light: the rate limiter is a small per-worker sliding
window instead of pulling in slowapi / fastapi-limiter and their Redis hard
dependency. For strict multi-worker limits, enforce limits at the reverse proxy.
"""

from __future__ import annotations

import asyncio
import ipaddress
import os
import threading
import time
from collections import deque

from fastapi import HTTPException, Request, Response

from src.logger import get_logger

logger = get_logger("api.deps")


def _compute_default_limit(env: str | None = None) -> int:
    """v1 defaults: 60 per minute in production, 15 otherwise."""
    value = (os.getenv("LYRICA_ENV", "") if env is None else env).strip().lower()
    return 60 if value == "production" else 15


_LIMIT = int(os.getenv("LYRICA_RATELIMIT_LIMIT", str(_compute_default_limit())))
_WINDOW = int(os.getenv("LYRICA_RATELIMIT_WINDOW", "60"))
_MAX_BUCKETS = max(100, int(os.getenv("LYRICA_RATELIMIT_MAX_BUCKETS", "10000")))
_MAX_KEY_LEN = 64
_ENABLED = os.getenv("LYRICA_RATELIMIT_ENABLED", "true").strip().lower() in ("1", "true", "yes", "on")
_USE_REDIS_RATELIMIT = os.getenv("LYRICA_RATELIMIT_REDIS", "false").strip().lower() in ("1", "true", "yes", "on")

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


def _parse_trusted_proxy_hops(raw: object) -> int:
    try:
        return max(0, int(str(raw).strip() or "0"))
    except (TypeError, ValueError):
        return 0


_TRUSTED_PROXIES = _parse_trusted_proxies(os.getenv("TRUSTED_PROXIES", ""))
_TRUSTED_PROXY_HOPS_FROM_ENV = _parse_trusted_proxy_hops(os.getenv("TRUSTED_PROXY_HOPS", "0"))
_TRUSTED_PROXY_HOPS = _TRUSTED_PROXY_HOPS_FROM_ENV

_warned_untrusted_xff_lock = threading.Lock()
_warned_untrusted_xff_peers: set[tuple[object, str]] = set()


def _effective_trusted_proxy_hops() -> int:
    env_hops = _parse_trusted_proxy_hops(os.getenv("TRUSTED_PROXY_HOPS", "0"))
    if env_hops != _TRUSTED_PROXY_HOPS_FROM_ENV:
        return env_hops
    return _parse_trusted_proxy_hops(_TRUSTED_PROXY_HOPS)


def _strip_host_port(raw: str) -> str:
    """Strip an optional port from IPv4/host or bracketed IPv6, preserving plain IPv6."""
    value = (raw or "").strip()
    if not value:
        return ""
    if value.startswith("["):
        end = value.find("]")
        if end != -1:
            return value[1:end].strip()
        return value
    try:
        ipaddress.ip_address(value)
        return value
    except ValueError:
        pass
    if value.count(":") == 1:
        host, port = value.rsplit(":", 1)
        if port.isdigit():
            return host.strip()
    return value


def _is_trusted_proxy(host: str) -> bool:
    host = _strip_host_port(host)
    if not _TRUSTED_PROXIES or not host:
        return False
    try:
        addr = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(addr in net for net in _TRUSTED_PROXIES)


def _normalize_ip_key(raw: str) -> str:
    """Normalize IPv6 addresses to /64 so interface-ID rotation cannot bypass limits."""
    candidate = _strip_host_port(raw)
    try:
        addr = ipaddress.ip_address(candidate)
        if isinstance(addr, ipaddress.IPv6Address):
            return str(ipaddress.IPv6Network((addr, 64), strict=False))
        return str(addr)
    except ValueError:
        return candidate[:_MAX_KEY_LEN]


def _warn_untrusted_xff(peer: str) -> None:
    warn_fn = logger.warning
    warn_key = getattr(warn_fn, "__func__", warn_fn)
    marker = (warn_key, peer)
    with _warned_untrusted_xff_lock:
        if marker in _warned_untrusted_xff_peers:
            return
        if len(_warned_untrusted_xff_peers) >= 1024:
            return
        _warned_untrusted_xff_peers.add(marker)
    logger.warning(
        "Ignoring X-Forwarded-For from untrusted peer %s; configure TRUSTED_PROXIES or TRUSTED_PROXY_HOPS",
        peer,
    )


def _forwarded_for_header(request: Request) -> str | None:
    """Return all X-Forwarded-For header lines joined in order, with dict fallback."""
    headers = getattr(request, "headers", None)
    if headers is None:
        return None
    getlist = getattr(headers, "getlist", None)
    if callable(getlist):
        try:
            values = getlist("x-forwarded-for")
        except Exception:
            values = None
        if isinstance(values, str):
            values = [values]
        if values:
            parts = [str(v).strip() for v in values if str(v).strip()]
            if parts:
                return ", ".join(parts)
    getter = getattr(headers, "get", None)
    return getter("x-forwarded-for") if callable(getter) else None


def client_ip_info(request: Request) -> dict:
    """Resolve the direct peer, X-Forwarded-For header, and bounded client key."""
    raw_peer = (request.client.host if request.client else "") or "unknown"
    peer = _strip_host_port(raw_peer) or "unknown"
    raw_header = _forwarded_for_header(request)
    forwarded = (raw_header or "").strip()
    hops = _effective_trusted_proxy_hops()
    resolved: str | None = None
    used_forwarded = False

    if forwarded:
        entries = [h.strip() for h in forwarded.split(",") if h.strip()]
        if hops > 0:
            used_forwarded = True
            if len(entries) >= hops:
                candidate = _strip_host_port(entries[-hops])
                try:
                    ipaddress.ip_address(candidate)
                except ValueError:
                    candidate = ""
                if candidate:
                    resolved = _normalize_ip_key(candidate)
        elif _is_trusted_proxy(peer):
            used_forwarded = True
            last_valid: str | None = None
            for raw_hop in reversed(entries):
                candidate = _strip_host_port(raw_hop)
                try:
                    ipaddress.ip_address(candidate)
                except ValueError:
                    continue
                last_valid = candidate
                if not _is_trusted_proxy(candidate):
                    resolved = _normalize_ip_key(candidate)
                    break
            if resolved is None and last_valid is not None:
                resolved = _normalize_ip_key(last_valid)
        else:
            _warn_untrusted_xff(peer)

    if resolved is None:
        resolved = _normalize_ip_key(peer)
    return {
        "peer": peer,
        "header": raw_header,
        "resolved_key": resolved,
        "trusted": used_forwarded,
        "hops": hops,
    }


def _client_key(request: Request) -> str:
    """Return a bounded client identifier; only trust X-Forwarded-For from configured proxies/hops."""
    return client_ip_info(request)["resolved_key"]


def client_country(request: Request, default: str = "US") -> str:
    """Return CF-IPCountry ONLY when the direct peer is a trusted proxy."""
    peer = (request.client.host if request.client else "") or ""
    if not _is_trusted_proxy(peer):
        return default
    raw = (request.headers.get("cf-ipcountry") or "").strip().upper()
    if len(raw) == 2 and raw.isalpha():
        return raw
    return default


def _get_redis_client():
    """Return the shared Redis client if connected, else None."""
    try:
        from src.cache import get_redis_client

        return get_redis_client()
    except Exception:
        return None


def _check_redis_limit(
    redis_cli, key: str, now: float, window: int, limit: int
) -> tuple[bool, int, int, int] | None:
    """Check rate limit in Redis (sync; run via asyncio.to_thread).

    Returns ``(allowed, remaining, reset, retry_after)`` or ``None`` on error
    so callers fail open to the in-process sliding window.
    """
    bucket = int(now // window)
    rkey = f"lyrica:rl:{key}:{bucket}"
    reset = (bucket + 1) * window
    try:
        pipe = redis_cli.pipeline()
        pipe.incr(rkey)
        pipe.expire(rkey, window + 1)
        count = int(pipe.execute()[0])
        if count > limit:
            retry = max(1, int(reset - now))
            return (False, 0, reset, retry)
        return (True, max(0, limit - count), reset, 0)
    except Exception:
        return None


def _evict_expired_buckets_locked(cutoff: float) -> None:
    stale = [k for k, dq in _buckets.items() if not dq or dq[-1] <= cutoff]
    for k in stale:
        _buckets.pop(k, None)
    while len(_buckets) > _MAX_BUCKETS:
        _buckets.pop(next(iter(_buckets)), None)


async def rate_limit(request: Request, response: Response) -> None:
    """Redis-backed (optional) or in-process sliding-window limiter."""
    global _ops_since_evict
    if not _ENABLED:
        return
    key = _client_key(request)
    path = getattr(getattr(request, "url", None), "path", "") or ""
    eff_limit = max(_LIMIT, 120) if path.startswith(("/admin", "/reload", "/proxy/")) else _LIMIT
    now = time.time()

    redis_cli = _get_redis_client() if _USE_REDIS_RATELIMIT else None
    if redis_cli is not None:
        res = await asyncio.to_thread(_check_redis_limit, redis_cli, key, now, _WINDOW, eff_limit)
        if res is not None:
            allowed, remaining, reset, retry = res
            if not allowed:
                raise HTTPException(
                    status_code=429,
                    headers={
                        "Retry-After": str(retry),
                        "X-RateLimit-Limit": str(eff_limit),
                        "X-RateLimit-Remaining": "0",
                        "X-RateLimit-Reset": str(reset),
                    },
                    detail={"message": f"Rate limit exceeded. Please wait {retry} seconds before retrying."},
                )
            response.headers["X-RateLimit-Limit"] = str(eff_limit)
            response.headers["X-RateLimit-Remaining"] = str(remaining)
            response.headers["X-RateLimit-Reset"] = str(reset)
            return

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
        if len(dq) >= eff_limit:
            retry = max(1, int(dq[0] + _WINDOW - now))
            raise HTTPException(
                status_code=429,
                headers={
                    "Retry-After": str(retry),
                    "X-RateLimit-Limit": str(eff_limit),
                    "X-RateLimit-Remaining": "0",
                    "X-RateLimit-Reset": str(reset),
                },
                detail={"message": f"Rate limit exceeded. Please wait {retry} seconds before retrying."},
            )
        dq.append(now)
        remaining = eff_limit - len(dq)
    response.headers["X-RateLimit-Limit"] = str(eff_limit)
    response.headers["X-RateLimit-Remaining"] = str(remaining)
    response.headers["X-RateLimit-Reset"] = str(reset)
