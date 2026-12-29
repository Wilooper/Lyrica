"""Service-layer cache key & multi-tier storage façade (preserves CACHE_VERSION='v10')."""

from __future__ import annotations

from src.cache import (
    CACHE_VERSION,
    clear_cache,
    load_raw,
    load_view,
    make_lyrics_cache_key,
    make_view_cache_key,
    save_raw,
    save_view,
)

__all__ = [
    "CACHE_VERSION",
    "clear_cache",
    "load_raw",
    "load_view",
    "make_lyrics_cache_key",
    "make_view_cache_key",
    "save_raw",
    "save_view",
]
