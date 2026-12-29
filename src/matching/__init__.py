"""Pure matching, normalization, verification, tier, and TTML helpers."""

from __future__ import annotations

from src.core.normalizer import normalize_identity, normalize_text, strip_punctuation
from src.core.tiers import derive_view, detect_tier, requested_tier, tier_rank
from src.core.ttml import parse_ttml
from src.core.verifier import DURATION_TOLERANCE_MS, verify_result
from src.validator import validate_lyrics_match

__all__ = [
    "DURATION_TOLERANCE_MS",
    "derive_view",
    "detect_tier",
    "normalize_identity",
    "normalize_text",
    "parse_ttml",
    "requested_tier",
    "strip_punctuation",
    "tier_rank",
    "validate_lyrics_match",
    "verify_result",
]
