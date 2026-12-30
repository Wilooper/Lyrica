"""Regression tests: /docs usability, fetcher capability declarations, legacy
parameters, and the controller's capability-driven routing (no network)."""

from __future__ import annotations

import asyncio
import os

import pytest

os.environ.setdefault("RATELIMIT_ENABLED", "false")
os.environ.setdefault("LYRICA_RATELIMIT_ENABLED", "false")
os.environ.setdefault("LOG_LEVEL", "WARNING")
os.environ.setdefault("ADMIN_KEY", "test-admin-key")

from starlette.testclient import TestClient  # noqa: E402

import src.api.lyrics as lyrics_api  # noqa: E402
import src.fetch_controller as fc  # noqa: E402
from src.asgi import create_app  # noqa: E402
from src.core.tiers import TIERS  # noqa: E402
from src.sources import ALL_FETCHERS  # noqa: E402
from src.sources.base_fetcher import BaseFetcher, fetcher_tiers, tier_code  # noqa: E402


@pytest.fixture(scope="module")
def app():
    return create_app()


@pytest.fixture(scope="module")
def client(app):
    return TestClient(app)


@pytest.fixture(scope="module")
def spec(app):
    return app.openapi()


# ── /docs ────────────────────────────────────────────────────────────────────
def test_lyrics_endpoint_has_fillable_required_fields(spec):
    params = {p["name"]: p for p in spec["paths"]["/lyrics"]["get"]["parameters"]}
    assert params["artist"]["required"] and params["song"]["required"]
    assert set(params["tier"]["schema"]["anyOf"][0]["enum"]) == set(TIERS)
    for name in ("translate", "fast", "lite", "allow_lower", "sequence", "duration"):
        assert name in params, name


def test_every_documented_get_with_input_declares_it(spec):
    expected_required = {
        "/metadata": {"artist", "song"},
    }
    for path, names in expected_required.items():
        required = {p["name"] for p in spec["paths"][path]["get"]["parameters"] if p.get("required")}
        assert required == names, path


def test_no_duplicate_or_alias_paths_in_docs(spec):
    paths = set(spec["paths"])
    for hidden in ("/lyrics/", "/v2/lyrics", "/v2/capabilities", "/metadata/", "/admin/cache/stats", "/admin/cache/clear", "/", "/app", "/favicon.ico"):
        assert hidden not in paths, hidden
    # no path appears both with and without a trailing slash
    stripped = [p.rstrip("/") or "/" for p in paths]
    assert len(stripped) == len(set(stripped))


def test_operation_ids_are_unique(spec):
    ids = [op["operationId"] for ops in spec["paths"].values() for op in ops.values()]
    assert len(ids) == len(set(ids))


def test_proxy_remove_documents_delete_only(spec):
    assert set(spec["paths"]["/proxy/remove"]) == {"delete"}


def test_admin_routes_show_authorize(spec):
    assert "AdminBearer" in set(spec["components"]["securitySchemes"])
    assert spec["paths"]["/proxy/list"]["get"]["security"]
    assert "security" not in spec["paths"]["/lyrics"]["get"]


# ── hidden aliases and historical error envelopes still work ─────────────────
@pytest.mark.parametrize("path", ["/lyrics", "/lyrics/", "/v2/lyrics"])
def test_lyrics_aliases_keep_missing_param_envelope(client, path):
    r = client.get(path)
    assert r.status_code == 400
    assert r.json() == {"err": "missing_artist_or_song"}


@pytest.mark.parametrize("path", ["/metadata", "/metadata/"])
def test_metadata_missing_params_is_400_not_422(client, path):
    r = client.get(path)
    assert r.status_code == 400
    assert r.json()["error"]["message"] == "Artist and song name are required"


def test_other_required_params_keep_400_envelopes(client):
    assert client.get("/suggestion").status_code == 404
    assert client.get("/api/jiosaavn/search").status_code == 410
    assert client.get("/api/jiosaavn/play").status_code == 410


def test_hidden_admin_aliases_still_enforce_auth(client):
    assert client.delete("/admin/cache").status_code == 403
    assert client.delete("/proxy/remove").status_code == 403


