import httpx
import asyncio
import inspect
import logging
import os
import re
import threading
import weakref
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal


OutcomeStatus = Literal["found", "not_found", "error"]


@dataclass(frozen=True)
class ProviderOutcome:
    """Canonical result envelope returned by providers.

    Distinguishes a real ``not_found`` from an upstream ``error`` so outages
    are never negative-cached as missing songs.
    """

    status: OutcomeStatus
    data: dict | None = None
    error: str | None = None
    error_type: str | None = None

    @classmethod
    def found(cls, data: dict) -> "ProviderOutcome":
        return cls(status="found", data=data)

    @classmethod
    def not_found(cls) -> "ProviderOutcome":
        return cls(status="not_found")

    @classmethod
    def failed(cls, error: BaseException | str) -> "ProviderOutcome":
        if isinstance(error, BaseException):
            return cls(status="error", error=str(error), error_type=type(error).__name__)
        return cls(status="error", error=str(error), error_type="ProviderError")

logger = logging.getLogger("base_fetcher")

# --------------------------------------------------------------------------- #
# Shared async HTTP client — one client per event loop.
#
# A single process-wide AsyncClient cannot safely be shared across event loops:
# httpx/anyio primitives are bound to the loop that first uses them, and
# thread-pool workers each run their own loop. Keying the pool by loop keeps
# connection reuse without "Event loop is closed" / "Future attached to a
# different loop" failures under concurrency.
# --------------------------------------------------------------------------- #
_CLIENTS: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, httpx.AsyncClient]]" = weakref.WeakKeyDictionary()
_CLIENT_LOCK = threading.Lock()


def get_http_client(proxy: str | None = None) -> httpx.AsyncClient:
    loop = asyncio.get_running_loop()
    proxy_key = proxy or ""
    with _CLIENT_LOCK:
        per_loop = _CLIENTS.get(loop)
        if per_loop is None:
            per_loop = {}
            _CLIENTS[loop] = per_loop
        client = per_loop.get(proxy_key)
        if client is None or client.is_closed:
            try:
                from src.core.profiles import resolve_profile
                keepalive = resolve_profile().httpx_keepalive
                max_conn = max(20, keepalive * 4)
            except Exception:
                keepalive = 25
                max_conn = 100
            import os
            connect_t = float(os.getenv("LYRICA_HTTP_CONNECT_TIMEOUT", "10.0"))
            read_t = float(os.getenv("LYRICA_HTTP_READ_TIMEOUT", "20.0"))
            write_t = float(os.getenv("LYRICA_HTTP_WRITE_TIMEOUT", "10.0"))
            pool_t = float(os.getenv("LYRICA_HTTP_POOL_TIMEOUT", "5.0"))
            kwargs: dict = {
                "timeout": httpx.Timeout(connect=connect_t, read=read_t, write=write_t, pool=pool_t),
                "limits": httpx.Limits(max_connections=max_conn, max_keepalive_connections=keepalive, keepalive_expiry=30.0),
                "headers": {
                    "User-Agent": (
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/124.0.0.0 Safari/537.36"
                    ),
                    "Accept-Language": "en-US,en;q=0.9",
                },
                "follow_redirects": True,
            }
            if proxy:
                kwargs["proxy"] = proxy
            client = httpx.AsyncClient(**kwargs)
            per_loop[proxy_key] = client
        return client


def close_loop_http_client(loop: asyncio.AbstractEventLoop) -> None:
    """Close and remove all cached AsyncClients (direct + proxied) bound to *loop*."""
    with _CLIENT_LOCK:
        per_loop = _CLIENTS.pop(loop, None)
    if per_loop:
        for client in per_loop.values():
            if not client.is_closed:
                try:
                    loop.run_until_complete(client.aclose())
                except Exception:
                    pass


def build_result(
    source: str,
    artist: str,
    title: str,
    lyrics: str | None = None,
    timed_lyrics: list | None = None,
    has_timestamps: bool = False,
    **extra,
) -> dict:
    """
    Canonical response shape for every fetcher.
    Centralising this prevents subtle key-name differences from
    breaking the validator / sentiment analyser downstream.
    """
    result: dict = {
        "source": source,
        "artist": artist,
        "title": title,
        "lyrics": lyrics,
        "hasTimestamps": has_timestamps,
        "timestamp": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S"),
    }
    if timed_lyrics:
        result["timed_lyrics"] = timed_lyrics
        result["hasTimestamps"] = True
    result.update(extra)
    return result


