"""
Test/test_fastapi_api.py

Offline unit tests for the FastAPI layer's pure helpers:
  * config=true tier derivation from .lyrica.config values
  * boolean parsing
  * rate-limiter key extraction (X-Forwarded-For aware)

No server or network is used.
"""

from __future__ import annotations

import os
import sys
from types import SimpleNamespace

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from src.api.lyrics import _as_bool, _tier_from_config
from src.api.deps import _client_key


class TestConfigTier:
    def test_plain_when_no_defaults(self):
        cfg = SimpleNamespace(default_timestamps=False, default_word=False, default_syllabus=False)
        assert _tier_from_config(cfg) == "plain"

    def test_line_when_timestamps(self):
        cfg = SimpleNamespace(default_timestamps=True, default_word=False, default_syllabus=False)
        assert _tier_from_config(cfg) == "line"

    def test_word_when_timestamps_and_word(self):
        cfg = SimpleNamespace(default_timestamps=True, default_word=True, default_syllabus=False)
        assert _tier_from_config(cfg) == "word"

    def test_syllable_when_timestamps_and_syllabus(self):
        cfg = SimpleNamespace(default_timestamps=True, default_word=False, default_syllabus=True)
        assert _tier_from_config(cfg) == "syllable"

    def test_missing_attributes_default_gracefully(self):
        assert _tier_from_config(SimpleNamespace()) == "plain"


class TestBool:
    def test_parsing(self):
        assert _as_bool("true") is True
        assert _as_bool("TRUE") is True
        assert _as_bool("false") is False
        assert _as_bool(None) is False
        assert _as_bool(None, True) is True
        assert _as_bool("1") is False  # only 'true' counts, mirroring Flask args


class TestClientKey:
    def _req(self, headers=None, client=("10.0.0.1", 1234)):
        return SimpleNamespace(headers=headers or {}, client=SimpleNamespace(host=client[0]) if client else None)

    def test_prefers_forwarded_for(self):
        import ipaddress
        from src.api import deps

        # Untrusted peer cannot spoof X-Forwarded-For
        assert _client_key(self._req({"x-forwarded-for": "1.2.3.4, 5.6.7.8"})) == "10.0.0.1"
        # Trusted proxy uses X-Forwarded-For
        orig = deps._TRUSTED_PROXIES
        deps._TRUSTED_PROXIES = [ipaddress.ip_network("10.0.0.1/32")]
        try:
            # Rightmost untrusted hop wins (prevents client-spoofed leftmost X-Forwarded-For)
            assert _client_key(self._req({"x-forwarded-for": "1.2.3.4, 5.6.7.8"})) == "5.6.7.8"
        finally:
            deps._TRUSTED_PROXIES = orig

    def test_falls_back_to_remote_addr(self):
        assert _client_key(self._req()) == "10.0.0.1"

    def test_unknown_without_client(self):
        assert _client_key(self._req(client=None)) == "unknown"
