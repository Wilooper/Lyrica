"""Tests for TTML syllable-sync parsing and tier derivation (Better Lyrics & Unison)."""

from src.core.tiers import TIER_LINE, TIER_PLAIN, TIER_SYLLABLE, TIER_WORD, derive_view, detect_tier, to_lean
from src.core.ttml import parse_ttml, ttml_sync_level

SYLLABLE_TTML = """
<tt xmlns="http://www.w3.org/ns/ttml" xmlns:itunes="http://music.apple.com/lyric-ttml-internal">
  <body><div>
    <p begin="0:01.975" end="0:02.978">
      <span begin="0:01.975" end="0:02.187">No</span><span begin="0:02.187" end="0:02.328">bo</span><span begin="0:02.328" end="0:02.470">dy</span>
      <span begin="0:02.500" end="0:02.978">pray</span>
    </p>
  </div></body>
</tt>
"""

WORD_TTML = """
<tt xmlns="http://www.w3.org/ns/ttml" xmlns:itunes="http://music.apple.com/lyric-ttml-internal">
  <body><div>
    <p begin="0:33.642" end="0:35.909">
      <span begin="0:33.642" end="0:33.958">Look</span>
      <span begin="0:33.958" end="0:34.278">at</span>
      <span begin="0:34.278" end="0:34.577">the</span>
      <span begin="0:34.577" end="0:35.909">stars</span>
    </p>
  </div></body>
</tt>
"""


def test_parse_ttml_groups_syllables_into_words():
    plain, timed = parse_ttml(SYLLABLE_TTML)
    assert plain == "Nobody pray"
    assert timed is not None and len(timed) == 1
    assert ttml_sync_level(timed) == "syllable"

    words = timed[0]["words"]
    assert len(words) == 2
    assert words[0]["text"] == "Nobody"
    assert words[0]["start"] == 1975
    assert words[0]["end"] == 2470
    assert [s["text"] for s in words[0]["syllables"]] == ["No", "bo", "dy"]
    assert words[1]["text"] == "pray"
    assert "syllables" not in words[1]


def test_parse_ttml_word_only_stays_word_tier():
    plain, timed = parse_ttml(WORD_TTML)
    assert plain == "Look at the stars"
    assert timed is not None
    assert ttml_sync_level(timed) == "word"
    assert [w["text"] for w in timed[0]["words"]] == ["Look", "at", "the", "stars"]


def test_ttml_syllable_derive_view_all_tiers():
    plain, timed = parse_ttml(SYLLABLE_TTML)
    raw = {
        "source": "unison",
        "artist": "Kendrick Lamar",
        "title": "HUMBLE.",
        "lyrics": plain,
        "hasTimestamps": True,
        "timed_lyrics": timed,
        "sync_level": ttml_sync_level(timed),
    }
    assert detect_tier(raw) == TIER_SYLLABLE

    v_syl = to_lean(derive_view(raw, TIER_SYLLABLE), TIER_SYLLABLE)
    assert v_syl["tier"] == TIER_SYLLABLE
    # lines: [[start_ms, text, [[word_start, word_text, [[syl_start, syl_text], ...]], ...]]]
    assert v_syl["lines"][0][2][0][1] == "Nobody"
    assert v_syl["lines"][0][2][0][2] == [[1975, "No"], [2187, "bo"], [2328, "dy"]]

    v_word = to_lean(derive_view(raw, TIER_WORD), TIER_WORD)
    assert v_word["tier"] == TIER_WORD
    assert v_word["lines"][0][2] == [[1975, "Nobody"], [2500, "pray"]]

    v_line = to_lean(derive_view(raw, TIER_LINE), TIER_LINE)
    assert v_line["tier"] == TIER_LINE
    assert v_line["lines"][0] == [1975, "Nobody pray"]

    v_plain = to_lean(derive_view(raw, TIER_PLAIN), TIER_PLAIN)
    assert v_plain["tier"] == TIER_PLAIN
    assert v_plain["text"] == "Nobody pray"


def test_parse_ttml_background_vocals_and_ignores_translations():
    ttml = """
    <tt xmlns="http://www.w3.org/ns/ttml" xmlns:ttm="http://www.w3.org/ns/ttml#metadata">
      <body><div>
        <p begin="0:40.000" end="0:42.000">
          <span begin="0:40.000" end="0:40.500">Show</span>
          <span begin="0:40.500" end="0:41.000">'em</span>
          <span ttm:role="x-bg"><span begin="0:41.100" end="0:41.800">(Yeah)</span></span>
          <span ttm:role="x-translation">Mostrarles</span>
        </p>
      </div></body>
    </tt>
    """
    plain, timed = parse_ttml(ttml)
    assert plain == "Show 'em (Yeah)"
    assert timed is not None
    assert [w["text"] for w in timed[0]["words"]] == ["Show", "'em", "(Yeah)"]
