"""Self-diagnostic checks shared by ``python -m src.cli doctor`` and ``GET /admin/doctor``."""

from __future__ import annotations

import asyncio
import importlib.util
import os
import shutil
import sys
from typing import Any

from src.config import ADMIN_KEY, LYRICA_DATA_DIR, REDIS_URL
from src.core.profiles import resolve_profile


def _check(name: str, status: str, detail: str, fix: str = "") -> dict[str, str]:
    return {"name": name, "status": status, "detail": detail, "fix": fix}


async def _probe_canaries(timeout_s: float = 4.0) -> list[dict[str, str]]:
    from src.fetch_controller import ALL_FETCHERS

    async def _one(name: str, fetcher) -> dict[str, str]:
        canary = getattr(fetcher, "canary", None)
        if not canary:
            return _check(f"reachability:{name}", "OK", "no canary configured", "")
        artist, song = canary
        try:
            res = await asyncio.wait_for(fetcher.fetch(artist, song, timestamps=False), timeout=timeout_s)
            if res:
                return _check(f"reachability:{name}", "OK", f"canary '{artist} - {song}' reachable", "")
            return _check(f"reachability:{name}", "WARN", "canary returned no lyrics", "Provider may be geo-blocked or missing canary")
        except Exception as exc:
            return _check(f"reachability:{name}", "WARN", f"unreachable: {type(exc).__name__}", "Check outbound internet/DNS or proxy settings")

    tasks = [_one(n, f) for n, f in ALL_FETCHERS.items()]
    if not tasks:
        return []
    return list(await asyncio.gather(*tasks))


def run_doctor_sync(*, check_network: bool = True) -> dict[str, Any]:
    checks: list[dict[str, str]] = []

    # 1. Python & packages
    py_ok = sys.version_info >= (3, 11)
    checks.append(_check(
        "python_version",
        "OK" if py_ok else "FAIL",
        f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}",
        "" if py_ok else "Upgrade to Python 3.11+",
    ))

    for pkg, required in (("fastapi", True), ("uvicorn", True), ("httpx", True), ("orjson", False), ("uvloop", False)):
        if pkg == "uvloop" and sys.platform == "win32":
            checks.append(_check("package:uvloop", "OK", "N/A (not supported on Windows)", ""))
            continue
        present = importlib.util.find_spec(pkg) is not None
        status = "OK" if present else ("FAIL" if required else "WARN")
        fix = "" if present else f"pip install {pkg}"
        checks.append(_check(f"package:{pkg}", status, "installed" if present else "missing", fix))

    # 2. Data dir & disk space
    try:
        os.makedirs(LYRICA_DATA_DIR, exist_ok=True)
        probe_file = os.path.join(LYRICA_DATA_DIR, ".doctor_write_test")
        with open(probe_file, "w", encoding="utf-8") as f:
            f.write("ok")
        os.remove(probe_file)
        usage = shutil.disk_usage(LYRICA_DATA_DIR)
        free_mb = int(usage.free // (1024 * 1024))
        checks.append(_check(
            "data_dir",
            "OK" if free_mb >= 50 else "WARN",
            f"{LYRICA_DATA_DIR} writable ({free_mb} MB free)",
            "" if free_mb >= 50 else "Free up disk space under LYRICA_DATA_DIR",
        ))
    except OSError as exc:
        checks.append(_check("data_dir", "FAIL", f"{LYRICA_DATA_DIR} not writable: {exc}", "Mount a writable volume at LYRICA_DATA_DIR"))

    # 3. Redis
    if REDIS_URL:
        try:
            from src.cache import get_redis_client
            rcli = get_redis_client()
            if rcli is None:
                checks.append(_check("redis", "WARN", "REDIS_URL set but client unavailable", "Verify REDIS_URL and network connectivity"))
            else:
                info = rcli.info("server")
                mem_info = rcli.info("memory")
                policy = mem_info.get("maxmemory_policy") or "unknown"
                ver = info.get("redis_version", "unknown")
                checks.append(_check("redis", "OK", f"connected (v{ver}, maxmemory-policy={policy})", ""))
                if policy == "allkeys-lru":
                    checks.append(_check(
                        "redis_eviction_policy",
                        "WARN",
                        "maxmemory-policy=allkeys-lru can evict provider health/disabled state (lyrica:prov:*)",
                        "Configure Redis with --maxmemory-policy volatile-lru",
                    ))
                else:
                    checks.append(_check("redis_eviction_policy", "OK", f"policy={policy}", ""))
        except Exception as exc:
            checks.append(_check("redis", "WARN", f"unreachable: {exc}", "Check Redis server status or unset REDIS_URL"))
    else:
        checks.append(_check("redis", "OK", "not configured (using local L1+L3+SQLite)", ""))

    # 4. Token-gated providers
    for env_name, prov in (("GENIUS_TOKEN", "genius"), ("APPLE_MUSIC_DEVELOPER_TOKEN", "apple_music")):
        has_tok = bool(os.getenv(env_name, "").strip())
        checks.append(_check(
            f"token:{prov}",
            "OK" if has_tok else "WARN",
            "configured" if has_tok else "skipped (no token)",
            "" if has_tok else f"Set {env_name} in .env to enable {prov}",
        ))

    # 5. Proxy sanity
    proxy_url = os.getenv("PROXY_URL", "").strip()
    if proxy_url:
        ok_scheme = proxy_url.startswith(("http://", "https://", "socks5://"))
        checks.append(_check(
            "proxy_url",
            "OK" if ok_scheme else "FAIL",
            "configured" if ok_scheme else "invalid PROXY_URL scheme",
            "" if ok_scheme else "Use http://, https://, or socks5:// in PROXY_URL",
        ))
    else:
        checks.append(_check("proxy_url", "OK", "not set (direct connections)", ""))

    # 6. Security & Profile
    checks.append(_check(
        "admin_key",
        "OK" if bool(ADMIN_KEY) else "FAIL",
        "configured" if ADMIN_KEY else "missing",
        "" if ADMIN_KEY else "Set ADMIN_KEY in .env or ensure LYRICA_DATA_DIR is writable",
    ))
    trust_proxy = os.getenv("TRUST_PROXY", "0").strip()
    checks.append(_check(
        "trust_proxy",
        "OK",
        f"TRUST_PROXY={trust_proxy}",
        "Set TRUST_PROXY=1 if running behind nginx/Caddy/Cloudflare" if trust_proxy in ("0", "false", "") else "",
    ))

    prof = resolve_profile()
    checks.append(_check(
        "profile",
        "OK",
        f"{prof.name} ({prof.reason}): workers={prof.workers}, l1_max_mb={prof.l1_max_mb}, conc={prof.lookup_concurrency}",
        "",
    ))

    if check_network:
        try:
            net_checks = asyncio.run(_probe_canaries())
            checks.extend(net_checks)
        except RuntimeError:
            # Already inside a running event loop; caller should await _probe_canaries() if needed
            pass

    has_fail = any(c["status"] == "FAIL" for c in checks)
    return {"ok": not has_fail, "profile": prof.name, "checks": checks}
