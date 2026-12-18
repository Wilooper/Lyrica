"""Fast JSON serialization helper (orjson with stdlib json fallback)."""

from __future__ import annotations

from typing import Any

try:
    import orjson as _orjson

    HAS_ORJSON = True

    def dumps_bytes(obj: Any) -> bytes:
        return _orjson.dumps(obj)

    def dumps_str(obj: Any) -> str:
        return _orjson.dumps(obj).decode("utf-8")

    def loads(data: str | bytes) -> Any:
        return _orjson.loads(data)

except ImportError:  # pragma: no cover - fallback when orjson is absent
    import json as _json

    HAS_ORJSON = False

    def dumps_bytes(obj: Any) -> bytes:
        return _json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8")

    def dumps_str(obj: Any) -> str:
        return _json.dumps(obj, ensure_ascii=False, separators=(",", ":"))

    def loads(data: str | bytes) -> Any:
        return _json.loads(data)
