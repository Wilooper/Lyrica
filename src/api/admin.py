"""Native admin routes: cache, proxy pool, and config management.

Admin auth accepts a Bearer token (preferred) or the legacy X-ADMIN-KEY header.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse

from src.cache import clear_cache
from src.logger import get_logger
from src.proxy_manager import get_proxy_manager
from src.lyrics_core import _admin_key_ok, _error_details, _sanitize_text
from src.user_config import get_user_config, reload_user_config

from .deps import _client_key, client_ip_info, rate_limit
from .docs import ADMIN_AUTH, PROXY_BODY_DOC
from .meta import (
    _now,
    build_cache_stats_payload,
    build_providers_health_payload,
    provider_details,
    redis_status as check_redis_status,
)

router = APIRouter()
logger = get_logger("api.admin")

_ADMIN_MAX_FAILURES = max(1, int(os.getenv("LYRICA_ADMIN_MAX_FAILURES", "5")))
_ADMIN_FAILURE_WINDOW = max(10, int(os.getenv("LYRICA_ADMIN_FAILURE_WINDOW", "300")))
_ADMIN_LOCKOUT_SECONDS = max(10, int(os.getenv("LYRICA_ADMIN_LOCKOUT_SECONDS", "300")))
_ADMIN_MAX_TRACKED = 5000

_admin_lock = threading.Lock()
_admin_failures: dict[str, deque[float]] = {}
_admin_lockouts: dict[str, float] = {}


def _supplied_key(request: Request) -> str | None:
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip()
    return None


def _prune_admin_tracking_locked(now: float) -> None:
    for k in [k for k, exp in _admin_lockouts.items() if exp <= now]:
        _admin_lockouts.pop(k, None)
    cutoff = now - _ADMIN_FAILURE_WINDOW
    for k in [k for k, dq in _admin_failures.items() if not dq or dq[-1] <= cutoff]:
        _admin_failures.pop(k, None)
    while len(_admin_failures) > _ADMIN_MAX_TRACKED:
        _admin_failures.pop(next(iter(_admin_failures)), None)


def is_admin_request(request: Request, *, record_failure: bool = True) -> bool:
    """Return True if the request carries a valid ``Authorization: Bearer`` admin key.

    Missing headers return ``False`` without incrementing brute-force lockout
    counters so accidental unauthenticated hits cannot lock out an operator.
    Only supplied invalid tokens count toward the lockout threshold.
    """
    supplied = _supplied_key(request)
    if not record_failure:
        return bool(supplied) and _admin_key_ok(supplied)
    if supplied is None:
        return False

    client = _client_key(request)
    now = time.time()
    with _admin_lock:
        if len(_admin_failures) > _ADMIN_MAX_TRACKED or len(_admin_lockouts) > _ADMIN_MAX_TRACKED:
            _prune_admin_tracking_locked(now)
        locked_until = _admin_lockouts.get(client)
        if locked_until is not None:
            if now < locked_until:
                retry = max(1, int(locked_until - now))
                raise HTTPException(
                    status_code=429,
                    headers={"Retry-After": str(retry)},
                    detail={"message": "Too many failed admin authentication attempts. Try again later."},
                )
            _admin_lockouts.pop(client, None)

    if _admin_key_ok(supplied):
        with _admin_lock:
            _admin_failures.pop(client, None)
            _admin_lockouts.pop(client, None)
        return True

    with _admin_lock:
        dq = _admin_failures.setdefault(client, deque())
        cutoff = now - _ADMIN_FAILURE_WINDOW
        while dq and dq[0] <= cutoff:
            dq.popleft()
        dq.append(now)
        if len(dq) >= _ADMIN_MAX_FAILURES:
            _admin_lockouts[client] = now + _ADMIN_LOCKOUT_SECONDS
            dq.clear()
    return False


def _admin_ok(request: Request) -> bool:
    return is_admin_request(request, record_failure=True)


def _unauthorized(message: str = "Unauthorized") -> JSONResponse:
    return JSONResponse({"status": "error", "error": {"message": message}}, status_code=403)


@router.get("/admin", tags=["Admin"], summary="Consolidated admin diagnostics", dependencies=[Depends(rate_limit), *ADMIN_AUTH])
def admin_overview(request: Request):
    """Consolidated admin endpoint: Redis, cache, providers, proxies (with credentials), config, and logs."""
    if not _admin_ok(request):
        return _unauthorized("Unauthorized — admin Bearer token required")
    from src import __version__
    from src.core.negative_cache import negative_cache
    from src.core.profiles import resolve_profile
    from src.core.provider_index import get_provider_index
    from src.core.singleflight import singleflight
    from src.logger import get_recent_logs

    prof = resolve_profile()
    cstats = build_cache_stats_payload(include_details=True)
    pm = get_proxy_manager()
    return {
        "status": "success",
        "version": __version__,
        "uptime_s": int(time.time() - _START_TIME),
        "profile": {
            "name": prof.name,
            "reason": prof.reason,
            "workers": prof.workers,
            "l1_max_mb": prof.l1_max_mb,
            "lookup_concurrency": prof.lookup_concurrency,
        },
        "redis": {
            "status": check_redis_status(),
            **(cstats.get("redis_l2") or {}),
        },
        "cache": cstats,
        "singleflight": singleflight.stats(),
        "negative_cache": negative_cache.stats(),
        "providers": {
            "details": provider_details(),
            "health": build_providers_health_payload(include_details=True),
        },
        "proxies": {
            "pool_size": pm.size(),
            "items": pm.list_full(),
        },
        "config": get_user_config().to_dict(),
        "index": get_provider_index().get_stats(),
        "recent_logs": get_recent_logs(),
        "timestamp": _now(),
    }


@router.get("/admin/client-ip", tags=["Admin"], summary="Resolved client IP diagnostics", dependencies=[Depends(rate_limit), *ADMIN_AUTH])
def admin_client_ip(request: Request):
    """Show the direct peer, X-Forwarded-For header, and resolved rate-limit key (admin only)."""
    if not _admin_ok(request):
        return _unauthorized("Unauthorized — admin key required")
    info = client_ip_info(request)
    return {
        "status": "success",
        "peer": info["peer"],
        "header": info["header"],
        "resolved_key": info["resolved_key"],
        "client_key": info["resolved_key"],
        "trusted": info["trusted"],
        "hops": info["hops"],
        "timestamp": _now(),
    }


@router.get("/admin/cache", tags=["Admin"], summary="Admin cache & Redis statistics", dependencies=[Depends(rate_limit), *ADMIN_AUTH])
def route_cache_stats(request: Request):
    """Cache & Redis statistics (admin only)."""
    if not _admin_ok(request):
        return _unauthorized("Unauthorized — admin Bearer token required")
    try:
        stats = build_cache_stats_payload(include_details=True)
        return {"status": "success", "redis": check_redis_status(), **stats}
    except Exception as exc:
        logger.error("Cache stats error: %s", exc)
        return JSONResponse(
            {"status": "error", "error": {"message": "Failed to retrieve cache stats", "timestamp": _now()}},
            status_code=500,
        )


@router.delete("/admin/cache", tags=["Admin"], summary="Clear all caches", dependencies=[Depends(rate_limit), *ADMIN_AUTH])
def route_clear_cache(request: Request):
    """Clear all caches (admin only)."""
    if not _admin_ok(request):
        return _unauthorized("Unauthorized — admin Bearer token required")
    try:
        result = clear_cache()
        logger.info("Cache cleared")
        return {"status": "success", "details": result}
    except Exception as exc:
        logger.error("Cache clear error: %s", exc)
        return JSONResponse(
            {"status": "error", "error": {"message": "Failed to clear cache", "timestamp": _now()}},
            status_code=500,
        )


# ── Proxy pool ──────────────────────────────────────────────────────────────

@router.post(
    "/proxy/set",
    tags=["Admin"],
    summary="Add a proxy to the pool",
    dependencies=[Depends(rate_limit), *ADMIN_AUTH],
    openapi_extra=PROXY_BODY_DOC,
)
async def proxy_set(request: Request):
    if not _admin_ok(request):
        return _unauthorized("Unauthorized — admin key required")
    body = await _json_body(request)
    proxy_url = _sanitize_text(body.get("proxy") or "", 2048)
    if not proxy_url:
        return JSONResponse({"status": "error", "error": {"message": "`proxy` field is required"}}, status_code=400)
    from src.proxy_manager import _validate_proxy

    if not _validate_proxy(proxy_url):
        return JSONResponse(
            {"status": "error", "error": {"message": "Invalid proxy URL (scheme must be http, https, or socks5)"}},
            status_code=400,
        )
    added = get_proxy_manager().add(proxy_url)
    return {
        "status": "success" if added else "skipped",
        "message": "Proxy added" if added else "Proxy already in pool",
        "pool_size": get_proxy_manager().size(),
    }


# DELETE is the documented verb; POST stays as a hidden alias for old clients.
@router.delete(
    "/proxy/remove",
    tags=["Admin"],
    summary="Remove a proxy from the pool",
    dependencies=[Depends(rate_limit), *ADMIN_AUTH],
    openapi_extra=PROXY_BODY_DOC,
)
async def proxy_remove(request: Request):
    if not _admin_ok(request):
        return _unauthorized("Unauthorized — admin key required")
    body = await _json_body(request)
    proxy_url = _sanitize_text(body.get("proxy") or "", 2048)
    if not proxy_url:
        return JSONResponse({"status": "error", "error": {"message": "`proxy` field is required"}}, status_code=400)
    removed = get_proxy_manager().remove(proxy_url)
    return {
        "status": "success" if removed else "not_found",
        "message": "Proxy removed" if removed else "Proxy not found in pool",
        "pool_size": get_proxy_manager().size(),
    }


@router.get("/proxy/list", tags=["Admin"], summary="List proxies (masked)", dependencies=[Depends(rate_limit), *ADMIN_AUTH])
def proxy_list(request: Request):
    if not _admin_ok(request):
        return _unauthorized("Unauthorized — admin key required")
    return {
        "status": "success",
        "pool_size": get_proxy_manager().size(),
        "proxies": get_proxy_manager().list_masked(),
    }


@router.post("/proxy/clear", tags=["Admin"], summary="Remove every proxy", dependencies=[Depends(rate_limit), *ADMIN_AUTH])
def proxy_clear(request: Request):
    if not _admin_ok(request):
        return _unauthorized("Unauthorized — admin key required")
    count = get_proxy_manager().clear()
    return {"status": "success", "message": f"{count} proxies removed", "pool_size": 0}


# ── Config reload (admin-only) ─────────────────────────────────────────────

@router.post("/reload", tags=["Admin"], summary="Reload .lyrica.config", dependencies=[Depends(rate_limit), *ADMIN_AUTH])
def config_reload(request: Request):
    if not _admin_ok(request):
        return _unauthorized("Unauthorized — admin Bearer token required")
    try:
        cfg = reload_user_config()
        return {"status": "success", "message": "Config reloaded", "config": cfg.to_dict(), "timestamp": _now()}
    except Exception as exc:
        logger.error("Config reload error: %s", exc)
        return JSONResponse({"status": "error", "error": {"message": "Failed to reload config", **_error_details(exc)}}, status_code=500)


_MAX_ADMIN_BODY_BYTES = 16 * 1024


async def _json_body(request: Request) -> dict:
    try:
        raw = await request.body()
        if len(raw) > _MAX_ADMIN_BODY_BYTES:
            return {}
        import json
        data = json.loads(raw)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


# ── Provider health & admin controls ───────────────────────────────────────

@router.get("/admin/providers", tags=["Admin"], summary="Provider health & load-balancer state", dependencies=[Depends(rate_limit), *ADMIN_AUTH])
def admin_providers_list(request: Request):
    if not _admin_ok(request):
        return _unauthorized("Unauthorized — admin key required")
    return {
        "status": "success",
        "providers": provider_details(),
        "health": build_providers_health_payload(include_details=True),
        "timestamp": _now(),
    }


@router.post("/admin/providers/{name}/{action}", tags=["Admin"], summary="Hold, release, enable, or disable a provider", dependencies=[Depends(rate_limit), *ADMIN_AUTH])
def admin_provider_action(
    request: Request,
    name: str,
    action: str,
    seconds: int | None = Query(None, description="Optional hold duration in seconds (for action=hold)."),
):
    if not _admin_ok(request):
        return _unauthorized("Unauthorized — admin key required")
    from src.core import providers
    from src.fetch_controller import _SOURCE_BY_ID

    pname = name.strip().lower()
    if pname not in set(_SOURCE_BY_ID.values()):
        return JSONResponse({"status": "error", "error": {"message": f"Unknown provider: {name}"}}, status_code=404)

    act = action.strip().lower()
    if act == "hold":
        snap = providers.hold_provider(pname, seconds=seconds)
    elif act == "release":
        snap = providers.release_provider(pname)
    elif act == "enable":
        snap = providers.enable_provider(pname)
    elif act == "disable":
        snap = providers.disable_provider(pname)
    else:
        return JSONResponse(
            {"status": "error", "error": {"message": f"Invalid action {action!r}; expected hold|release|enable|disable"}},
            status_code=400,
        )
    return {"status": "success", "provider": pname, "action": act, "health": snap, "timestamp": _now()}


_START_TIME = time.time()

_STATUS_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Lyrica Admin Status</title>
<style>
:root{color-scheme:light dark;--bg:#fff;--fg:#111;--card:#f6f7f9;--border:#d8dce2;--muted:#666;--ok:#15803d;--warn:#b45309;--bad:#b91c1c}
@media(prefers-color-scheme:dark){:root{--bg:#0d1117;--fg:#e6edf3;--card:#161b22;--border:#30363d;--muted:#8b949e;--ok:#3fb950;--warn:#d29922;--bad:#f85149}}
body{font-family:system-ui,sans-serif;background:var(--bg);color:var(--fg);margin:0;padding:16px;font-size:14px}
header{display:flex;flex-wrap:wrap;gap:12px;align-items:center;justify-content:space-between;margin-bottom:16px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(220px,1fr));gap:12px;margin-bottom:16px}
.card{background:var(--card);border:1px solid var(--border);border-radius:8px;padding:12px}
table{width:100%;border-collapse:collapse;background:var(--card);border:1px solid var(--border);border-radius:8px;overflow:hidden;margin-bottom:16px}
th,td{padding:8px 10px;border-bottom:1px solid var(--border);text-align:left;font-size:13px}
button{padding:4px 8px;border:1px solid var(--border);background:var(--bg);color:var(--fg);border-radius:4px;cursor:pointer;margin-right:4px}
button:hover{opacity:.8}
.s-healthy{color:var(--ok);font-weight:600}.s-degraded,.s-probing,.s-suspect{color:var(--warn);font-weight:600}.s-held,.s-disabled{color:var(--bad);font-weight:600}
pre{background:var(--card);border:1px solid var(--border);padding:10px;border-radius:8px;overflow:auto;max-height:240px;font-size:12px}
</style>
</head>
<body>
<header>
  <div><strong style="font-size:18px">Lyrica Admin Status</strong> <span id="meta" style="color:var(--muted);margin-left:8px"></span></div>
  <div><button onclick="askKey(true)">Change Key</button><button onclick="refresh()">Refresh</button></div>
</header>
<div class="grid" id="cards"></div>
<table><thead><tr><th>Provider</th><th>State</th><th>Weight</th><th>Headroom</th><th>p50 / p95</th><th>Strikes</th><th>Last Error</th><th>Actions</th></tr></thead><tbody id="provs"></tbody></table>
<h3 style="margin:8px 0">Recent Warnings / Errors</h3>
<pre id="logs">Loading...</pre>
<script>
const K='lyrica_admin_key';
function esc(v){return String(v==null?'':v).replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));}
function askKey(force){let k=sessionStorage.getItem(K);if(!k||force){k=prompt('Enter Lyrica ADMIN_KEY:')||'';if(k)sessionStorage.setItem(K,k);}return k;}
async function api(path,method='GET'){const k=askKey(false);const r=await fetch(path,{method,headers:{'Authorization':'Bearer '+k}});if(r.status===401||r.status===403){sessionStorage.removeItem(K);throw new Error('Unauthorized');}return r.json();}
async function act(p,a){await api(`/admin/providers/${encodeURIComponent(p)}/${encodeURIComponent(a)}`,'POST');refresh();}
async function refresh(){try{
  const d=await api('/admin');
  document.getElementById('meta').textContent=`v${d.version} | profile=${d.profile.name} | uptime=${d.uptime_s}s | redis=${d.redis.status}`;
  const c=d.cache,idx=d.index;
  document.getElementById('cards').innerHTML=`
    <div class="card"><b>L1 Cache</b><div>${(c.l1_bytes/1048576).toFixed(2)} / ${(c.l1_max_bytes/1048576).toFixed(0)} MB</div><div style="color:var(--muted)">entries=${Number(c.l1_entries)||0} evictions=${Number(c.l1_evictions)||0}</div></div>
    <div class="card"><b>Provider Index</b><div>${esc(idx.mode)} (${Number(idx.total_rows)||0} rows)</div><div style="color:var(--muted)">tracked=${Object.keys(idx.providers||{}).length} providers</div></div>
    <div class="card"><b>Profile</b><div>${esc(d.profile.name)} (${esc(d.profile.reason)})</div><div style="color:var(--muted)">conc=${Number(d.profile.lookup_concurrency)||0} workers=${Number(d.profile.workers)||0}</div></div>`;
  const rows=Object.entries((d.providers&&d.providers.health)||{}).map(([n,p])=>{
    const hold=p.hold_until>0?` (${Math.max(0,Math.round(p.hold_until-Date.now()/1000))}s)`:'';
    const en=esc(n),es=esc(p.state),ea=p.disabled?'enable':'disable';
    return `<tr><td><b>${en}</b></td><td class="s-${es}">${es}${esc(hold)}</td><td>${Number(p.weight)||0}</td><td>${Number(p.headroom)||0}</td><td>${Number(p.p50_ms)||0} / ${Number(p.p95_ms)||0} ms</td><td>${Number(p.strikes)||0}</td><td style="color:var(--muted)">${esc(p.last_error||'-')}</td><td><button onclick="act(this.dataset.p,'hold')" data-p="${en}">Hold</button><button onclick="act(this.dataset.p,'release')" data-p="${en}">Release</button><button onclick="act(this.dataset.p,'${ea}')" data-p="${en}">${p.disabled?'Enable':'Disable'}</button></td></tr>`;
  }).join('');
  document.getElementById('provs').innerHTML=rows;
  document.getElementById('logs').textContent=(d.recent_logs||[]).map(l=>`${l.ts} [${l.level}] ${l.logger}: ${l.message}`).join('\\n')||'No recent warnings/errors.';
}catch(e){document.getElementById('logs').textContent='Error: '+e.message;}}
refresh();setInterval(refresh,5000);
</script>
</body>
</html>"""


