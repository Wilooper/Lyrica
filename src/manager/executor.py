"""Provider executor: sole caller of ``Provider.search()`` and ``Provider.get_lyrics()``.

Owns per-provider timeout, overall response deadline, hedging, ``ScopedHttp``
injection, candidate verification via ``checker.py``, and ``ManagerResult``.
"""

from __future__ import annotations

import asyncio
import time
from typing import Any

from src.core import providers as _legacy_providers
from src.core.tiers import tier_rank
from src.logger import get_logger
from src.manager.checker import (
    ManagerResult,
    candidate_and_lyrics_to_dict,
    verify_candidate_lyrics,
)
from src.manager.http import ScopedHttp, resolve_credentials
from src.providers.contract import (
    Provider,
    ProviderAuthError,
    ProviderBadResponse,
    ProviderConnectError,
    ProviderError,
    ProviderHTTPError,
    ProviderRateLimited,
    ProviderTimeout,
    Query,
)

logger = get_logger("manager.executor")


async def execute_provider(
    provider: Provider,
    query: Query,
    *,
    timeout_s: float | None = None,
    meta: dict[str, Any] | None = None,
) -> ManagerResult:
    """Execute one ``Provider`` through ``search()`` -> ``get_lyrics()``."""
    m = meta if meta is not None else {"attempts": [], "errors": [], "not_found": [], "rejected": [], "skipped": [], "held": []}
    ok_creds, missing = resolve_credentials(provider.credentials)
    if not ok_creds:
        m["skipped"].append({"provider": provider.name, "reason": f"missing_credentials:{','.join(missing)}"})
        return ManagerResult(status="incomplete", meta=m)

    allowed, reason = await _legacy_providers.atry_acquire(provider.name, cost=1)
    if not allowed:
        st = _legacy_providers.get_state(provider.name)
        bucket = "held" if reason in ("held", "disabled", "suspect") else "skipped"
        m[bucket].append({"provider": provider.name, "reason": reason, "breaker": st.state})
        return ManagerResult(status="incomplete", meta=m)

    http = ScopedHttp(
        provider.name,
        credentials=provider.credentials,
        default_timeout_s=timeout_s or provider.default_timeout_s,
        proxy_default=getattr(provider, "proxy_default", False),
    )
    deadline = timeout_s or provider.default_timeout_s
    t0 = time.perf_counter()
    m["attempts"].append(provider.name)

    try:
        candidates = await asyncio.wait_for(provider.search(query, http), timeout=deadline)
    except asyncio.TimeoutError:
        _legacy_providers.record_outcome(provider.name, "fail", time.perf_counter() - t0, error="timeout")
        m["errors"].append({"provider": provider.name, "error": "timeout"})
        return ManagerResult(status="incomplete", meta=m)
    except ProviderRateLimited as exc:
        _legacy_providers.record_outcome(
            provider.name, "limited", time.perf_counter() - t0, status=429, retry_after=exc.retry_after
        )
        m["errors"].append({"provider": provider.name, "error": "rate_limited"})
        return ManagerResult(status="incomplete", meta=m)
    except ProviderAuthError as exc:
        _legacy_providers.record_outcome(provider.name, "auth", time.perf_counter() - t0, status=exc.status)
        m["errors"].append({"provider": provider.name, "error": f"auth_{exc.status}"})
        return ManagerResult(status="incomplete", meta=m)
    except (ProviderTimeout, ProviderConnectError, ProviderHTTPError, ProviderBadResponse, ProviderError) as exc:
        _legacy_providers.record_outcome(provider.name, "fail", time.perf_counter() - t0, error=type(exc).__name__)
        m["errors"].append({"provider": provider.name, "error": type(exc).__name__})
        return ManagerResult(status="incomplete", meta=m)

    if not candidates:
        _legacy_providers.record_outcome(provider.name, "ok", time.perf_counter() - t0, not_found=True)
        m["not_found"].append(provider.name)
        return ManagerResult(status="not_found", meta=m)

    saw_reject = False
    saw_error = False
    for cand in candidates[:3]:
        raw = cand.lyrics
        if raw is None:
            try:
                raw = await asyncio.wait_for(provider.get_lyrics(cand, query.want_tier, http), timeout=deadline)
            except (asyncio.TimeoutError, ProviderError) as exc:
                saw_error = True
                m["errors"].append({"provider": provider.name, "error": type(exc).__name__})
                continue
        if raw is None:
            continue

        result_dict = candidate_and_lyrics_to_dict(provider.name, cand, raw)
        accepted, verdict, tier = verify_candidate_lyrics(
            query.artist,
            query.song,
            result_dict,
            expected_duration_ms=query.duration_ms,
        )
        if accepted:
            _legacy_providers.record_outcome(provider.name, "ok", time.perf_counter() - t0)
            return ManagerResult(
                status="found",
                data=result_dict,
                tier=tier,
                source=provider.name,
                meta=m,
            )
        saw_reject = True
        m["rejected"].append({"provider": provider.name, "reason": verdict.get("reason", "rejected")})

    if saw_error:
        _legacy_providers.record_outcome(provider.name, "fail", time.perf_counter() - t0, error="get_lyrics_failed")
        return ManagerResult(status="incomplete", meta=m)
    if saw_reject:
        _legacy_providers.record_outcome(provider.name, "ok", time.perf_counter() - t0, not_found=True)
        return ManagerResult(status="incomplete", meta=m)
    _legacy_providers.record_outcome(provider.name, "ok", time.perf_counter() - t0, not_found=True)
    m["not_found"].append(provider.name)
    return ManagerResult(status="not_found", meta=m)


