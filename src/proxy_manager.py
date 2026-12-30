"""
src/proxy_manager.py

Thread-safe proxy pool with round-robin rotation.

Features:
  - Add/remove proxies at runtime (no restart needed)
  - Round-robin rotation across the proxy pool
  - Mark proxies as failed; auto-retry after cooldown
  - Credential masking — credentials never appear in logs or API responses
  - Optional persistence to the user config file

Supported proxy protocols: http://, https://, socks5://

Usage:
    manager = get_proxy_manager()
    proxy = manager.get_next()       # returns proxy URL string or None
    manager.add("http://host:port")
    manager.remove("http://host:port")
    manager.clear()
    manager.list_masked()            # safe for API responses
"""

import threading
import time
from urllib.parse import urlparse
from src.logger import get_logger

logger = get_logger("proxy_manager")

# How long to quarantine a failed proxy before retrying (seconds)
_FAILURE_COOLDOWN = 60
_MAX_COOLDOWN = 480
_MAX_PROXIES = 100


def _mask_url(url: str) -> str:
    """
    Return proxy URL with credentials replaced by ****:****
    e.g. http://user:pass@host:port → http://****:****@host:port
    """
    try:
        parsed = urlparse(url)
        if parsed.username or parsed.password:
            host = parsed.hostname or ""
            if ":" in host and not host.startswith("["):
                host = f"[{host}]"
            port_part = f":{parsed.port}" if parsed.port is not None else ""
            masked = parsed._replace(netloc=f"****:****@{host}{port_part}")
            return masked.geturl()
        return url
    except Exception:
        return "****"


def _validate_proxy(url: str) -> bool:
    """Basic validation that the URL looks like a proxy."""
    try:
        parsed = urlparse(url)
        if parsed.scheme not in ("http", "https", "socks5", "socks5h") or not parsed.hostname:
            return False
        if parsed.port is not None and not (1 <= parsed.port <= 65535):
            return False
        return True
    except Exception:
        return False


class _ProxyEntry:
    __slots__ = ("url", "masked", "fail_count", "failed_at")

    def __init__(self, url: str):
        self.url       = url
        self.masked    = _mask_url(url)
        self.fail_count = 0
        self.failed_at  = 0.0  # epoch seconds of last failure

    def _cooldown(self) -> float:
        return min(_MAX_COOLDOWN, _FAILURE_COOLDOWN * (2 ** max(0, self.fail_count - 1)))

    def is_available(self) -> bool:
        if self.fail_count == 0:
            return True
        if time.time() - self.failed_at > self._cooldown():
            # Cooldown expired — give it another chance
            self.fail_count = 0
            return True
        return False

    def mark_failure(self):
        self.fail_count += 1
        self.failed_at = time.time()
        logger.warning(f"Proxy marked as failed: {self.masked} (failures={self.fail_count}, cooldown={int(self._cooldown())}s)")

    def mark_success(self):
        if self.fail_count > 0:
            self.fail_count = 0
            self.failed_at = 0.0