# --------------------------------------------------------------------------- #
# Shared LRC parser — used by LRCLIB, NetEase, Megalobiz, Musixmatch, SimpMusic
# --------------------------------------------------------------------------- #
# Matches one timestamp tag: [mm:ss], [mm:ss.xxx], [mm:ss:xx], [hh:mm:ss.xxx]
_LRC_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_LRC_OFFSET_RE = re.compile(r"\[offset:\s*([+-]?\d+)\]", re.IGNORECASE)
_LRC_META_RE = re.compile(r"^\[(?:ar|ti|al|by|length|re|ve|offset):.*\]$", re.IGNORECASE)


def _tag_to_ms(minutes: str, seconds: str, fraction: str | None) -> int | None:
    try:
        mins = int(minutes)
        secs = int(seconds)
    except ValueError:
        return None
    if secs > 59:
        return None
    ms = mins * 60_000 + secs * 1_000
    if fraction:
        ms += int(fraction.ljust(3, "0")[:3])
    return ms


_MAX_LRC_CHARS = 512 * 1024


def parse_lrc(lrc_text: str, total_duration_ms: int | None = None) -> list:
    """Parse LRC-format timestamped lyrics into timed line dicts.

    Handles multiple timestamps on one line (``[00:10.00][01:20.00] chorus``),
    metadata tags, and ``[offset:...]``. Output is sorted by start time so the
    verifier's monotonicity check is meaningful.
    """
    if not lrc_text or len(lrc_text) > _MAX_LRC_CHARS:
        return []

    offset_match = _LRC_OFFSET_RE.search(lrc_text)
    offset_ms = int(offset_match.group(1)) if offset_match else 0

    parsed: list[dict] = []
    seen: set[tuple[int, str]] = set()

    for raw_line in lrc_text.splitlines():
        line = raw_line.strip()
        if not line or _LRC_META_RE.match(line):
            continue
        tags = list(_LRC_TAG_RE.finditer(line))
        if not tags:
            continue
        text = _LRC_TAG_RE.sub("", line).strip()
        if not text:
            continue
        for tag in tags:
            start_ms = _tag_to_ms(tag.group(1), tag.group(2), tag.group(3))
            if start_ms is None:
                continue
            start_ms = max(0, start_ms + offset_ms)
            key = (start_ms, text)
            if key in seen:
                continue
            seen.add(key)
            parsed.append({"text": text, "start_time": start_ms, "end_time": None})

    parsed.sort(key=lambda entry: entry["start_time"])

    # Fill end_times from the next line's start (never a zero-length span).
    for i, entry in enumerate(parsed):
        if i + 1 < len(parsed) and parsed[i + 1]["start_time"] > entry["start_time"]:
            entry["end_time"] = parsed[i + 1]["start_time"]
        elif total_duration_ms and total_duration_ms > entry["start_time"]:
            entry["end_time"] = total_duration_ms
        else:
            entry["end_time"] = entry["start_time"] + 4000
        entry["id"] = f"lrc_{i}"

    return parsed


# --------------------------------------------------------------------------- #
# Base class
# --------------------------------------------------------------------------- #
# Sync tiers, richest first. One-letter codes are used in docs / capabilities.
TIER_CODES = {"syllable": "S", "word": "W", "line": "L", "plain": "P"}
_TIER_ORDER = ("syllable", "word", "line", "plain")


def fetcher_tiers(fetcher) -> tuple:
    """Native tiers a fetcher declares (best first). Unknown -> plain only."""
    declared = getattr(fetcher, "tiers", None)
    if not declared:
        return ("plain",)
    return tuple(t for t in _TIER_ORDER if t in declared)


def tier_code(fetcher) -> str:
    """e.g. ``"WLP"`` for a word-capable source, ``"P"`` for plain-only."""
    return "".join(TIER_CODES[t] for t in fetcher_tiers(fetcher))


class ProviderError(Exception):
    """Base exception for upstream provider transport or protocol failures."""


class ProviderTimeout(ProviderError):
    """Upstream request timed out."""


class ProviderConnectError(ProviderError):
    """DNS, TCP, TLS, or network transport error."""


class ProviderHTTPError(ProviderError):
    """Unexpected HTTP error status from an upstream provider."""

    def __init__(self, status: int, message: str = "") -> None:
        self.status = int(status)
        super().__init__(message or f"HTTP {self.status}")


class ProviderRateLimited(ProviderHTTPError):
    """HTTP 429 Too Many Requests from an upstream provider."""

    def __init__(self, retry_after: float | None = None, message: str = "") -> None:
        self.retry_after = retry_after
        super().__init__(429, message or "HTTP 429 rate limited")


class ProviderAuthError(ProviderHTTPError):
    """HTTP 401/403 authentication or authorization failure."""