def test_bad_tier_is_400_and_tier_is_case_insensitive(client, monkeypatch):
    seen = {}

    async def spy(artist, song, **kw):
        seen.update(kw)
        return None, None, "k", {"outcome": "not_found"}

    monkeypatch.setattr(lyrics_api, "_get_raw_lyrics_async", spy)
    bad = client.get("/v2/lyrics?artist=A&song=B&tier=banana")
    assert bad.status_code == 400
    assert bad.json() == {"err": "bad_tier", "allowed": list(TIERS)}
    ok = client.get("/v2/lyrics?artist=A&song=B&tier=WORD")
    assert ok.status_code == 404  # reached the provider layer (not found)
    assert seen["word_level"] is True and seen["syllabus"] is False


# ── legacy v1 flags / sequence reach the provider layer ──────────────────────
@pytest.mark.parametrize(
    "query, timestamps, word_level, syllabus",
    [
        ("timestamps=true", True, False, False),
        ("timestamps=false", False, False, False),
        ("timestamps=true&tier=plain", False, False, False),  # tier wins
        ("word=true", True, False, False),  # removed legacy flag is ignored (defaults to line)
        ("syllabus=true", True, False, False),  # removed legacy flag is ignored (defaults to line)
    ],
)
def test_legacy_flags_map_to_tier(client, monkeypatch, query, timestamps, word_level, syllabus):
    seen = {}

    async def spy(artist, song, **kw):
        seen.update(kw)
        return None, None, "k", {"outcome": "not_found"}

    monkeypatch.setattr(lyrics_api, "_get_raw_lyrics_async", spy)
    client.get(f"/v2/lyrics?artist=A&song=B&{query}")
    assert (seen["timestamps"], seen["word_level"], seen["syllabus"]) == (timestamps, word_level, syllabus)


def test_removed_word_and_syllabus_params_not_in_openapi(client):
    schema = client.get("/openapi.json").json()
    params = {p["name"] for p in schema["paths"]["/lyrics"]["get"].get("parameters", [])}
    assert "word" not in params
    assert "syllabus" not in params


def test_sequence_is_forwarded(client, monkeypatch):
    seen = {}

    async def spy(artist, song, **kw):
        seen.update(kw)
        return None, None, "k", {"outcome": "not_found"}

    monkeypatch.setattr(lyrics_api, "_get_raw_lyrics_async", spy)
    client.get("/v2/lyrics?artist=A&song=B&sequence=lrclib,lrcmux")
    assert seen["sequence"] == "lrclib,lrcmux"
    seen.clear()
    client.get("/v2/lyrics?artist=A&song=B")
    assert seen["sequence"] is None


def test_sequence_is_canonicalised_so_junk_cannot_fragment_the_cache(client, monkeypatch):
    seen = []

    async def spy(artist, song, **kw):
        seen.append(kw["sequence"])
        return None, None, "k", {"outcome": "not_found"}

    monkeypatch.setattr(lyrics_api, "_get_raw_lyrics_async", spy)
    for value in ("junk1", "junk2", "%2C%2C", "nope,alsonope"):
        client.get(f"/v2/lyrics?artist=A&song=B&sequence={value}")
    assert seen == [None, None, None, None]  # all behave (and cache) like the default
    seen.clear()
    client.get("/v2/lyrics?artist=A&song=B&sequence=LrcMux,junk,2,lrclib")
    assert seen == ["lrcmux,lrclib"]  # resolved, de-duplicated, order kept


async def _not_found_async(*a, **k):
    return None, None, "k", {"outcome": "not_found"}


def test_junk_flag_values_do_not_422(client, monkeypatch):
    monkeypatch.setattr(lyrics_api, "_get_raw_lyrics_async", _not_found_async)
    assert client.get("/v2/lyrics?artist=A&song=B&translate=yes&fast=1&lite=%20").status_code == 404


# ── fetcher capability declarations ──────────────────────────────────────────
def test_every_fetcher_declares_valid_tiers():
    assert ALL_FETCHERS
    for name, fetcher in ALL_FETCHERS.items():
        declared = getattr(fetcher, "tiers", None)
        assert declared and set(declared) <= set(TIERS), name
        assert "plain" in declared or name == "apple_music", name  # apple has no unsynced text


def test_capability_codes():
    expected = {"lyricsovh": "P", "lrclib": "WLP", "unison": "SWLP", "better_lyrics": "SWLP", "kugou": "WLP", "kuwo": "LP"}
    if "genius" in ALL_FETCHERS:
        expected["genius"] = "P"
    for name, code in expected.items():
        assert tier_code(ALL_FETCHERS[name]) == code, name


