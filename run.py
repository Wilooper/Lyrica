import importlib.util
import os

import uvicorn

# ASGI entrypoint. Run:  python run.py   (or: uvicorn src.asgi:app --no-proxy-headers)


def __getattr__(name: str):
    """Lazily export ``app`` for Vercel / ``uvicorn run:app`` without importing
    ``src.asgi`` in the parent arbiter process when ``workers > 1``."""
    if name == "app":
        from src.asgi import app as asgi_app

        return asgi_app
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _has_mod(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


if __name__ == "__main__":
    debug = os.getenv("LYRICA_DEBUG", "false").lower() == "true"
    port = int(os.getenv("PORT", 7860))
    log_level = os.getenv("LOG_LEVEL", "WARNING").strip().lower()
    access_log = log_level in ("info", "debug")

    kwargs: dict = {
        "host": "0.0.0.0",
        "port": port,
        "reload": debug,
        "access_log": access_log,
        "timeout_keep_alive": 30,
        "timeout_graceful_shutdown": int(os.getenv("LYRICA_GRACEFUL_SHUTDOWN_TIMEOUT", "15")),
        "backlog": 2048,
        "loop": "uvloop" if _has_mod("uvloop") else "asyncio",
        "http": "httptools" if _has_mod("httptools") else "h11",
        # Client IPs are resolved in src/api/deps.py from the raw peer and
        # X-Forwarded-For so uvicorn must not rewrite scope["client"] first.
        "proxy_headers": False,
        "forwarded_allow_ips": "",
    }
    if not debug:
        from src.core.profiles import resolve_profile

        workers = resolve_profile().workers
        if workers > 1:
            kwargs["workers"] = workers

    uvicorn.run("src.asgi:app", **kwargs)
