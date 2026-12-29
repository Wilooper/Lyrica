"""Strict provider contract for Lyrica v2.

Files under ``src/providers/`` may import only the Python standard library and
this module — no ``matching/``, no ``httpx.AsyncClient`` creation, no ``redis``,
and no higher layers (``manager/``, ``service/``, ``infra/``, ``api/``).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Protocol, runtime_checkable

Tier = Literal["plain", "line", "word", "syllable"]


class ProviderError(Exception):
    """Base class for typed upstream/transport provider failures."""


class ProviderTimeout(ProviderError):
    """Raised when an upstream request times out."""


class ProviderConnectError(ProviderError):
    """Raised when connecting to an upstream host fails."""


class ProviderHTTPError(ProviderError):
    """Raised for unexpected HTTP error status codes."""

    def __init__(self, status: int, message: str = "") -> None:
        self.status = status
        super().__init__(message or f"HTTP {status}")


class ProviderRateLimited(ProviderHTTPError):
    """Raised for HTTP 429 rate-limit responses."""

    def __init__(self, retry_after: float | None = None, message: str = "") -> None:
        self.retry_after = retry_after
        super().__init__(429, message or "HTTP 429")


class ProviderAuthError(ProviderHTTPError):
    """Raised for HTTP 401/403 authentication or authorization failures."""

    def __init__(self, status: int = 401, message: str = "") -> None:
        super().__init__(status, message or f"HTTP {status}")


class ProviderBadResponse(ProviderError):
    """Raised when an upstream returns malformed JSON/XML/HTML/KRC payloads."""


@dataclass(frozen=True)
class CredentialSpec:
    """Declarative credential requirement handled by ``manager/http.py``."""

    name: str
    env_vars: tuple[str, ...]
    allowed_hosts: tuple[str, ...]
    header: str
    scheme: str = ""
    required: bool = False


@dataclass(frozen=True)
class Query:
    """Normalized lookup request passed to ``Provider.search()``."""

    artist: str
    song: str
    duration_ms: int | None = None
    want_tier: str = "line"


@dataclass(frozen=True)
class RawLyrics:
    """Parsed lyrics returned by a provider (or carried inline on a Candidate)."""

    text: str
    timed_lines: list[dict[str, Any]] = field(default_factory=list)
    tier: str = "plain"
    source_meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Candidate:
    """Search hit holding only metadata returned by the provider."""

    id: str
    title: str
    artists: tuple[str, ...]
    duration_ms: int | None = None
    unverified_metadata: bool = False
    lyrics: RawLyrics | None = None


class Http(Protocol):
    """Scoped HTTP interface injected by the manager for each provider call."""

    async def get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
        allow_404: bool = False,
    ) -> Any: ...

    async def post(
        self,
        url: str,
        *,
        json: Any | None = None,
        data: Any | None = None,
        headers: dict[str, str] | None = None,
        timeout: float | None = None,
        allow_404: bool = False,
    ) -> Any: ...


@runtime_checkable
class Provider(Protocol):
    """Parse-only provider contract.

    Providers declare their own sequence ID, default RPM, timeout, tiers,
    regions, scripts, and credentials. Adding a provider must not require
    editing ``manager/`` or ``manager/http.py``.
    """

    name: str
    sequence_id: int
    tiers: frozenset[str]
    regions: tuple[str, ...]
    scripts: tuple[str, ...]
    default_rpm: int
    default_timeout_s: float
    default_concurrency: int
    proxy_default: bool
    credentials: tuple[CredentialSpec, ...]

    async def search(self, query: Query, http: Http) -> list[Candidate]: ...

    async def get_lyrics(
        self, candidate: Candidate, tier: str, http: Http
    ) -> RawLyrics | None: ...