def test_controller_routing_tables_follow_declared_tiers():
    for name in ("lrclib", "lrcmux", "lrc_red", "unison", "better_lyrics", "kugou"):
        assert name in fc._WORD_CAPABLE, name
    assert "kuwo" not in fc._WORD_CAPABLE
    assert set(fc._PLAIN_ONLY) == {n for n, f in ALL_FETCHERS.items() if fetcher_tiers(f) == ("plain",)}


def test_capabilities_endpoint_lists_provider_details(client):
    body = client.get("/health").json()
    assert set(body["provider_details"]) == set(body["providers"])
    assert body["provider_details"]["unison"]["code"] == "SWLP"
    assert body["provider_details"]["lyricsovh"]["tiers"] == ["plain"]


def test_home_fetcher_table_is_generated_from_registry(client):
    table = client.get("/").json()["fetchers"]
    joined = " ".join(table.values())
    assert "Unison" in joined and "[WLP]" in joined


def test_new_source_without_controller_edits_is_routed(monkeypatch):
    class NewWordSource(BaseFetcher):
        source_name = "newword"
        tiers = ("word", "line", "plain")

        async def fetch(self, artist, song, timestamps=False):
            return None

    monkeypatch.setitem(ALL_FETCHERS, "newword", NewWordSource())
    monkeypatch.setattr(fc, "_SOURCE_ORDER", [*fc._SOURCE_ORDER, "newword"])
    assert "newword" in fc._providers_with_tier(("word", "syllable"), fc._WORD_PREFERRED)


# ── controller: kwargs by signature, single source of truth for "synced" ─────
def test_kwargs_are_passed_by_declared_name(monkeypatch):
    calls = {}

    class WithWord(BaseFetcher):
        source_name = "withword"

        async def fetch(self, artist, song, timestamps=False, word_level=False):
            calls["withword"] = {"timestamps": timestamps, "word_level": word_level}

    class Plain(BaseFetcher):
        source_name = "plainsrc"

        async def fetch(self, artist, song, timestamps=False):
            calls["plainsrc"] = {"timestamps": timestamps}

    monkeypatch.setitem(ALL_FETCHERS, "withword", WithWord())
    monkeypatch.setitem(ALL_FETCHERS, "plainsrc", Plain())

    async def run():
        await fc._try_fetcher("withword", "A", "B", True, word_level=True, syllabus=True)
        await fc._try_fetcher("plainsrc", "A", "B", True, word_level=True, syllabus=True)

    asyncio.run(run())
    assert calls["withword"] == {"timestamps": True, "word_level": True}
    assert calls["plainsrc"] == {"timestamps": True}


def test_word_detection_agrees_with_tier_resolver():
    line_only = {"timed_lyrics": [{"text": "a", "start_time": 0, "words": None}]}
    assert fc._is_word_synced_result(line_only) is False  # kugou-style `words: None`
    word = {"timed_lyrics": [{"text": "a", "start_time": 0, "words": [{"text": "a", "start": 0}]}]}
    assert fc._is_word_synced_result(word) is True
    assert fc._is_syllable_synced_result(word) is False
    syl = {"timed_lyrics": [{"text": "a", "start_time": 0, "words": [{"text": "a", "start": 0, "syllables": [{"text": "a", "start": 0}]}]}]}
    assert fc._is_syllable_synced_result(syl) is True


# ── config + Apple Music regressions ─────────────────────────────────────────
def test_user_config_supports_syllabus_default():
    from src.user_config import UserConfig

    cfg = UserConfig()
    assert cfg.default_syllabus is False
    assert cfg.to_dict()["defaults"]["syllabus"] is False
    assert lyrics_api._tier_from_config(type("C", (), {"default_timestamps": True, "default_word": False, "default_syllabus": True})()) == "syllable"


def test_apple_storefront_fallback_does_not_raise(monkeypatch):
    am = pytest.importorskip("src.sources.apple_music_fetcher")

    async def no_data(*_a, **_k):
        return None

    monkeypatch.setattr(am, "_am_request", no_data)
    assert asyncio.run(am._am_resolve_storefront(object(), {})) == am._resolve_storefront()
