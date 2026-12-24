"""
Test/test_tier_resolver.py

Unit tests for the tier-based request resolver:
  * tier chain ordering (upgrade for low tiers, fall back for high tiers)
  * phase construction filters sources by capability
  * plain requests prefer plain-only providers
  * promotion is refused when the quota reserve is not available
"""

from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from src import fetch_controller as fc
from src.core import providers


def test_tier_chain_ordering():
    assert fc._tier_chain("plain") == ["plain", "line", "word"]
    assert fc._tier_chain("line") == ["line", "word", "plain"]
    assert fc._tier_chain("word") == ["word", "line", "plain"]
    assert fc._tier_chain("syllable") == ["syllable", "word", "line", "plain"]


def test_line_request_phases():
    names = ["lrclib", "genius", "lrcmux", "apple_music", "lrc_red", "unison", "better_lyrics"]
    phases = fc._build_sync_phases(names, word_level=False, syllabus=False, timestamps=True)
    assert [p["tier"] for p in phases] == ["line", "word", "plain"]
    word_phase = next(p for p in phases if p["tier"] == "word")
    assert set(word_phase["sources"]) <= set(fc._WORD_CAPABLE)
    # line/plain phases may query every source
    line_phase = next(p for p in phases if p["tier"] == "line")
    assert set(line_phase["sources"]) == set(names)


def test_plain_request_prefers_plain_only_first():
    import pytest
    from src.sources import ALL_FETCHERS

    if "melon" not in ALL_FETCHERS:
        pytest.skip("melon unavailable (optional dep 'selectolax' not installed)")
    names = ["lrclib", "genius", "melon", "vibe"]
    phases = fc._build_sync_phases(names, word_level=False, syllabus=False, timestamps=False)
    plain = next(p for p in phases if p["tier"] == "plain")
    # plain-only providers lead, richer ones follow
    assert plain["sources"][:2] == ["genius", "melon"]
    assert set(plain["sources"]) == set(names)


def test_word_request_has_no_syllable_phase():
    phases = fc._build_sync_phases(["lrclib", "lrcmux", "apple_music"], word_level=True, syllabus=False, timestamps=True)
    assert [p["tier"] for p in phases] == ["word", "line", "plain"]


def test_syllable_request_prefers_syllable_phase():
    from src.sources import ALL_FETCHERS

    phases = fc._build_sync_phases(["lrclib", "lrcmux", "apple_music"], word_level=True, syllabus=True, timestamps=True)
    kinds = [p["tier"] for p in phases]
    assert "word" in kinds and "line" in kinds and "plain" in kinds
    if "apple_music" in ALL_FETCHERS:
        assert kinds[0] == "syllable"


def test_promotion_refused_without_reserve(monkeypatch):
    providers.reset()
    monkeypatch.setenv("LYRICA_PROMOTION_RESERVE", "100000")
    assert fc._promotion_allowed(["lrclib"]) is False
    monkeypatch.setenv("LYRICA_PROMOTION_RESERVE", "0")
    assert fc._promotion_allowed(["lrclib"]) is True
