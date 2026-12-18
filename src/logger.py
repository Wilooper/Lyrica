from __future__ import annotations

import contextvars
import json
import logging
import os
from collections import deque
from datetime import datetime, timezone

request_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("request_id", default="")

_LOG_RING: deque[dict] = deque(maxlen=20)
_LOG_FORMAT = os.getenv("LOG_FORMAT", "text").strip().lower()


class _RingHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        if record.levelno >= logging.WARNING:
            _LOG_RING.append({
                "ts": datetime.now(timezone.utc).isoformat(),
                "level": record.levelname,
                "logger": record.name,
                "message": self.format(record),
            })


class _JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {
            "ts": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        rid = request_id_var.get("")
        if rid:
            payload["request_id"] = rid
        if record.exc_info:
            payload["exc"] = self.formatException(record.exc_info)
        return json.dumps(payload, ensure_ascii=False)


class _TextFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        base = super().format(record)
        rid = request_id_var.get("")
        return f"[{rid}] {base}" if rid else base


def get_recent_logs() -> list[dict]:
    return list(_LOG_RING)


def get_logger(name: str = "Lyrica") -> logging.Logger:
    logger = logging.getLogger(name)
    if not logger.handlers:
        raw_level = os.getenv("LOG_LEVEL", "INFO").upper()
        level = getattr(logging, raw_level, logging.INFO)
        logger.setLevel(level)

        handler = logging.StreamHandler()
        if _LOG_FORMAT == "json":
            handler.setFormatter(_JsonFormatter())
        else:
            handler.setFormatter(_TextFormatter("[%(levelname)s] %(asctime)s [%(name)s] - %(message)s"))
        logger.addHandler(handler)

        ring = _RingHandler()
        ring.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(ring)

    logger.propagate = False
    return logger
