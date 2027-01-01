"""ASGI entrypoint for Lyrica (FastAPI).

All routes are served natively by FastAPI routers (src/api/*).

Run:
    python run.py   (recommended; disables uvicorn proxy-header rewriting)
    uvicorn src.asgi:app --host 0.0.0.0 --port 7860 --no-proxy-headers
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import os

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from src import __version__
from src.api import admin as admin_api
from src.api import catalog as catalog_api
from src.api import home as home_api
from src.api import lyrics as lyrics_api
from src.api import meta as meta_api
from src.api.docs import TAGS_METADATA, unique_operation_id
from src.core.jsonx import HAS_ORJSON
from src.core.tiers import TIERS
from src.api import misc as misc_api
from src.logger import get_logger, request_id_var

_DefaultJSONResponse: type[JSONResponse]
if HAS_ORJSON:
    from fastapi.responses import ORJSONResponse
    _DefaultJSONResponse = ORJSONResponse
else:
    _DefaultJSONResponse = JSONResponse

logger = get_logger("asgi")


def _missing_param_response(request: Request, exc: RequestValidationError):
    errors = exc.errors()
    path = request.url.path.rstrip("/") or "/"
    ts = datetime.now(timezone.utc).isoformat()
    missing = {e["loc"][-1] for e in errors if e.get("type") == "missing" and e["loc"][:1] == ("query",)}

    # Historical envelope for an unknown tier (checked after missing artist/song,
    # like the original handler did).
    if path in ("/lyrics", "/v2/lyrics") and not (missing & {"artist", "song"}):
        if any(tuple(e["loc"]) == ("query", "tier") for e in errors):
            return JSONResponse({"err": "bad_tier", "allowed": list(TIERS)}, status_code=400)

    if not missing or len(missing) != len(errors):
        return None

    def envelope(message: str) -> JSONResponse:
        return JSONResponse({"status": "error", "error": {"message": message, "timestamp": ts}}, status_code=400)

    if path in ("/lyrics", "/v2/lyrics"):
        return JSONResponse({"err": "missing_artist_or_song"}, status_code=400)
    if path == "/metadata":
        return envelope("Artist and song name are required")
    return None


def _scan_recent_cache_keys(cache_dir: str, limit: int = 100) -> list[str]:
    if not os.path.isdir(cache_dir):
        return []
    files: list[tuple[float, str]] = []
    for fname in os.listdir(cache_dir):
        if fname.endswith(".json"):
            p = os.path.join(cache_dir, fname)
            try:
                files.append((os.path.getmtime(p), fname[:-5]))
            except OSError:
                pass
    files.sort(reverse=True)
    return [key for _mt, key in files[:limit]]


async def _startup_warmup() -> None:
    """Time-boxed (5s) background warm-up: preload recent disk records into L1 (up to 25% budget)."""
    try:
        from src.cache import CACHE_DIR, _MEMORY_CACHE, _load_record_status
        budget_limit = int(_MEMORY_CACHE._max_bytes * 0.25)
        keys = await asyncio.to_thread(_scan_recent_cache_keys, CACHE_DIR, 100)
        for key in keys:
            if _MEMORY_CACHE.bytes_used() >= budget_limit:
                break
            await asyncio.to_thread(_load_record_status, key)
    except Exception:
        pass


@asynccontextmanager
async def _lifespan(app: FastAPI):
    from src.core.profiles import resolve_profile

    prof = resolve_profile()
    app.state.profile = prof
    loop = asyncio.get_running_loop()
    loop_impl = type(loop).__module__ + "." + type(loop).__name__
    logger.info(
        "Profile=%s (%s) | workers=%d l1_max_mb=%d conc=%d | loop=%s orjson=%s",
        prof.name, prof.reason, prof.workers, prof.l1_max_mb, prof.lookup_concurrency, loop_impl, HAS_ORJSON,
    )
    warmup_flag = os.getenv("LYRICA_WARMUP", "").strip().lower()
    do_warmup = prof.warmup if not warmup_flag else (warmup_flag in ("1", "true", "yes", "on"))
    if do_warmup:
        task = asyncio.create_task(asyncio.wait_for(_startup_warmup(), timeout=5.0))
        app.state._warmup_task = task
        task.add_done_callback(lambda _t: setattr(app.state, "_warmup_task", None))
    try:
        yield
    finally:
        warmup_task = getattr(app.state, "_warmup_task", None)
        if warmup_task is not None and not warmup_task.done():
            warmup_task.cancel()
            try:
                await warmup_task
            except (asyncio.CancelledError, Exception):
                pass
        from src.core.provider_index import get_provider_index
        get_provider_index().close()


def create_app() -> FastAPI:
    docs_enabled = os.getenv("LYRICA_DOCS", "true").strip().lower() not in ("0", "false", "no", "off")
    app = FastAPI(
        title="Lyrica",
        version=__version__,
        description=(
            "Lyrics aggregator API. `GET /lyrics` returns plain, line, word or "
            "syllable synced lyrics from many providers; "
            "`GET /health` reports system health and provider capabilities; "
            "`GET /cache` reports public cached request count.\n\n"
            "Admin endpoints accept `Authorization: Bearer <key>`."
        ),
        openapi_tags=TAGS_METADATA,
        generate_unique_id_function=unique_operation_id,
        default_response_class=_DefaultJSONResponse,
        lifespan=_lifespan,
        docs_url="/docs" if docs_enabled else None,
        redoc_url="/redoc" if docs_enabled else None,
        openapi_url="/openapi.json" if docs_enabled else None,
    )

    @app.exception_handler(StarletteHTTPException)
    async def _http_exc_handler(request, exc: StarletteHTTPException):
        """Reproduce the Flask error envelopes (404/405/413/429)."""
        ts = datetime.now(timezone.utc).isoformat()
        status = exc.status_code
        headers = getattr(exc, "headers", None) or {}
        if status == 404:
            return JSONResponse({"status": "error", "error": {"message": "Endpoint not found", "timestamp": ts}}, status_code=404, headers=headers)
        if status == 405:
            return JSONResponse({"status": "error", "error": {"message": "Method not allowed", "timestamp": ts}}, status_code=405, headers=headers)
        if status == 413:
            return JSONResponse({"status": "error", "error": {"message": "Request body too large", "timestamp": ts}}, status_code=413, headers=headers)
        detail = exc.detail
        if isinstance(detail, dict) and "message" in detail:
            return JSONResponse({"status": "error", "error": {"message": detail["message"], "timestamp": ts}}, status_code=status, headers=headers)
        return JSONResponse({"detail": detail}, status_code=status, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def _validation_exc_handler(request: Request, exc: RequestValidationError):
        """Keep the historical 400 envelopes for missing required parameters
        (now that they are declared, FastAPI would otherwise answer 422)."""
        response = _missing_param_response(request, exc)
        if response is not None:
            return response
        return await request_validation_exception_handler(request, exc)

    @app.middleware("http")
    async def _request_id(request, call_next):
        import uuid

        path_norm = request.url.path.rstrip("/") or "/"
        if path_norm in ("/docs", "/redoc", "/openapi.json"):
            if os.getenv("LYRICA_ENV", "").strip().lower() == "production":
                from src.api.admin import is_admin_request
                if not is_admin_request(request, record_failure=True):
                    return JSONResponse(
                        {
                            "status": "error",
                            "error": {
                                "message": "Unauthorized — admin Bearer token required",
                                "timestamp": datetime.now(timezone.utc).isoformat(),
                            },
                        },
                        status_code=403,
                    )
        if path_norm in ("/lyrics", "/v2/lyrics"):
            if "key" in request.query_params:
                return JSONResponse(
                    {
                        "status": "error",
                        "error": {
                            "message": (
                                "Query parameter 'key' is not accepted for security reasons. "
                                "Send admin keys via Authorization: Bearer <key>."
                            ),
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                        },
                    },
                    status_code=400,
                )
            if "proxy" in request.query_params:
                return JSONResponse(
                    {
                        "status": "error",
                        "error": {
                            "message": (
                                "Query parameter 'proxy' has been removed. "
                                "Configure PROXY_URL on the server or use the admin proxy API instead."
                            ),
                            "timestamp": datetime.now(timezone.utc).isoformat(),
                        },
                    },
                    status_code=400,
                )

        incoming = request.headers.get("x-request-id", "")
        incoming = "".join(ch for ch in incoming[:64] if ch.isalnum() or ch in "-_.")
        rid = incoming or uuid.uuid4().hex
        tok = request_id_var.set(rid)
        try:
            response = await call_next(request)
        finally:
            request_id_var.reset(tok)
        response.headers["X-Request-ID"] = rid
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        path = request.url.path
        if path in ("/docs", "/redoc", "/app"):
            csp = (
                "default-src 'self'; "
                "img-src 'self' data: https:; "
                "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
                "frame-ancestors 'none'"
            )
        elif path == "/admin/status":
            csp = (
                "default-src 'self'; "
                "style-src 'self' 'unsafe-inline'; "
                "script-src 'self' 'unsafe-inline'; "
                "frame-ancestors 'none'"
            )
        else:
            csp = "default-src 'self'; frame-ancestors 'none'"
        response.headers.setdefault("Content-Security-Policy", csp)
        return response

    # v1 allowed every origin unless CORS_ORIGINS said otherwise.
    cors_raw = (os.getenv("LYRICA_CORS_ORIGINS") or os.getenv("CORS_ORIGINS") or "*").strip()
    if cors_raw:
        from fastapi.middleware.cors import CORSMiddleware
        origins = [o.strip() for o in cors_raw.split(",") if o.strip()]
        if origins:
            app.add_middleware(
                CORSMiddleware,
                allow_origins=origins,
                allow_methods=["GET", "POST", "OPTIONS"],
                allow_headers=["*"],
                expose_headers=["Retry-After", "X-Request-ID"],
            )

    app.include_router(meta_api.router)
    app.include_router(lyrics_api.router)
    app.include_router(misc_api.router)
    app.include_router(admin_api.router)
    app.include_router(catalog_api.router)
    app.include_router(home_api.router)

    try:
        from src.user_config import load_user_config
        from src.fetch_controller import _SOURCE_BY_ID

        cfg = load_user_config()
        known = set(_SOURCE_BY_ID.values())
        for p in set(cfg.provider_hold_seconds) | set(cfg.provider_weights):
            if p not in known:
                logger.warning("Unknown provider %r in .lyrica.config [providers]", p)
    except Exception:
        pass

    logger.info("FastAPI app created (all routes native)")
    return app


app = create_app()
