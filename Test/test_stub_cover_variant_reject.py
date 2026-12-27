"""Regression tests for stub rejection, cover artist (#85), and unrequested lofi/remix (#30)."""

from __future__ import annotations

import pytest

from src.core.verifier import verify_result
from src.validator import validate_lyrics_match


def test_stub_lyrics_are_rejected():
    stub = {
        "source": "genie",
        "artist": "Arijit Singh & Pritam",
        "title": "Channa Mereya",
        "lyrics": "Channa Mereya preview",
    }
    v = verify_result("Arijit Singh", "Channa Mereya", stub)
    assert v["accepted"] is False
    assert v["content_score"] == 0.0
    assert "too short" in v["reason"] or "stub" in v["reason"]


def test_cover_artist_de_lisa_rejected_85():
    cover = {
        "source": "lrc_red",
        "artist": "Ayu Brazil",
        "title": 'Gurenge (De "Lisa")',
        "lyrics": "Tsuyoku nareru riyuu wo shitta\nBoku wo tsurete susume\nDorodarake no soumatou ni you",
    }
    v = verify_result("LiSA", "Gurenge", cover)
    assert v["accepted"] is False


@pytest.mark.parametrize(
    "ret_title",
    [
        "Tera Hone Laga Hoon (Lofi Mix)",
        "Tera Hone Laga Hoon (Lo-Fi Version)",
        "Tera Hone Laga Hoon (Remix)",
        "Tera Hone Laga Hoon (Slowed + Reverb)",
        "Tera Hone Laga Hoon (Cover)",
    ],
)
def test_unrequested_lofi_remix_cover_rejected_30(ret_title):
    res = {
        "source": "lrcmux",
        "artist": "Atif Aslam",
        "title": ret_title,
        "lyrics": "Shining in the setting sun like a pearl upon the ocean\nCome and feel me o feel me",
    }
    v = verify_result("Atif Aslam", "Tera Hone Laga Hoon", res)
    assert v["accepted"] is False


def test_requested_remix_is_still_allowed():
    res = {
        "source": "lrclib",
        "artist": "Atif Aslam",
        "title": "Tera Hone Laga Hoon (Remix)",
        "lyrics": "Shining in the setting sun like a pearl upon the ocean\nCome and feel me o feel me",
    }
    m = validate_lyrics_match("Atif Aslam", "Tera Hone Laga Hoon (Remix)", res)
    assert m["valid"] is True


def test_explicit_feat_in_title_still_accepted():
    res = {
        "source": "lrclib",
        "artist": "Post Malone",
        "title": "Rockstar (feat. 21 Savage)",
        "lyrics": "I've been fuckin' hoes and poppin' pillies\nMan, I feel just like a rockstar",
    }
    m = validate_lyrics_match("21 Savage", "Rockstar", res)
    assert m["valid"] is True
