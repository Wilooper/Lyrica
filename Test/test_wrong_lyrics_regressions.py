import pytest

from src.core.normalizer import normalize_identity
from src.core.verifier import verify_result

LYRICS = "some other words entirely\nanother line of text here"


@pytest.mark.parametrize("a,b", [
    ("दिल", "दाल"),
    ("ਦਿਲ", "ਦਾਲ"),
    ("Kesariya", "Kesariya (Tamil Version)"),
    ("Love Story", "Love Story (Taylor's Version)"),
])
def test_different_songs_have_different_cache_identity(a, b):
    assert normalize_identity("x", a) != normalize_identity("x", b)


@pytest.mark.parametrize("artist,title", [
    ("아이유", "밤편지"),
    ("Queen", ""),
    ("", "Hello"),
])
def test_unverifiable_result_is_rejected(artist, title):
    result = {"artist": artist, "title": title, "lyrics": LYRICS}
    assert verify_result("Adele", "Hello", result)["accepted"] is False


def test_cross_script_title_with_matching_artist_is_accepted():
    result = {"artist": "IU", "title": "밤편지", "lyrics": LYRICS, "duration_ms": 253_000}
    # Without matching duration or known alias, cross-script artist-only match is rejected (Issue 4).
    assert verify_result("IU", "Through the Night", result)["accepted"] is False
    # With matching duration, cross-script match is accepted.
    assert verify_result("IU", "Through the Night", result, expected_duration_ms=253_000)["accepted"] is True
    # With known title alias, cross-script match is accepted.
    aliased = {**result, "aliases": ["Through the Night"]}
    assert verify_result("IU", "Through the Night", aliased)["accepted"] is True
