"""Shared proxy policy for the standalone services.

A single rule decides whether a source may use the configured proxy pool:

  * Sources that block datacenter IPs (QQ, Kuwo, Kugou, VIBE, Genie,
    PetitLyrics, Lrc.red, YTMusic) use the configured proxy by default.
  * Others (Better Lyrics, Unison, LRCLIB, Lrcmux) do NOT use a proxy by
    default; a user must opt them in via ``.lyrica.config`` / the
    ``LYRICA_PROXY_SOURCES`` env var (comma-separated source names).

The proxy URL itself comes from the usual ``PROXY_URL`` (or component) env
vars, so the whole system shares one configured pool.
"""

from __future__ import annotations

import os

# Sources that are known to block datacenter IPs.
BLOCKING_BY_DEFAULT = {
    "qqmusic", "kuwo", "kugou", "vibe", "genie", "petitlyrics", "lrc_red", "ytmusic",
}

# Sources that must NOT use a proxy unless explicitly configured.
EXEMPT_BY_DEFAULT = {"better_lyrics", "unison", "lrclib", "lrcmux"}


def _raw_proxy_url() -> str | None:
    full = os.environ.get("PROXY_URL", "").strip()
    if full:
        return full
    user = os.environ.get("PROXY_USER", "").strip()
    passwd = os.environ.get("PROXY_PASS", "").strip()
    host = os.environ.get("PROXY_HOST", "").strip()
    port = os.environ.get("PROXY_PORT", "80").strip()
    if user and passwd and host:
        return f"http://{user}:{passwd}@{host}:{port}"
    return None


def _configured_sources() -> set[str] | None:
    raw = os.environ.get("LYRICA_PROXY_SOURCES")
    if raw is None:
        return None
    return {s.strip() for s in raw.split(",") if s.strip()}


def should_use_proxy(source: str) -> bool:
    override = _configured_sources()
    if override is not None:
        return source in override
    return source in BLOCKING_BY_DEFAULT


def proxy_url_for(source: str) -> str | None:
    """Return the proxy URL for ``source`` under the shared policy, or None."""
    if not should_use_proxy(source):
        return None
    return _raw_proxy_url()
