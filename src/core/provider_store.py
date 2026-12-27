"""Redis + disk persistence adapter for provider health, quotas, and SWRR state.

All operations fail open: Redis or disk errors are logged at debug level and
never raise into request handlers.
"""

from __future__ import annotations

import asyncio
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


def _decode_str(value: Any) -> str:
    return value.decode("utf-8", errors="replace") if isinstance(value, (bytes, bytearray)) else str(value)


def _decode_hash(raw: dict[Any, Any]) -> dict[str, str]:
    return {_decode_str(k): _decode_str(v) for k, v in raw.items()}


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
        return {
            "state": _decode_hash(raw),
            "window": [_decode_str(item) for item in reversed(win)],
            "limits": _decode_hash(limits),
        }
    except Exception as exc:
        logger.debug("Redis load_provider_state failed for %s: %s", name, exc)
        return None


_RELEASE_LOCK_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
"""

_SWRR_LUA = """
local key = KEYS[1]
local ttl = tonumber(ARGV[1])
local total = 0
local best_name = nil
local best_val = -1e18
local updates = {}
for i = 2, #ARGV, 2 do
  local name = ARGV[i]
  local w = tonumber(ARGV[i + 1])
  total = total + w
  local cur = tonumber(redis.call('HGET', key, name) or '0') + w
  updates[name] = cur
  if cur > best_val then
    best_val = cur
    best_name = name
  end
end
if best_name then
  updates[best_name] = updates[best_name] - total
  for name, val in pairs(updates) do
    redis.call('HSET', key, name, string.format('%.6f', val))
  end
  redis.call('EXPIRE', key, ttl)
end
return best_name
"""

_PROBE_TOKENS: dict[str, str] = {}
_PROBE_TOKENS_LOCK = threading.Lock()


def acquire_probe_lock(name: str, ttl: int = 60, token: Optional[str] = None) -> bool:
    """Ensure only one worker probes a provider at a time (ownership-tagged)."""
    cli = _redis()
    if cli is None:
        return True
    tok = token or f"{os.getpid()}:{threading.get_ident()}:{time.time_ns()}"
    try:
        acquired = bool(cli.set(f"{_PROV_PREFIX}{name}:probe_lock", tok, nx=True, ex=ttl))
        if acquired:
            with _PROBE_TOKENS_LOCK:
                _PROBE_TOKENS[name] = tok
        return acquired
    except Exception:
        return False


def release_probe_lock(name: str, token: Optional[str] = None) -> None:
    """Release probe lock only if this worker still owns it."""
    cli = _redis()
    with _PROBE_TOKENS_LOCK:
        tok = token or _PROBE_TOKENS.pop(name, None)
    if cli is None or not tok:
        return
    key = f"{_PROV_PREFIX}{name}:probe_lock"
    try:
        eval_fn = getattr(cli, "eval", None)
        if eval_fn is not None:
            eval_fn(_RELEASE_LOCK_LUA, 1, key, tok)
        elif cli.get(key) == tok:
            cli.delete(key)
    except Exception:
        pass


def swrr_next_redis(tier: str, weights: dict[str, float]) -> Optional[str]:
    """Atomic smooth weighted round-robin step backed by Redis hash ``lyrica:lb:<tier>``."""
    cli = _redis()
    if cli is None or not weights:
        return None
    key = f"{_LB_PREFIX}{tier}"
    try:
        eval_fn = getattr(cli, "eval", None)
        if eval_fn is not None:
            args: list[Any] = [3600]
            for name, w in weights.items():
                args.append(name)
                args.append(float(w))
            res = eval_fn(_SWRR_LUA, 1, key, *args)
            if isinstance(res, bytes):
                return res.decode("utf-8")
            return str(res) if res is not None else None
        return None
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


# ── Async wrappers (keep blocking Redis & disk I/O off the event loop) ──────

async def aredis_try_acquire_bucket(name: str, capacity: float, cost: int = 1) -> Optional[tuple[bool, float]]:
    return await asyncio.to_thread(redis_try_acquire_bucket, name, capacity, cost)


async def aredis_refund_token(name: str, capacity: float, cost: int = 1) -> None:
    await asyncio.to_thread(redis_refund_token, name, capacity, cost)


async def asave_provider_state_redis(
    name: str,
    state_dict: dict[str, Any],
    window: list[str],
    limits_dict: dict[str, Any],
) -> None:
    await asyncio.to_thread(save_provider_state_redis, name, state_dict, window, limits_dict)


async def aload_provider_state_redis(name: str) -> Optional[dict[str, Any]]:
    return await asyncio.to_thread(load_provider_state_redis, name)


async def aacquire_probe_lock(name: str, ttl: int = 60, token: Optional[str] = None) -> bool:
    return await asyncio.to_thread(acquire_probe_lock, name, ttl, token)


async def arelease_probe_lock(name: str, token: Optional[str] = None) -> None:
    await asyncio.to_thread(release_probe_lock, name, token)


async def aswrr_next_redis(tier: str, weights: dict[str, float]) -> Optional[str]:
    return await asyncio.to_thread(swrr_next_redis, tier, weights)


async def asave_all_disk(all_states: dict[str, dict[str, Any]]) -> None:
    await asyncio.to_thread(save_all_disk, all_states)


async def aload_all_disk() -> dict[str, dict[str, Any]]:
    return await asyncio.to_thread(load_all_disk)