async def execute_with_hedging(
    providers: list[Provider],
    query: Query,
    *,
    deadline_s: float = 20.0,
    hedge_delay_s: float = 3.0,
    max_parallel: int = 2,
    meta: dict[str, Any] | None = None,
) -> ManagerResult:
    """Run ranked ``providers`` with overall deadline and hedged second call."""
    m: dict[str, Any] = meta if meta is not None else {
        "attempts": [], "errors": [], "not_found": [], "rejected": [], "skipped": [], "held": []
    }
    if not providers:
        return ManagerResult(status="incomplete", meta=m)

    loop = asyncio.get_running_loop()
    end = loop.time() + max(1.0, min(deadline_s, 60.0))
    active: dict[asyncio.Task[ManagerResult], Provider] = {}
    idx = 0
    best_found: ManagerResult | None = None
    saw_incomplete = False

    def _launch() -> None:
        nonlocal idx
        if idx >= len(providers):
            return
        p = providers[idx]
        idx += 1
        t = asyncio.create_task(execute_provider(p, query, meta=m))
        active[t] = p

    try:
        _launch()
        want_rank = tier_rank(query.want_tier)
        while active:
            remaining = max(0.0, end - loop.time())
            if remaining <= 0:
                saw_incomplete = True
                break
            wait_for = (
                min(remaining, hedge_delay_s)
                if len(active) < max_parallel and idx < len(providers)
                else remaining
            )
            done, _ = await asyncio.wait(set(active.keys()), timeout=wait_for, return_when=asyncio.FIRST_COMPLETED)
            if not done:
                if len(active) < max_parallel and idx < len(providers) and loop.time() < end:
                    _launch()
                    continue
                saw_incomplete = True
                break
            for task in done:
                active.pop(task, None)
                try:
                    res = task.result()
                except Exception:
                    saw_incomplete = True
                    continue
                if res.status == "found" and res.data is not None:
                    if tier_rank(res.tier or "plain") >= want_rank:
                        return res
                    if best_found is None:
                        best_found = res
                elif res.status == "incomplete":
                    saw_incomplete = True
            if not active and idx < len(providers) and loop.time() < end:
                _launch()
    finally:
        for task in list(active.keys()):
            if not task.done():
                task.cancel()

    if best_found is not None:
        return best_found
    return ManagerResult(status="incomplete" if saw_incomplete else "not_found", meta=m)