class ProviderBadResponse(ProviderError):
    """Unparseable or schema-broken response from an upstream provider."""


_HTML_DOC_RE = re.compile(
    r"^\s*(?:<!doctype\s+html\b|<html\b|<head\b|<body\b|<!--.*?-->\s*<(?:!doctype|html)\b)",
    re.IGNORECASE | re.DOTALL,
)
_HTML_TAGS_RE = re.compile(
    r"<\s*/?\s*(?:html|head|body|script|style|title|meta|link|div|span|form|iframe|noscript)\b[^>]*>",
    re.IGNORECASE,
)


def looks_like_html_garbage(text: str) -> bool:
    """Return True if *text* looks like an HTML error/challenge page instead of lyrics."""
    if not text or not isinstance(text, str):
        return False
    sample = text.lstrip()[:4096]
    if _HTML_DOC_RE.match(sample):
        return True
    if len(_HTML_TAGS_RE.findall(sample)) >= 3:
        return True
    return False


def _parse_timeout_env(env_key: str) -> float | None:
    raw = os.getenv(env_key)
    if not raw:
        return None
    try:
        val = float(raw.strip())
        if val > 0:
            return val
    except ValueError:
        pass
    return None


def _parse_retry_after(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(1.0, float(value.strip()))
    except ValueError:
        return None


class BaseFetcher:
    """
    Abstract base fetcher.

    Subclasses implement `fetch(artist, song, timestamps)` and should:
      - Declare ``tiers``: the sync tiers they can natively return, best first
        (any of "syllable", "word", "line", "plain").
      - Use ``http_get`` / ``http_post`` (backed by ``get_http_client()``).
      - Return ``None`` ONLY for a clean "song not found".
      - Let ``ProviderError`` subclasses propagate for transport/HTTP failures.
    """

    source_name: str = "unknown"
    tiers: tuple = ("plain",)
    not_found_is_404: bool = False
    cost_per_fetch: int = 1
    canary: tuple[str, str] | None = ("Coldplay", "Yellow")
    regions: tuple[str, ...] = ()
    scripts: tuple[str, ...] = ()

    def _pick_proxy(self) -> str | None:
        try:
            from src.core.proxy_policy import proxy_url_for, should_use_proxy
            if not should_use_proxy(self.source_name):
                return None
            from src.proxy_manager import get_proxy_manager
            mgr = get_proxy_manager()
            return mgr.get_next() or proxy_url_for(self.source_name)
        except Exception:
            return None

    def _configured_timeout_seconds(self) -> float:
        """Resolve per-provider read timeout seconds.

        Precedence:
          1. ``LYRICA_PROVIDER_<NAME>_TIMEOUT``
          2. ``LYRICA_PROVIDER_TIMEOUT``
          3. ``LYRICA_HTTP_READ_TIMEOUT``
          4. default ``10.0`` seconds
        """
        env_name = re.sub(r"[^A-Z0-9]", "_", self.source_name.upper())
        for key in (
            f"LYRICA_PROVIDER_{env_name}_TIMEOUT",
            "LYRICA_PROVIDER_TIMEOUT",
            "LYRICA_HTTP_READ_TIMEOUT",
        ):
            val = _parse_timeout_env(key)
            if val is not None:
                return max(0.1, val)
        return 10.0

    def _configured_timeout(self) -> httpx.Timeout:
        read_t = self._configured_timeout_seconds()
        connect_t = min(_parse_timeout_env("LYRICA_HTTP_CONNECT_TIMEOUT") or 5.0, read_t)
        write_t = min(_parse_timeout_env("LYRICA_HTTP_WRITE_TIMEOUT") or 5.0, read_t)
        pool_t = min(_parse_timeout_env("LYRICA_HTTP_POOL_TIMEOUT") or 3.0, read_t)
        return httpx.Timeout(connect=connect_t, read=read_t, write=write_t, pool=pool_t)

    def _adaptive_timeout(self) -> httpx.Timeout | None:
        """Compute per-provider adaptive timeout from recent p99 latency (>= 20 samples)."""
        try:
            from src.core.providers import get_provider_state
            st = get_provider_state(self.source_name)
            if st is not None and len(st.latencies) >= 20:
                base_read = self._configured_timeout_seconds()
                lats = sorted(st.latencies)
                p99 = lats[min(len(lats) - 1, int(len(lats) * 0.99))]
                floor_t = min(1.5, base_read)
                read_t = max(floor_t, min(base_read, p99 * 1.5))
                return httpx.Timeout(
                    connect=min(10.0, read_t),
                    read=read_t,
                    write=min(10.0, read_t),
                    pool=min(5.0, read_t),
                )
        except Exception:
            pass
        return None

    async def _http_request(
        self,
        method: str,
        url: str,
        *,
        allow_404: bool | None = None,
        use_proxy: bool = True,
        **kwargs,
    ) -> httpx.Response:
        if "timeout" not in kwargs:
            kwargs["timeout"] = self._adaptive_timeout() or self._configured_timeout()
        proxy = self._pick_proxy() if use_proxy else None
        attempts = 2 if proxy else 1
        last_exc: Exception | None = None

        for attempt in range(attempts):
            if attempt > 0:
                proxy = self._pick_proxy()
            client = get_http_client(proxy=proxy)
            try:
                resp = await client.request(method, url, **kwargs)
                if proxy:
                    from src.proxy_manager import get_proxy_manager
                    if resp.status_code in (407, 502, 503):
                        get_proxy_manager().mark_failure(proxy)
                        last_exc = ProviderHTTPError(resp.status_code, f"proxy returned HTTP {resp.status_code}")
                        if attempt + 1 < attempts:
                            continue
                    else:
                        get_proxy_manager().mark_success(proxy)
                break
            except httpx.TimeoutException as exc:
                if proxy:
                    from src.proxy_manager import get_proxy_manager
                    get_proxy_manager().mark_failure(proxy)
                last_exc = ProviderTimeout(str(exc))
            except (httpx.ConnectError, httpx.NetworkError, httpx.TransportError) as exc:
                if proxy:
                    from src.proxy_manager import get_proxy_manager
                    get_proxy_manager().mark_failure(proxy)
                last_exc = ProviderConnectError(str(exc))
            except httpx.HTTPError as exc:
                raise ProviderError(str(exc)) from exc
        else:
            assert last_exc is not None
            raise last_exc

        status = resp.status_code
        if status == 404 and (self.not_found_is_404 if allow_404 is None else allow_404):
            return resp
        if status == 429:
            ra = _parse_retry_after(resp.headers.get("Retry-After"))
            raise ProviderRateLimited(retry_after=ra)
        if status in (401, 403):
            raise ProviderAuthError(status)
        if status >= 400:
            raise ProviderHTTPError(status)
        return resp

    async def http_get(self, url: str, **kwargs) -> httpx.Response:
        return await self._http_request("GET", url, **kwargs)

    async def http_post(self, url: str, **kwargs) -> httpx.Response:
        return await self._http_request("POST", url, **kwargs)

    def fetch(self, artist: str, song: str, timestamps: bool = False):
        """Override in subclass. May be sync or async."""
        raise NotImplementedError

    async def fetch_outcome(
        self,
        artist: str,
        song: str,
        timestamps: bool = False,
        **kwargs,
    ) -> ProviderOutcome:
        """Wrap ``fetch(...)`` into a canonical :class:`ProviderOutcome`.

        Clean ``None`` becomes ``not_found``; valid ``dict`` becomes ``found``;
        HTML garbage, malformed non-dict results, timeouts, network errors, and
        all ``ProviderError`` failures become ``error``.
        """
        try:
            res = self.fetch(artist, song, timestamps, **kwargs)
            if inspect.isawaitable(res):
                res = await res
        except ProviderError as exc:
            return ProviderOutcome.failed(exc)
        except httpx.TimeoutException as exc:
            return ProviderOutcome.failed(ProviderTimeout(str(exc)))
        except (httpx.ConnectError, httpx.NetworkError, httpx.TransportError) as exc:
            return ProviderOutcome.failed(ProviderConnectError(str(exc)))
        except httpx.HTTPError as exc:
            return ProviderOutcome.failed(ProviderError(str(exc)))
        except Exception as exc:
            return ProviderOutcome.failed(ProviderError(str(exc)))

        if res is None:
            return ProviderOutcome.not_found()
        if not isinstance(res, dict):
            return ProviderOutcome.failed(
                ProviderBadResponse(f"{self.source_name} returned unexpected type {type(res).__name__}")
            )
        lyrics = res.get("lyrics")
        if isinstance(lyrics, str) and looks_like_html_garbage(lyrics):
            return ProviderOutcome.failed(
                ProviderBadResponse(f"{self.source_name} returned HTML garbage instead of lyrics")
            )
        return ProviderOutcome.found(res)

    async def fetch_by_id(
        self,
        track_id: str,
        artist: str = "",
        song: str = "",
        timestamps: bool = False,
        **kwargs,
    ):
        """Optional direct-by-ID lookup used by the provider routing index."""
        return None
