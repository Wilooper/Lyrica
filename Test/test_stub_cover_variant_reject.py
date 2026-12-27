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
        "Ilahi (Reprise)",
        "Ilahi (Reprised Version)",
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


def test_requested_reprise_is_still_allowed():
    res = {
        "source": "lrc_red",
        "artist": "Pritam",
        "title": "Ilahi (Reprise)",
        "lyrics": "Shaam ki tarah dhal jaaye\nAankhon mein tera nasha chhaye",
    }
    m = validate_lyrics_match("Pritam", "Ilahi (Reprise)", res)
    assert m["valid"] is True


def test_unrequested_reprise_rejected_37():
    res = {
        "source": "lrc_red",
        "artist": "Pritam",
        "title": "Ilahi (Reprise)",
        "lyrics": "Shaam ki tarah dhal jaaye\nAankhon mein tera nasha chhaye",
    }
    v = verify_result("Pritam", "Ilahi", res)
    assert v["accepted"] is False
    assert "reprise" in v["reason"].lower()


def test_slash_separated_bilingual_title_matches_97():
    # Exact artist + matching Latin half of "真夜中のドア/Stay With Me" -> accepted
    good = {
        "source": "lrclib",
        "artist": "Miki Matsubara",
        "title": "真夜中のドア/Stay With Me",
        "lyrics": "Mayonaka no door wo tataki\nKaeranaide to naita",
    }
    v_good = verify_result("Miki Matsubara", "Stay With Me", good)
    assert v_good["accepted"] is True
    assert v_good["script_mismatch"] is False

    # Wrong artist on slash-separated title -> still rejected
    wrong_artist = {
        "source": "lrclib",
        "artist": "Some Cover Singer",
        "title": "真夜中のドア/Stay With Me",
        "lyrics": "Mayonaka no door wo tataki\nKaeranaide to naita",
    }
    v_bad = verify_result("Miki Matsubara", "Stay With Me", wrong_artist)
    assert v_bad["accepted"] is False

    # Non-matching slash-separated title -> still rejected
    wrong_song = {
        "source": "lrclib",
        "artist": "Miki Matsubara",
        "title": "真夜中のドア/Other Song",
        "lyrics": "Some completely different lyrics\nLine two of other song",
    }
    v_wrong = verify_result("Miki Matsubara", "Stay With Me", wrong_song)
    assert v_wrong["accepted"] is False


def test_film_song_composer_credit_and_duration_fallback_37():
    # #37: Composer credit ("Pritam") matches even when singer is "Arijit Singh"
    credited = {
        "source": "lrcmux",
        "artist": "Arijit Singh",
        "composer": "Pritam",
        "title": 'Ilahi (From "Yeh Jawaani Hai Deewani")',
        "lyrics": "Shaam ki tarah dhal jaaye\nAankhon mein tera nasha chhaye",
    }
    v_cred = verify_result("Pritam", "Ilahi", credited)
    assert v_cred["accepted"] is True

    # Without composer credit, exact film base title + matching duration -> accepted
    no_credit_dur = {
        "source": "lrcmux",
        "artist": "Arijit Singh",
        "title": 'Ilahi (From "Yeh Jawaani Hai Deewani")',
        "duration": 229,
        "lyrics": "Shaam ki tarah dhal jaaye\nAankhon mein tera nasha chhaye",
    }
    v_dur = verify_result("Pritam", "Ilahi", no_credit_dur, expected_duration_ms=229_000)
    assert v_dur["accepted"] is True

    # Wrong-artist case: no credit match AND missing or mismatched duration -> rejected
    v_no_dur = verify_result("Wrong Artist", "Ilahi", no_credit_dur)
    assert v_no_dur["accepted"] is False
    v_bad_dur = verify_result("Wrong Artist", "Ilahi", no_credit_dur, expected_duration_ms=150_000)
    assert v_bad_dur["accepted"] is False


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


def test_distinctive_word_mismatch_rejected_31_and_50():
    # #31: Atif Aslam — Jeene Laga Hoon vs Tera Hone Laga Hoon
    r31 = {
        "source": "unison",
        "artist": "Pritam Chakraborty, Atif Aslam",
        "title": "Tera Hone Laga Hoon",
        "lyrics": "Shining in the setting sun like a pearl upon the ocean\nCome and feel me o feel me",
    }
    v31 = verify_result("Atif Aslam", "Jeene Laga Hoon", r31)
    assert v31["accepted"] is False
    assert "distinctive" in v31["reason"].lower()

    # #50: Shubh — We Rollin vs Still Rollin
    r50 = {
        "source": "unison",
        "artist": "Shubh",
        "title": "Still Rollin",
        "lyrics": "Khadi akh dekh jatt di aa\nLaal sooha rang akh da",
    }
    v50 = verify_result("Shubh", "We Rollin", r50)
    assert v50["accepted"] is False
    assert "distinctive" in v50["reason"].lower()


@pytest.mark.parametrize(
    "artist,req_title,ret_title",
    [
        ("Stray Kids", "God's Menu", "God’s Menu"),
        ("Creepy Nuts", "Bling-Bang-Bang-Born", "Bling Bang Bang Born"),
        ("Diljit Dosanjh", "G.O.A.T.", "GOAT"),
        ("Coldplay", "Color", "Colour"),
        ("Adele", "Favourite Song", "Favorite Song"),
    ],
)
def test_valid_spelling_and_punctuation_variants_accepted(artist, req_title, ret_title):
    res = {
        "source": "lrclib",
        "artist": artist,
        "title": ret_title,
        "lyrics": "First line of the actual song lyrics\nSecond line of the actual song lyrics",
    }
    m = validate_lyrics_match(artist, req_title, res)
    assert m["valid"] is True, f"Rejected valid variant {req_title!r} vs {ret_title!r}: {m['reason']}"


def test_cache_version_bumped_to_v10():
    from src.cache import CACHE_VERSION

    assert CACHE_VERSION == "v10"


def test_repeated_failures_required_before_degrading():
    from src.core import providers

    providers.reset()
    try:
        st = providers.get_state("degrade_test_prov")
        st.record_outcome("fail", 0.5, error="timeout 1")
        assert st.state == "healthy"
        st.record_outcome("fail", 0.5, error="timeout 2")
        assert st.state == "healthy"
        st.record_outcome("fail", 0.5, error="timeout 3")
        assert st.state == "degraded"
    finally:
        providers.reset()
