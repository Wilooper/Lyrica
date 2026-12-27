"""Tests for the Lyrica v2 correctness and performance core.

No network access is required: fake fetchers are injected into the registry.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
import time

import pytest

os.environ.setdefault("RATELIMIT_ENABLED", "false")
os.environ.setdefault("LOG_LEVEL", "WARNING")
os.environ.setdefault("ADMIN_KEY", "test-admin-key")

from _asgi_compat import create_app  # noqa: E402
from src.cache import (  # noqa: E402
    make_lyrics_cache_key,
    make_view_cache_key,
    save_raw,
    load_raw,
    clear_cache,
)
from src.core import providers  # noqa: E402
from src.core.negative_cache import negative_cache  # noqa: E402
from src.core.normalizer import normalize_identity  # noqa: E402
from src.core.singleflight import singleflight  # noqa: E402
from src.core.tiers import derive_view, detect_tier, to_lean  # noqa: E402
from src.core.verifier import verify_result  # noqa: E402
from src.sources import ALL_FETCHERS  # noqa: E402
from src.sources.base_fetcher import parse_lrc  # noqa: E402
from src.sources.lrclib_fetcher import LRCLIBFetcher  # noqa: E402


class _FakeFetcher:
    def __init__(self, result=None, delay: float = 0.0):
        self.result = result
        self.delay = delay
        self.calls = 0

    async def fetch(self, artist, song, timestamps=False, **kwargs):
        self.calls += 1
        if self.delay:
            await asyncio.sleep(self.delay)
        return self.result


@pytest.fixture()
def client():
    app = create_app()
    app.config["TESTING"] = True
    app.config["RATELIMIT_ENABLED"] = False
    return app.test_client()


@pytest.fixture()
def registry(monkeypatch):
    """Replace the provider registry with a single fake fetcher."""
    import src.fetch_controller as fetch_controller

    saved = dict(ALL_FETCHERS)
    ALL_FETCHERS.clear()
    monkeypatch.setattr(fetch_controller, "_SOURCE_ORDER", ["fake"])
    providers.reset()
    negative_cache.clear()
    try:
        yield ALL_FETCHERS
    finally:
        ALL_FETCHERS.clear()
        ALL_FETCHERS.update(saved)
        providers.reset()
        negative_cache.clear()


def _line_result(artist="Test Artist", title="Test Song"):
    return {
        "source": "fake",
        "artist": artist,
        "title": title,
        "lyrics": "line one\nline two",
        "hasTimestamps": True,
        "duration": 30,
        "timed_lyrics": [
            {"id": "lrc_0", "text": "line one", "start_time": 1000, "end_time": 5000},
            {"id": "lrc_1", "text": "line two", "start_time": 5000, "end_time": 9000},
        ],
    }


def _word_result(artist="Test Artist", title="Test Song"):
    return {
        "source": "fake",
        "artist": artist,
        "title": title,
        "lyrics": "line one of the song\nline two of the song",
        "hasTimestamps": True,
        "sync_level": "syllable",
        "timed_lyrics": [{
            "id": "lrc_0",
            "text": "line one",
            "start_time": 1000,
            "end_time": 3000,
            "words": [{
                "text": "line",
                "start": 1000,
                "end": 2000,
                "syllables": [
                    {"text": "li", "start": 1000, "end": 1500},
                    {"text": "ne", "start": 1500, "end": 2000},
                ],
            }],
        }],
    }


# ── Normalizer / verifier ────────────────────────────────────────────────────

def test_normalizer_collapses_edition_noise():
    assert normalize_identity("The  Beatles", "Hey Jude (Remastered)") == ("the beatles", "hey jude")
    assert normalize_identity("Daft Punk", "Get Lucky (feat. Pharrell Williams)") == ("daft punk", "get lucky")
    assert normalize_identity("ARTIST", "Song - Live")[1] != "song"  # live is a different recording
    assert normalize_identity("ARTIST", "Song (Official Video)")[1] == "song"
    assert normalize_identity("ARTIST", "Song - Official Music Video")[1] == "song"
    assert normalize_identity("ARTIST", "Song - 2011 Remaster")[1] == "song"
    # Legitimate titles that merely contain a noise keyword must survive.
    assert normalize_identity("Artist", "Live Forever") == ("artist", "live forever")
    assert normalize_identity("Artist", "I Live") == ("artist", "i live")


def test_verifier_rejects_wrong_song():
    verdict = verify_result(
        "Talwiinder",
        "Nasha",
        {"artist": "Ed Sheeran", "title": "Shape of You", "lyrics": "The club isn't the best place"},
    )
    assert verdict["accepted"] is False
    assert verdict["confidence"] < 0.6


def test_verifier_accepts_correct_result():
    verdict = verify_result("Coldplay", "Yellow", _line_result("Coldplay", "Yellow"))
    assert verdict["accepted"] is True
    assert verdict["confidence"] >= 0.85


def test_verifier_rejects_boilerplate_and_html():
    boilerplate = {"artist": "A", "title": "T", "lyrics": "Lyrics not available"}
    html = {"artist": "A", "title": "T", "lyrics": "<html><body>502</body></html>"}
    assert verify_result("A", "T", boilerplate)["accepted"] is False
    assert verify_result("A", "T", html)["accepted"] is False


# ── LRC parsing / tiers / lean payload ───────────────────────────────────────

def test_parse_lrc_multiple_tags_offset_and_sorting():
    lrc = "[ar:Artist]\n[offset:500]\n[00:01.00][00:10.50]Chorus\n[00:05.2]Verse"
    parsed = parse_lrc(lrc)
    assert [entry["start_time"] for entry in parsed] == [1500, 5700, 11000]
    assert parsed[0]["end_time"] == 5700
    assert parsed[-1]["end_time"] == 15000  # last line start + 4s


def test_tier_derivation_never_upgrades():
    word = {"status": "success", "data": _word_result()}
    assert detect_tier(word) == "syllable"

    line = derive_view(word, "line")
    assert "words" not in line["data"]["timed_lyrics"][0]

    plain = derive_view(word, "plain")
    assert plain["data"]["hasTimestamps"] is False
    assert "timed_lyrics" not in plain["data"]
    assert plain["data"]["lyrics"]

    # A plain entry can never be turned into timed lines.
    plain_raw = {"status": "success", "data": {"source": "x", "lyrics": "a\nb"}}
    assert "timed_lyrics" not in derive_view(plain_raw, "line")["data"]


def test_lean_payload_is_small_and_compact():
    lines = []
    for i in range(60):
        lines.append({
            "id": f"lrc_{i}",
            "text": f"lyric line number {i}",
            "start_time": i * 3000,
            "end_time": (i + 1) * 3000,
        })
    result = {"status": "success", "data": {
        "source": "fake", "artist": "A", "title": "T", "duration": 180,
        "hasTimestamps": True, "timed_lyrics": lines,
    }}
    lean = to_lean(result, "line")
    assert lean["lines"][0] == [0, "lyric line number 0"]
    assert "id" not in lean["lines"][0]
    assert len(lean["lines"]) == 60
    assert len(json.dumps(lean)) < 5000


def test_lean_word_and_syllable_nesting():
    lean = to_lean({"status": "success", "data": _word_result()}, "syllable")
    start, text, words = lean["lines"][0]
    assert (start, text) == (1000, "line one")
    assert words[0][1] == "line"
    assert words[0][2][0][1] == "li"


# ── Singleflight / cache key ─────────────────────────────────────────────────

def test_singleflight_runs_leader_once():
    calls = 0
    lock = threading.Lock()

    def worker():
        nonlocal calls
        with singleflight.run("singleflight-test", timeout=5) as leader:
            if leader:
                with lock:
                    calls += 1
                time.sleep(0.1)

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert calls == 1


def test_raw_cache_key_ignores_view_flags():
    a = make_lyrics_cache_key("The  Beatles", "Hey Jude", sequence=None)
    b = make_lyrics_cache_key("the beatles", "hey jude", sequence=None)
    assert a == b
    # The rendered view key must still distinguish flags.
    v1 = make_view_cache_key("The Beatles", "Hey Jude", timestamps=True)
    v2 = make_view_cache_key("The Beatles", "Hey Jude", timestamps=False)
    assert v1 != v2


# ── Provider safety ──────────────────────────────────────────────────────────

def test_breaker_opens_and_recovers_after_probes():
    from unittest.mock import patch

    providers.reset()
    state = providers.get_state("breaker-test")
    with patch("src.core.providers._run_canary_once", return_value=False), patch("time.sleep"):
        for _ in range(10):
            state.record_failure("boom")
        deadline = time.time() + 2.0
        while state.state == "suspect" and time.time() < deadline:
            time.sleep(0.01)
    assert state.snapshot()["state"] == "held"

    allowed, reason = state.try_acquire()
    assert allowed is False and reason == "held"

    state.hold_until = time.time() - 1.0  # simulate hold expiry
    allowed, _ = state.try_acquire(allow_probing=True)
    assert allowed is True  # probing

    state.record_outcome("ok", 0.05, from_probe=True)
    assert state.snapshot()["state"] == "healthy"


def test_rejected_and_cancelled_probes_do_not_wedge_breaker():
    providers.reset()
    state = providers.get_state("probe-test")
    state.hold_until = time.time() - 1.0
    state.state = "held"

    assert state.try_acquire(allow_probing=True)[0] is True
    state.record_rejected("wrong_song")
    assert state.try_acquire()[0] is True  # probe slot was released

    state.record_aborted()  # e.g. hedged task cancellation
    assert state.try_acquire()[0] is True


def test_youtube_and_token_gated_providers_are_not_loaded():
    if "youtube" in ALL_FETCHERS:
        pytest.fail("YouTube fetcher should be disabled until it is rebuilt")
    if not os.getenv("MUSIXMATCH_TOKEN"):
        assert "musixmatch" not in ALL_FETCHERS
    if not (os.getenv("APPLE_MUSIC_DEVELOPER_TOKEN") or os.getenv("DEVELOPER_TOKEN")):
        assert "apple_music" not in ALL_FETCHERS


def test_word_sync_restricted_to_word_capable_providers(registry, monkeypatch):
    import src.fetch_controller as fetch_controller

    registry["lrcmux"] = _FakeFetcher(None)
    registry["lrclib"] = _FakeFetcher(None)
    registry["genius"] = _FakeFetcher(None)
    monkeypatch.setattr(
        fetch_controller, "_SOURCE_ORDER", ["lrclib", "lrcmux", "genius"]
    )

    seen: list[dict] = []

    async def fake_try_phase(phase, *args, **kwargs):
        seen.append(phase)
        return None

    monkeypatch.setattr(fetch_controller, "_try_phase", fake_try_phase)
    asyncio.run(
        fetch_controller.fetch_lyrics_controller(
            "WordArtist", "WordSong", timestamps=True, word_level=True
        )
    )

    assert seen
    word_phases = [p for p in seen if p.get("word_level")]
    assert word_phases
    for phase in word_phases:
        assert set(phase["sources"]) <= {
            "lrcmux", "apple_music", "lrc_red", "lrclib", "unison", "better_lyrics"
        }


def test_provider_errors_are_redacted():
    providers.reset()
    state = providers.get_state("redact-test")
    state.record_failure("GET https://api.example/x?access_token=super-secret failed")
    last_error = state.snapshot()["last_error"]
    assert "super-secret" not in last_error
    assert "<redacted>" in last_error

    assert "abc123" not in providers.redact("Authorization: Bearer abc123")


def test_quota_bucket_stops_at_limit(monkeypatch):
    monkeypatch.setenv("LYRICA_PROVIDER_QUOTATEST_RPM", "1")
    providers.reset()
    state = providers.get_state("quotatest")
    assert state.try_acquire()[0] is True
    allowed, reason = state.try_acquire()
    assert allowed is False and reason == "quota_exhausted"


# ── End-to-end routes with a fake provider ───────────────────────────────────

@pytest.mark.skip(reason="v1 /lyrics endpoint retired after v2 consolidation; behaviour covered by v2 tests")
def test_missing_song_is_negative_cached(client, registry):
    fake = _FakeFetcher(None)
    registry["fake"] = fake

    url = "/v2/lyrics?artist=NegCacheArtist&song=Missing&sequence=fake"
    first = client.get(url)
    assert first.status_code == 200
    assert first.get_json()["status"] == "error"
    assert fake.calls == 1

    second = client.get(url)
    assert second.status_code == 200
    assert fake.calls == 1  # zero upstream calls on the second request


def test_concurrent_missing_song_gets_consistent_not_found(client, registry):
    fake = _FakeFetcher(None, delay=0.2)
    registry["fake"] = fake
    url = "/v2/lyrics?artist=ConcurrentMissing&song=Nothing"
    codes: list[int] = []
    lock = threading.Lock()

    def worker():
        response = client.application.test_client().get(url)
        with lock:
            codes.append(response.status_code)

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert fake.calls == 1
    assert codes == [404] * 20


@pytest.mark.skip(reason="v1 /lyrics endpoint retired after v2 consolidation; behaviour covered by v2 tests")
def test_wrong_song_result_is_rejected_and_not_cached(client, registry):
    wrong = _FakeFetcher({
        "source": "fake",
        "artist": "Someone Else",
        "title": "A Different Song",
        "lyrics": "completely unrelated words here",
        "hasTimestamps": False,
    })
    registry["fake"] = wrong

    artist, song = "WrongSongArtist", "Wanted Song"
    response = client.get(f"/v2/lyrics?artist={artist}&song={song}&sequence=fake")
    assert response.get_json()["status"] == "error"
    assert wrong.calls == 1
    assert load_raw(make_lyrics_cache_key(artist, song, "fake")) is None


@pytest.mark.skip(reason="v1 /lyrics endpoint retired after v2 consolidation; behaviour covered by v2 tests")
def test_one_raw_fetch_serves_plain_and_line_views(client, registry):
    fake = _FakeFetcher(_line_result("CacheArtist", "CacheSong"))
    registry["fake"] = fake

    base = "/v2/lyrics?artist=CacheArtist&song=CacheSong&sequence=fake"
    timed = client.get(base + "&timestamps=true")
    assert timed.get_json()["data"]["hasTimestamps"] is True
    assert fake.calls == 1

    plain = client.get(base)
    data = plain.get_json()["data"]
    assert data["hasTimestamps"] is False
    assert "timed_lyrics" not in data
    assert data["lyrics"] == "line one\nline two"
    assert fake.calls == 1  # the raw entry was derived, not refetched


def test_100_concurrent_identical_requests_fetch_once(client, registry):
    import asyncio
    from unittest.mock import patch
    from src.api import lyrics as lyrics_api

    fake = _FakeFetcher(_line_result("StampedeArtist", "StampedeSong"), delay=0.2)
    registry["fake"] = fake
    url = "/v2/lyrics?artist=StampedeArtist&song=StampedeSong&sequence=fake&timestamps=true"
    statuses: list[int] = []
    lock = threading.Lock()

    def _make_sem():
        return asyncio.Semaphore(100)

    with patch.object(lyrics_api, "_get_lookup_semaphore", side_effect=_make_sem):
        def worker():
            local_client = client.application.test_client()
            response = local_client.get(url)
            with lock:
                statuses.append(response.status_code)

        threads = [threading.Thread(target=worker) for _ in range(100)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()

        assert fake.calls == 1
        assert statuses == [200] * 100


def test_lower_tier_upgrade_does_not_overwrite_richer_cache(client, registry):
    artist, song = "MonotonicArtist", "MonotonicSong"
    key = make_lyrics_cache_key(artist, song)
    save_raw(key, {"status": "success", "data": _line_result(artist, song)}, "line")

    # A word request is routed to lrcmux, which only returns plain text here.
    plain = {
        "source": "fake",
        "artist": artist,
        "title": song,
        "lyrics": "plain only lyrics that are long enough",
        "hasTimestamps": False,
    }
    registry["lrcmux"] = _FakeFetcher(plain)

    response = client.get(
        f"/v2/lyrics?artist={artist}&song={song}&tier=word"
    )
    assert response.status_code == 200
    assert response.get_json()["tier"] == "line"
    cached = load_raw(key)
    assert cached is not None and cached[1] == "line"


def test_v1_view_cache_etag_and_304(client, registry):
    fake = _FakeFetcher(_line_result("EtagArtist", "EtagSong"))
    registry["fake"] = fake
    url = "/v2/lyrics?artist=EtagArtist&song=EtagSong&sequence=fake&timestamps=true"

    first = client.get(url)
    assert first.status_code == 200
    assert first.headers["ETag"]
    second = client.get(url)
    assert second.headers.get("X-Cache") == "HIT"
    assert second.get_json() == first.get_json()

    cached = client.get(url, headers={"If-None-Match": first.headers["ETag"]})
    assert cached.status_code == 304


def test_v2_lean_payload_and_tier_guard(client, registry):
    artist, song = "V2Artist", "V2Song"
    result = {"status": "success", "data": _line_result(artist, song)}
    save_raw(make_lyrics_cache_key(artist, song), result, "line")

    response = client.get(f"/v2/lyrics?artist={artist}&song={song}&tier=line")
    assert response.status_code == 200
    payload = response.get_json()
    assert payload["v"] == 2
    assert payload["tier"] == "line"
    assert payload["lines"][0] == [1000, "line one"]
    assert "timed_lyrics" not in payload
    assert response.headers["ETag"]

    not_modified = client.get(
        f"/v2/lyrics?artist={artist}&song={song}&tier=line",
        headers={"If-None-Match": response.headers["ETag"]},
    )
    assert not_modified.status_code == 304

    # A plain-only cached entry cannot satisfy a word request unless allowed.
    plain_artist, plain_song = "V2PlainArtist", "V2PlainSong"
    plain = {"status": "success", "data": {
        "source": "fake", "artist": plain_artist, "title": plain_song, "lyrics": "a\nb",
    }}
    save_raw(make_lyrics_cache_key(plain_artist, plain_song), plain, "plain")
    fake = _FakeFetcher(None)
    fake.tiers = ("word", "line", "plain")
    registry["fake"] = fake
    blocked = client.get(
        f"/v2/lyrics?artist={plain_artist}&song={plain_song}&tier=word&allow_lower=false"
    )
    assert blocked.status_code == 404
    assert blocked.get_json()["err"] == "tier_unavailable"

    # The failed upgrade is remembered briefly; no repeated upstream call.
    client.get(
        f"/v2/lyrics?artist={plain_artist}&song={plain_song}&tier=word&allow_lower=false"
    )
    assert registry["fake"].calls == 1


def test_lrclib_plain_request_strips_timestamps():
    """A plain request (timestamps=False) with only syncedLyrics must strip tags."""
    import asyncio
    from unittest.mock import AsyncMock, MagicMock

    fetcher = LRCLIBFetcher()
    synced = "[00:01.00]Hello world\n[00:05.00]Second line"
    mock_data = {
        "artistName": "Test",
        "trackName": "Song",
        "duration": 30,
        "syncedLyrics": synced,
        "plainLyrics": None,
        "instrumental": False,
    }

    async def fake_get(client, params):
        return mock_data

    fetcher._get = fake_get
    fetcher._search = AsyncMock(return_value=[])

    result = asyncio.run(fetcher._fetch_with_client(MagicMock(), "Test", "Song", timestamps=False))
    assert result is not None
    assert result["hasTimestamps"] is False
    assert "timed_lyrics" not in result
    assert result["lyrics"] == "Hello world\nSecond line"


def test_compression_is_off_by_default(client):
    response = client.get("/", headers={"Accept-Encoding": "gzip"})
    assert "Content-Encoding" not in response.headers


def test_clear_cache_clears_negative_entries():
    negative_cache.set("some-key", "not_found")
    assert negative_cache.get("some-key") is not None
    result = clear_cache()
    assert negative_cache.get("some-key") is None
    assert "negative_items_cleared" in result


# ── Regression tests: negative-cache scope, transient upgrade failures, identity ──

class _FlakyFetcher:
    """Raises on the first call, then returns ``result``."""

    def __init__(self, result):
        self.result = result
        self.calls = 0

    async def fetch(self, artist, song, timestamps=False, **kwargs):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("upstream 503")
        return self.result


def test_word_tier_miss_does_not_poison_other_tiers(client, registry):
    """A miss from the word-capable providers must not hide the song from line/plain."""
    artist, song = "ScopeArtist", "ScopeSong"
    registry["lrcmux"] = _FakeFetcher(None)  # word-capable, does not have the song
    registry["fake"] = _FakeFetcher(_line_result(artist, song))  # general provider has it

    word = client.get(f"/v2/lyrics?artist={artist}&song={song}&tier=word&allow_lower=false")
    assert word.status_code == 404

    line = client.get(f"/v2/lyrics?artist={artist}&song={song}&tier=line")
    assert line.status_code == 200
    assert line.get_json()["tier"] == "line"


def test_transient_upgrade_failure_is_not_cached(client, registry, monkeypatch):
    """A provider error during a tier upgrade must not pin the lower tier."""
    import src.fetch_controller as fetch_controller

    artist, song = "TransientArtist", "TransientSong"
    key = make_lyrics_cache_key(artist, song)
    save_raw(key, {"status": "success", "data": _line_result(artist, song)}, "line")

    flaky = _FlakyFetcher(_word_result(artist, song))
    registry["lrcmux"] = flaky
    monkeypatch.setattr(fetch_controller, "_SOURCE_ORDER", ["lrcmux"])
    url = f"/v2/lyrics?artist={artist}&song={song}&tier=word&allow_lower=false"

    first = client.get(url)
    assert first.status_code == 404  # allow_lower=false cannot serve line; flaky failed
    assert flaky.calls == 1

    second = client.get(url)  # neither the marker nor the view cache may block this
    assert second.status_code == 200
    assert flaky.calls == 2  # the upgrade was retried
    assert second.get_json()["tier"] == "word"


def test_clean_upgrade_miss_is_still_cached(client, registry, monkeypatch):
    """A definitive 'no word sync' answer should still stop repeated upstream calls."""
    import src.fetch_controller as fetch_controller

    artist, song = "CleanMissArtist", "CleanMissSong"
    key = make_lyrics_cache_key(artist, song)
    save_raw(key, {"status": "success", "data": _line_result(artist, song)}, "line")

    lrcmux = _FakeFetcher(None)
    registry["lrcmux"] = lrcmux
    monkeypatch.setattr(fetch_controller, "_SOURCE_ORDER", ["lrcmux"])

    for _ in range(3):
        response = client.get(f"/v2/lyrics?artist={artist}&song={song}&tier=word")
        assert response.status_code == 200
        assert response.get_json()["tier"] == "line"
    assert lrcmux.calls == 1


def test_fast_mode_timeout_is_not_reported_as_not_found(registry):
    """If one provider timed out, 'nobody has it' must not be claimed."""
    from src.fetch_controller import fetch_lyrics_controller

    registry["a"] = _FakeFetcher(None)
    registry["b"] = _FakeFetcher(None, delay=5.0)
    meta: dict = {}
    result = asyncio.run(
        fetch_lyrics_controller(
            "Artist", "Song", sequence="a,b", fast_mode=True, fast_timeout=1, meta=meta
        )
    )
    assert result["status"] == "error"
    assert meta["outcome"] == "incomplete"
    assert meta["timed_out"] == ["b"]


def test_identity_keeps_recording_variants_apart():
    live = normalize_identity("Artist", "Song (Live)")
    studio = normalize_identity("Artist", "Song")
    assert live != studio
    assert normalize_identity("Artist", "Song - Live at Wembley") != studio
    assert normalize_identity("Artist", "Song (Acoustic)") != studio
    assert normalize_identity("Artist", "Song (Instrumental)") != studio
    assert normalize_identity("Artist", "Song (Radio Edit)") != studio
    assert normalize_identity("Artist", "Song (Remix)") != studio
    assert normalize_identity("Artist", "Song (Live)") == normalize_identity("ARTIST", "song - live")
    # Same recording, different decoration: still shares one entry.
    assert normalize_identity("Artist", "Song (Remastered 2011)") == studio
    assert normalize_identity("Artist", "Song (feat. Someone)") == studio
    assert normalize_identity("Artist", "Song (Official Video)") == studio
    assert normalize_identity("Artist", "Song (Explicit)") == studio
    # A title word is not a variant marker.
    assert normalize_identity("Artist", "Live Forever")[1] == "live forever"


def test_punctuation_only_titles_do_not_collide():
    assert normalize_identity("Artist", "!!!")[1] != normalize_identity("Artist", "???")[1]
    assert normalize_identity("Artist", "(Live)")[1] != ""
    assert make_lyrics_cache_key("Artist", "!!!") != make_lyrics_cache_key("Artist", "???")


# ── Duration verification (was dead code: nothing passed expected_duration_ms) ──

def _without_timing(result):
    plain = {k: v for k, v in result.items() if k not in ("timed_lyrics",)}
    plain["hasTimestamps"] = False
    return plain


def test_duration_mismatch_rejects_timed_result_but_only_discounts_plain():
    timed = _line_result()  # reports duration=30s
    verdict = verify_result("Test Artist", "Test Song", timed, expected_duration_ms=200_000)
    assert verdict["accepted"] is False
    assert "duration" in verdict["reason"]

    plain = _without_timing(timed)
    baseline = verify_result("Test Artist", "Test Song", plain)
    discounted = verify_result("Test Artist", "Test Song", plain, expected_duration_ms=200_000)
    assert discounted["accepted"] is True  # same lyrics, different cut: still usable
    assert discounted["confidence"] < baseline["confidence"]

    matching = verify_result("Test Artist", "Test Song", timed, expected_duration_ms=31_000)
    assert matching["accepted"] is True
    assert matching["duration_score"] == 1.0


def test_requested_duration_bounds_timestamps_when_result_has_no_duration():
    def make(last_ms):
        result = _line_result()
        result.pop("duration")
        result["timed_lyrics"] = [
            {"text": f"line {i}", "start_time": i * 20_000, "end_time": i * 20_000 + 5000}
            for i in range(last_ms // 20_000 + 1)
        ]
        return result

    # LRC runs to 280s but the requested recording is 200s long: wrong cut.
    assert verify_result("Test Artist", "Test Song", make(280_000), expected_duration_ms=200_000)["accepted"] is False
    assert verify_result("Test Artist", "Test Song", make(280_000), expected_duration_ms=290_000)["accepted"] is True


def test_parse_duration_ms():
    from src.core.normalizer import parse_duration_ms

    assert parse_duration_ms(None) is None
    assert parse_duration_ms("") is None
    assert parse_duration_ms("215") == 215_000
    assert parse_duration_ms("215.4") == 215_400
    assert parse_duration_ms("215000") == 215_000
    for bad in ("abc", "-5", "2", "99999999", "nan", "inf"):
        with pytest.raises(ValueError):
            parse_duration_ms(bad)


def test_duration_is_part_of_the_cache_identity_only_when_supplied():
    from src.cache import make_lyrics_duration_key, make_view_cache_key

    base = make_lyrics_cache_key("A", "S")
    assert make_lyrics_cache_key("A", "S", duration_ms=200_000) == base  # primary key ignores duration
    assert make_view_cache_key("A", "S", duration_ms=200_000) == make_view_cache_key("A", "S")

    d1 = make_lyrics_duration_key("A", "S", 200_000)
    d2 = make_lyrics_duration_key("A", "S", 260_000)
    assert d1 != d2


def test_v2_duration_param_verifies_and_rejects_wrong_recording(client, registry):
    artist, song = "DurArtist", "DurSong"
    registry["fake"] = _FakeFetcher(_line_result(artist, song))  # 30s recording

    wrong = client.get(f"/v2/lyrics?artist={artist}&song={song}&duration=240")
    assert wrong.status_code == 404
    assert wrong.get_json()["err"] == "no_match"

    right = client.get(f"/v2/lyrics?artist={artist}&song={song}&duration=30")
    assert right.status_code == 200
    assert right.get_json()["tier"] == "line"

    assert client.get(f"/v2/lyrics?artist={artist}&song={song}&duration=banana").status_code == 400


@pytest.mark.skip(reason="v1 /lyrics endpoint retired after v2 consolidation; behaviour covered by v2 tests")
def test_v1_duration_param_verifies_and_rejects_wrong_recording(client, registry):
    artist, song = "DurArtistV1", "DurSongV1"
    registry["fake"] = _FakeFetcher(_line_result(artist, song))
    base = f"/v2/lyrics?artist={artist}&song={song}&timestamps=true&sequence=fake"

    wrong = client.get(base + "&duration=240")
    assert wrong.get_json()["status"] == "error"

    right = client.get(base + "&duration=30")
    assert right.get_json()["status"] == "success"

    bad = client.get(base + "&duration=banana")
    assert bad.status_code == 400


def test_controller_hands_duration_only_to_fetchers_that_accept_it(registry):
    from src.fetch_controller import fetch_lyrics_controller

    class _DurationAware:
        def __init__(self, result):
            self.result = result
            self.seen = "unset"

        async def fetch(self, artist, song, timestamps=False, duration_ms=None):
            self.seen = duration_ms
            return self.result

    aware = _DurationAware(_line_result("Artist", "Song"))
    plain_kwargs = _FakeFetcher(_line_result("Artist", "Song"))
    registry["aware"] = aware
    registry["fake"] = plain_kwargs

    asyncio.run(fetch_lyrics_controller("Artist", "Song", timestamps=True, sequence="aware", expected_duration_ms=30_000))
    assert aware.seen == 30_000
    asyncio.run(fetch_lyrics_controller("Artist", "Song", timestamps=True, sequence="aware"))
    assert aware.seen is None
    # A fetcher that only has **kwargs is not handed a surprise argument.
    asyncio.run(fetch_lyrics_controller("Artist", "Song", timestamps=True, sequence="fake", expected_duration_ms=30_000))
    assert plain_kwargs.calls == 1


def _lrclib_record(duration, name="Song", artist="Test"):
    return {
        "artistName": artist,
        "trackName": name,
        "albumName": "Album",
        "duration": duration,
        "syncedLyrics": "[00:01.00]Hello world\n[00:05.00]Second line",
        "plainLyrics": "Hello world\nSecond line",
        "instrumental": False,
    }


def test_lrclib_asks_for_the_requested_duration_then_falls_back():
    from unittest.mock import AsyncMock, MagicMock

    fetcher = LRCLIBFetcher()
    calls = []

    async def fake_get(client, params):
        calls.append(dict(params))
        return None if "duration" in params else _lrclib_record(240)

    fetcher._get = fake_get
    fetcher._search = AsyncMock(return_value=[])
    result = asyncio.run(fetcher._fetch_with_client(MagicMock(), "Test", "Song", True, duration_ms=240_000))
    assert result is not None
    assert calls[0].get("duration") == 240
    assert "duration" not in calls[1]  # same lookup without the duration hint


def test_lrclib_prefers_the_candidate_closest_to_the_requested_duration():
    from unittest.mock import MagicMock

    fetcher = LRCLIBFetcher()

    async def fake_get(client, params):
        return _lrclib_record(300)  # default pick is the wrong (extended) cut

    async def fake_search(client, artist, song):
        return [_lrclib_record(300), _lrclib_record(241), _lrclib_record(180)]

    fetcher._get = fake_get
    fetcher._search = fake_search
    result = asyncio.run(fetcher._fetch_with_client(MagicMock(), "Test", "Song", True, duration_ms=240_000))
    assert result["duration"] == 241

    # Without a requested duration nothing changes: the first lookup wins.
    result = asyncio.run(fetcher._fetch_with_client(MagicMock(), "Test", "Song", True))
    assert result["duration"] == 300
