import importlib.util
import os

import uvicorn

from src.asgi import app  # noqa: F401  exported for Vercel / `uvicorn run:app`

# ASGI entrypoint. Run:  python run.py   (or: uvicorn src.asgi:app)


def _has_mod(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


if __name__ == "__main__":
    debug = (
        os.getenv("LYRICA_DEBUG", "").lower() == "true"
        or os.getenv("FLASK_DEBUG", "false").lower() == "true"
    )
    port = int(os.getenv("PORT", 7860))
    log_level = os.getenv("LOG_LEVEL", "WARNING").strip().lower()
    access_log = log_level in ("info", "debug")
    limit_conc = int(os.getenv("LYRICA_MAX_CONCURRENT_LOOKUPS", "30")) * 2

    kwargs: dict = {
        "host": "0.0.0.0",
        "port": port,
        "reload": debug,
        "access_log": access_log,
        "timeout_keep_alive": 30,
        "backlog": 2048,
        "limit_concurrency": limit_conc if not debug else None,
        "loop": "uvloop" if _has_mod("uvloop") else "asyncio",
        "http": "httptools" if _has_mod("httptools") else "h11",
    }
    if not debug:
        workers = int(os.getenv("WEB_CONCURRENCY", str(min(2, os.cpu_count() or 1))))
        if workers > 1:
            kwargs["workers"] = workers

    uvicorn.run("src.asgi:app", **kwargs)
