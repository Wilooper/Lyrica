"""Redis + disk persistence adapter for provider health, quotas, and SWRR state.

All operations fail open: Redis or disk errors are logged at debug level and
never raise into request handlers.
"""

from __future__ import annotations

import json
import os
import threading
import time
from typing import Any, Optional

from src.config import LYRICA_DATA_DIR
from src.logger import get_logger

logger = get_logger("provider_store")

_PROV_PREFIX = "lyrica:prov:"
_LB_PREFIX = "lyrica:lb:"
_DISK_STATE_PATH = os.path.join(LYRICA_DATA_DIR, "provider_state.json")
_DISK_LOCK = threading.Lock()

# Token bucket Lua script: atomic refill + cost deduction using wall-clock time.
_TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local cap = tonumber(ARGV[1])
local rate = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local cost = tonumber(ARGV[4])
local ttl = tonumber(ARGV[5])

local data = redis.call('HMGET', key, 'tokens', 'updated_at')
local tokens = tonumber(data[1])
local updated = tonumber(data[2])
if tokens == nil or updated == nil then
    tokens = cap
    updated = now
else
    local elapsed = math.max(0, now - updated)
    tokens = math.min(cap, tokens + elapsed * rate)
end

if tokens < cost then
    redis.call('HMSET', key, 'tokens', tostring(tokens), 'updated_at', tostring(now))
    redis.call('EXPIRE', key, ttl)
    return {0, tostring(tokens)}
end

tokens = tokens - cost
redis.call('HMSET', key, 'tokens', tostring(tokens), 'updated_at', tostring(now))
redis.call('EXPIRE', key, ttl)
return {1, tostring(tokens)}
"""


def _redis():
    try:
        from src.cache import get_redis_client
        return get_redis_client()
    except Exception:
        return None


def redis_try_acquire_bucket(name: str, capacity: float, cost: int = 1) -> Optional[tuple[bool, float]]:
    """Atomic token-bucket acquisition in Redis. Returns (allowed, remaining) or None."""
    cli = _redis()
    if cli is None:
        return None
    key = f"{_PROV_PREFIX}{name}:limits"
    now = time.time()
    rate = capacity / 60.0
    try:
        eval_fn = getattr(cli, "eval", None)
        if eval_fn is not None:
            res = eval_fn(_TOKEN_BUCKET_LUA, 1, key, capacity, rate, now, cost, 3600)
            if isinstance(res, (list, tuple)) and len(res) >= 2:
                return bool(int(res[0])), float(res[1])
    except Exception as exc:
        logger.debug("Redis token bucket eval failed for %s: %s", name, exc)
    return None


def redis_refund_token(name: str, capacity: float, cost: int = 1) -> None:
    cli = _redis()
    if cli is None:
        return
    key = f"{_PROV_PREFIX}{name}:limits"
    try:
        cur = cli.hget(key, "tokens")
        if cur is not None:
            new_val = min(capacity, float(cur) + cost)
            cli.hset(key, "tokens", str(new_val))
    except Exception as exc:
        logger.debug("Redis token refund failed for %s: %s", name, exc)


def save_provider_state_redis(name: str, state_dict: dict[str, Any], window: list[str], limits_dict: dict[str, Any]) -> None:
    cli = _redis()
    if cli is None:
        return
    try:
        skey = f"{_PROV_PREFIX}{name}:state"
        wkey = f"{_PROV_PREFIX}{name}:win"
        lkey = f"{_PROV_PREFIX}{name}:limits"
        pipe = cli.pipeline()
        pipe.hset(skey, mapping={k: "" if v is None else str(v) for k, v in state_dict.items()})
        pipe.delete(wkey)
        if window:
            pipe.lpush(wkey, *reversed(window[-20:]))
            pipe.ltrim(wkey, 0, 19)
        pipe.hset(lkey, mapping={k: "" if v is None else str(v) for k, v in limits_dict.items()})
        pipe.execute()
    except Exception as exc:
        logger.debug("Redis save_provider_state failed for %s: %s", name, exc)


def load_provider_state_redis(name: str) -> Optional[dict[str, Any]]:
    cli = _redis()
    if cli is None:
        return None
    try:
        skey = f"{_PROV_PREFIX}{name}:state"
        raw = cli.hgetall(skey)
        if not raw:
            return None
        wkey = f"{_PROV_PREFIX}{name}:win"
        win = cli.lrange(wkey, 0, 19) or []
        lkey = f"{_PROV_PREFIX}{name}:limits"
        limits = cli.hgetall(lkey) or {}
        return {"state": raw, "window": list(reversed(win)), "limits": limits}
    except Exception as exc:
        logger.debug("Redis load_provider_state failed for %s: %s", name, exc)
        return None


def acquire_probe_lock(name: str, ttl: int = 60) -> bool:
    """Ensure only one worker probes a provider at a time."""
    cli = _redis()
    if cli is None:
        return True
    try:
        return bool(cli.set(f"{_PROV_PREFIX}{name}:probe_lock", str(os.getpid()), nx=True, ex=ttl))
    except Exception:
        return True


def release_probe_lock(name: str) -> None:
    cli = _redis()
    if cli is None:
        return
    try:
        cli.delete(f"{_PROV_PREFIX}{name}:probe_lock")
    except Exception:
        pass


def swrr_next_redis(tier: str, weights: dict[str, float]) -> Optional[str]:
    """Smooth weighted round-robin step backed by Redis hash ``lyrica:lb:<tier>``."""
    cli = _redis()
    if cli is None or not weights:
        return None
    key = f"{_LB_PREFIX}{tier}"
    try:
        cur_raw = cli.hgetall(key) or {}
        total = sum(weights.values())
        best_name = None
        best_val = -1e18
        updated: dict[str, str] = {}
        for name, w in weights.items():
            cur = float(cur_raw.get(name, 0.0)) + w
            updated[name] = f"{cur:.6f}"
            if cur > best_val:
                best_val = cur
                best_name = name
        if best_name is not None:
            updated[best_name] = f"{(float(updated[best_name]) - total):.6f}"
            cli.hset(key, mapping=updated)
            cli.expire(key, 3600)
        return best_name
    except Exception as exc:
        logger.debug("Redis SWRR failed for tier %s: %s", tier, exc)
        return None


def save_all_disk(all_states: dict[str, dict[str, Any]]) -> None:
    """Persist provider states to ``cache_data/provider_state.json`` atomically."""
    try:
        from src.cache import _atomic_write
        with _DISK_LOCK:
            _atomic_write(_DISK_STATE_PATH, json.dumps(all_states, separators=(",", ":")))
    except Exception as exc:
        logger.debug("Disk provider_state save failed: %s", exc)


def load_all_disk() -> dict[str, dict[str, Any]]:
    try:
        with _DISK_LOCK:
            with open(_DISK_STATE_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
                return data if isinstance(data, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as exc:
        logger.debug("Disk provider_state load failed: %s", exc)
        return {}
