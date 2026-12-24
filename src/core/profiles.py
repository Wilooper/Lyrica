"""Hardware-aware runtime profiles and data-directory resolution (S1, S2)."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

from src.logger import get_logger

logger = get_logger("profiles")

PROFILES: dict[str, dict[str, int | bool]] = {
    "low": {
        "workers": 1,
        "l1_max_mb": 32,
        "lookup_concurrency": 8,
        "httpx_keepalive": 10,
        "fast_max_parallel": 1,
        "warmup": False,
        "provider_index": True,
    },
    "balanced": {
        "workers": min(2, os.cpu_count() or 1),
        "l1_max_mb": 96,
        "lookup_concurrency": 30,
        "httpx_keepalive": 25,
        "fast_max_parallel": 2,
        "warmup": True,
        "provider_index": True,
    },
    "high": {
        "workers": min(4, os.cpu_count() or 1),
        "l1_max_mb": 256,
        "lookup_concurrency": 80,
        "httpx_keepalive": 50,
        "fast_max_parallel": 3,
        "warmup": True,
        "provider_index": True,
    },
}


@dataclass(frozen=True)
class ResolvedProfile:
    name: str
    reason: str
    workers: int
    l1_max_mb: int
    lookup_concurrency: int
    httpx_keepalive: int
    fast_max_parallel: int
    warmup: bool
    provider_index: bool


def get_data_dir() -> str:
    """Return the persistent data directory (``LYRICA_DATA_DIR``, default ``./data``)."""
    d = os.getenv("LYRICA_DATA_DIR", "").strip()
    if d:
        return d
    return os.path.join(os.getcwd(), "data")


def _detect_cgroup_memory_mb() -> Optional[int]:
    """Read container memory limit from cgroup v2 or v1, returning MB or None."""
    for path in (
        "/sys/fs/cgroup/memory.max",
        "/sys/fs/cgroup/memory/memory.limit_in_bytes",
    ):
        try:
            with open(path, "r", encoding="utf-8") as f:
                raw = f.read().strip()
            if not raw or raw == "max":
                continue
            val = int(raw)
            # Ignore effectively unlimited cgroup values (>= 64 GiB or ~2^63)
            if val <= 0 or val >= (64 * 1024 * 1024 * 1024):
                continue
            return max(1, val // (1024 * 1024))
        except OSError:
            continue
        except ValueError:
            continue
    return None


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        return default


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def resolve_profile(explicit: Optional[str] = None) -> ResolvedProfile:
    """Resolve the active profile (``low|balanced|high``) and apply env overrides."""
    req = (explicit or os.getenv("LYRICA_PROFILE", "")).strip().lower()
    if req in PROFILES:
        name = req
        reason = "configured via LYRICA_PROFILE"
    else:
        mem_mb = _detect_cgroup_memory_mb()
        if mem_mb is not None:
            if mem_mb <= 512:
                name = "low"
            elif mem_mb < 2048:
                name = "balanced"
            else:
                name = "high"
            reason = f"auto-detected from cgroup memory limit ({mem_mb} MB)"
        else:
            cpus = os.cpu_count() or 1
            name = "balanced" if cpus <= 4 else "high"
            reason = f"auto-detected from CPU count ({cpus} CPUs)"

    base = PROFILES[name]
    return ResolvedProfile(
        name=name,
        reason=reason,
        workers=max(1, _env_int("WEB_CONCURRENCY", int(base["workers"]))),
        l1_max_mb=max(1, _env_int("LYRICA_L1_MAX_MB", int(base["l1_max_mb"]))),
        lookup_concurrency=max(1, _env_int("LYRICA_MAX_CONCURRENT_LOOKUPS", int(base["lookup_concurrency"]))),
        httpx_keepalive=max(1, _env_int("LYRICA_HTTPX_KEEPALIVE", int(base["httpx_keepalive"]))),
        fast_max_parallel=max(1, _env_int("LYRICA_FAST_MAX_PARALLEL", int(base["fast_max_parallel"]))),
        warmup=_env_bool("LYRICA_WARMUP", bool(base["warmup"])),
        provider_index=_env_bool("LYRICA_PROVIDER_INDEX", bool(base["provider_index"])),
    )