class ProxyManager:
    """
    Round-robin proxy pool.

    Thread-safe via threading.Lock (used in sync Flask context) and also safe
    from async coroutines since we never block.
    """

    def __init__(self):
        self._proxies: list[_ProxyEntry] = []
        self._index   = 0
        self._lock    = threading.Lock()

    # ── Public API ────────────────────────────────────────────────────────────

    def add(self, url: str) -> bool:
        """
        Add a proxy to the pool.

        Returns True if added, False if invalid or already present.
        Credentials are never logged.
        """
        url = url.strip()
        if not _validate_proxy(url):
            logger.warning("Rejected invalid proxy URL (scheme must be http/https/socks5)")
            return False

        with self._lock:
            if len(self._proxies) >= _MAX_PROXIES:
                logger.warning("Proxy pool at capacity (%d); rejecting new proxy", _MAX_PROXIES)
                return False
            existing_urls = {e.url for e in self._proxies}
            if url in existing_urls:
                logger.info(f"Proxy already in pool: {_mask_url(url)}")
                return False
            self._proxies.append(_ProxyEntry(url))
            logger.info(f"Proxy added: {_mask_url(url)} (pool size={len(self._proxies)})")
            return True

    def remove(self, url: str) -> bool:
        """
        Remove a proxy from the pool by URL.

        Returns True if removed, False if not found.
        """
        url = url.strip()
        with self._lock:
            before = len(self._proxies)
            self._proxies = [e for e in self._proxies if e.url != url]
            removed = len(self._proxies) < before
            if removed:
                logger.info(f"Proxy removed: {_mask_url(url)} (pool size={len(self._proxies)})")
            return removed

    def clear(self) -> int:
        """Remove all proxies. Returns the number removed."""
        with self._lock:
            count = len(self._proxies)
            self._proxies.clear()
            self._index = 0
            logger.info(f"Proxy pool cleared ({count} proxies removed)")
            return count

    def get_next(self) -> str | None:
        """
        Get the next available proxy URL (round-robin).

        Returns None if the pool is empty or all proxies are in cooldown.
        Never raises.
        """
        with self._lock:
            if not self._proxies:
                return None

            # Try all proxies in round-robin order
            for _ in range(len(self._proxies)):
                entry = self._proxies[self._index % len(self._proxies)]
                self._index = (self._index + 1) % len(self._proxies)
                if entry.is_available():
                    return entry.url

            logger.warning("All proxies are in failure cooldown — proceeding without proxy")
            return None

    def mark_failure(self, url: str):
        """Mark a proxy as failed after a connection error."""
        with self._lock:
            for entry in self._proxies:
                if entry.url == url:
                    entry.mark_failure()
                    return

    def mark_success(self, url: str):
        """Reset failure count for a proxy after a successful response."""
        with self._lock:
            for entry in self._proxies:
                if entry.url == url:
                    entry.mark_success()
                    return

    def seed_from_env_and_config(self) -> int:
        """Populate the pool from PROXY_URL, PROXY_USER/HOST, and .lyrica.config [proxies]."""
        import os
        candidates: list[str] = []
        raw_env = os.getenv("PROXY_URL", "")
        if raw_env:
            candidates.extend(p.strip() for p in raw_env.split(",") if p.strip())
        try:
            from src.core.proxy_policy import _raw_proxy_url
            single = _raw_proxy_url()
            if single:
                candidates.append(single)
        except Exception:
            pass
        try:
            from src.user_config import get_user_config
            candidates.extend(get_user_config().proxies or [])
        except Exception:
            pass
        added = 0
        for item in candidates:
            if self.add(item):
                added += 1
        return added

    def list_masked(self) -> list[dict]:
        """
        Return a list of proxies with credentials masked — safe for API responses.
        """
        with self._lock:
            return [
                {
                    "proxy":      entry.masked,
                    "available":  entry.is_available(),
                    "fail_count": entry.fail_count,
                }
                for entry in self._proxies
            ]

    def list_full(self) -> list[dict]:
        """Return full proxy details (including credentials) for authenticated /admin."""
        with self._lock:
            return [
                {
                    "proxy":      entry.url,
                    "masked":     entry.masked,
                    "available":  entry.is_available(),
                    "fail_count": entry.fail_count,
                }
                for entry in self._proxies
            ]

    def size(self) -> int:
        """Return the number of proxies in the pool."""
        with self._lock:
            return len(self._proxies)


# ─────────────────────────────────────────────────────────────────────────────
# Singleton accessor
# ─────────────────────────────────────────────────────────────────────────────
_instance: ProxyManager | None = None
_lock = threading.Lock()


def get_proxy_manager() -> ProxyManager:
    """Get or create the global proxy manager singleton."""
    global _instance
    if _instance is None:
        with _lock:
            if _instance is None:
                mgr = ProxyManager()
                mgr.seed_from_env_and_config()
                _instance = mgr
    return _instance