@router.get("/admin/status", include_in_schema=False)
def admin_status_page():
    return HTMLResponse(_STATUS_HTML)


@router.get("/admin/doctor", tags=["Admin"], summary="Run self-diagnostic checks", dependencies=[Depends(rate_limit), *ADMIN_AUTH])
async def admin_doctor(request: Request, network: bool = Query(False, description="Also probe provider canaries")):
    if not _admin_ok(request):
        return _unauthorized("Unauthorized — admin key required")
    from src.core.doctor import _probe_canaries, run_doctor_sync

    report = run_doctor_sync(check_network=False)
    if network:
        report["checks"].extend(await _probe_canaries())
        report["ok"] = not any(c["status"] == "FAIL" for c in report["checks"])
    return report


@router.get("/metrics", include_in_schema=False)
def prometheus_metrics(request: Request):
    enabled = os.getenv("LYRICA_METRICS", "false").strip().lower() in ("1", "true", "yes", "on")
    if not enabled:
        return JSONResponse({"error": "metrics disabled"}, status_code=404)
    public = os.getenv("LYRICA_METRICS_PUBLIC", "false").strip().lower() in ("1", "true", "yes", "on")
    if not public and not _admin_ok(request):
        return _unauthorized("Unauthorized — admin key required")

    from src.core.provider_index import get_provider_index

    lines = [
        "# HELP lyrica_l1_bytes Current L1 memory cache bytes",
        "# TYPE lyrica_l1_bytes gauge",
    ]
    c = build_cache_stats_payload(include_details=True)
    lines.append(f"lyrica_l1_bytes {c.get('l1_bytes', 0)}")
    lines.append(f"lyrica_l1_entries {c.get('l1_entries', 0)}")
    lines.append(f"lyrica_l1_evictions_total {c.get('l1_evictions', 0)}")

    idx = get_provider_index().get_stats()
    lines.append(f"lyrica_index_rows {idx.get('total_rows', 0)}")

    snap = build_providers_health_payload(include_details=True)
    state_map = {"healthy": 0, "degraded": 1, "suspect": 2, "probing": 3, "held": 4, "disabled": 5}
    for pname, info in snap.items():
        s_val = state_map.get(info.get("state", "healthy"), 0)
        lines.append(f'lyrica_provider_state{{provider="{pname}"}} {s_val}')
        lines.append(f'lyrica_provider_weight{{provider="{pname}"}} {info.get("weight", 0)}')
        lines.append(f'lyrica_provider_headroom{{provider="{pname}"}} {info.get("headroom", 0)}')
        lines.append(f'lyrica_provider_strikes{{provider="{pname}"}} {info.get("strikes", 0)}')
        lines.append(f'lyrica_provider_p50_ms{{provider="{pname}"}} {info.get("p50_ms", 0)}')
        lines.append(f'lyrica_provider_p95_ms{{provider="{pname}"}} {info.get("p95_ms", 0)}')

    return PlainTextResponse("\n".join(lines) + "\n", media_type="text/plain; version=0.0.4; charset=utf-8")


@router.get("/admin/index/stats", tags=["Admin"], summary="Provider routing index statistics", dependencies=[Depends(rate_limit), *ADMIN_AUTH])
def admin_index_stats(request: Request):
    if not _admin_ok(request):
        return _unauthorized("Unauthorized — admin key required")
    from src.core.provider_index import get_provider_index

    idx = get_provider_index()
    return {
        "status": "success",
        "index": idx.get_stats(),
        "priors": idx.get_priors(),
        "timestamp": _now(),
    }
