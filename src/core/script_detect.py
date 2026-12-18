"""Unicode script detection for first-time song provider weighting (P7)."""

from __future__ import annotations

from functools import lru_cache


@lru_cache(maxsize=4096)
def detect_scripts(text: str) -> frozenset[str]:
    """Detect dominant non-ASCII/Latin scripts in a query string using codepoint ranges."""
    if not text:
        return frozenset()
    found: set[str] = set()
    for ch in text:
        cp = ord(ch)
        if 0xAC00 <= cp <= 0xD7AF or 0x1100 <= cp <= 0x11FF or 0x3130 <= cp <= 0x318F:
            found.add("hangul")
        elif 0x3040 <= cp <= 0x30FF or 0x31F0 <= cp <= 0x31FF:
            found.add("kana")
        elif 0x4E00 <= cp <= 0x9FFF or 0x3400 <= cp <= 0x4DBF:
            found.add("han")
        elif 0x0400 <= cp <= 0x04FF:
            found.add("cyrillic")
        elif 0x0600 <= cp <= 0x06FF:
            found.add("arabic")
        elif 0x0900 <= cp <= 0x097F:
            found.add("devanagari")
        elif 0x0A00 <= cp <= 0x0A7F:
            found.add("gurmukhi")
        elif (0x0041 <= cp <= 0x007A) or (0x00C0 <= cp <= 0x024F):
            found.add("latin")
    # If kana is present with han, Japanese is the primary script; keep both so Japanese
    # fetchers (kana, han) get 1.5x, while pure-Chinese fetchers don't get boosted over Japanese.
    if "kana" in found and "han" in found:
        found.discard("han")
    return frozenset(found)


def script_multiplier(provider_scripts: tuple[str, ...] | list[str], query_scripts: frozenset[str] | set[str]) -> float:
    """Return 1.5 on match, 0.5 on non-match, or 1.0 when provider or query is global/unknown."""
    if not provider_scripts or not query_scripts:
        return 1.0
    # Pure Latin queries are global; don't penalize or boost regional providers for Latin.
    non_latin = query_scripts - {"latin"}
    if not non_latin:
        return 1.0
    if non_latin & set(provider_scripts):
        return 1.5
    return 0.5
