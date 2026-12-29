"""Service-layer lookup façade (request merging, raw lookup, tier upgrades)."""

from __future__ import annotations

from src.lyrics_core import (
    _get_raw_lyrics_async,
    _negative_key,
    get_lyrics,
    get_lyrics_async,
)

__all__ = [
    "_get_raw_lyrics_async",
    "_negative_key",
    "get_lyrics",
    "get_lyrics_async",
]
