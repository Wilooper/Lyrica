"""Provider choke point, health state machine, and SWRR load balancer.

Every provider call goes through :func:`rank`, :func:`try_acquire`, :func:`slot`,
and :func:`record_outcome` so a single slow, broken, or rate-limited provider
cannot degrade the rest of the system.
"""

from __future__ import annotations

import asyncio
import os
import re
import threading
import time
import weakref
from collections import deque
from typing import Any, Optional

from src.core.provider_store import (
    acquire_probe_lock,
    load_all_disk,
    load_provider_state_redis,
    redis_refund_token,
    redis_try_acquire_bucket,
    release_probe_lock,
    save_all_disk,
    save_provider_state_redis,
    swrr_next_redis,
)
from src.logger import get_logger

logger = get_logger("providers")

# Conservative local safety defaults (requests/min), NOT asserted upstream limits.
# Override any provider via LYRICA_PROVIDER_<NAME>_RPM (uppercase name).
_DEFAULT_RPM = {
    "genius": 15,
    "lrclib": 15,
    "lrcmux": 15,
    "apple_music": 20,
    "kugou": 15,
    "melon": 15,
    "better_lyrics": 15,
    "lrc_red": 15,
    "qqmusic": 15,
    "kuwo": 15,
    "petitlyrics": 15,
    "vibe": 15,
    "genie": 15,
    "lyricsovh": 15,
    "unison": 15,
    "ytmusic": 15,
}

_SAFETY_FACTOR = 0.85
_DEFAULT_CONCURRENCY = max(1, int(os.getenv("LYRICA_PROVIDER_CONCURRENCY", "8")))

_DISABLED_ENV = {
    name.strip().lower()
    for name in os.getenv("LYRICA_DISABLED_PROVIDERS", "").split(",")
    if name.strip()
}

_SECRET_RE = re.compile(
    r"(?i)\b(access_?token|api_?key|auth(?:orization)?|password|secret|token|key)"
    r"\b(\s*[=:]\s*)[^\s&,;\"']+"
)
_BEARER_RE = re.compile(r"(?i)\b(bearer\s+)[A-Za-z0-9._~+/=-]+")
_URL_AUTH_RE = re.compile(r"(?i)(https?|socks5h?|rediss?)://[^@\s]*@")


def redact(value) -> str:
    """Remove credential-looking substrings before logging or exposing errors."""
    text = str(value or "")
    text = _BEARER_RE.sub(r"\1<redacted>", text)
    text = _URL_AUTH_RE.sub(r"\1://****@", text)
    return _SECRET_RE.sub(r"\1\2<redacted>", text)


_RPM_ATTR = {
    "genius": "genius_rpm",
    "lrclib": "lrclib_rpm",
    "ytmusic": "youtube_rpm",
    "lrcmux": "lrcmux_rpm",
    "apple_music": "apple_music_rpm",
}


def _cfg():
    try:
        from src.user_config import get_user_config
        return get_user_config()
    except Exception:
        return None


def _cfg_int(env_name: str, cfg_attr: str, default: int) -> int:
    raw = os.getenv(env_name)
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    cfg = _cfg()
    if cfg is not None and hasattr(cfg, cfg_attr):
        try:
            return max(1, int(getattr(cfg, cfg_attr)))
        except (TypeError, ValueError):
            pass
    return default


def _configured_rpm(name: str) -> int:
    env_key = f"LYRICA_PROVIDER_{name.upper()}_RPM"
    raw = os.getenv(env_key)
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    cfg = _cfg()
    attr = _RPM_ATTR.get(name)
    if cfg is not None and attr:
        try:
            return max(1, int(getattr(cfg, attr, _DEFAULT_RPM.get(name, 15))))
        except (TypeError, ValueError):
            pass
    return _DEFAULT_RPM.get(name, 15)


def _configured_hold_seconds(name: str) -> int:
    env_key = f"LYRICA_PROVIDER_{name.upper()}_HOLD_SECONDS"
    raw = os.getenv(env_key)
    if raw:
        try:
            return max(1, int(raw))
        except ValueError:
            pass
    cfg = _cfg()
    if cfg is not None:
        per = getattr(cfg, "provider_hold_seconds", {}) or {}
        if name in per:
            return max(1, int(per[name]))
    return _cfg_int("LYRICA_HOLD_SECONDS", "hold_seconds", 86400)


def _configured_weight(name: str) -> float:
    env_key = f"LYRICA_PROVIDER_{name.upper()}_WEIGHT"
    raw = os.getenv(env_key)
    if raw:
        try:
            return max(0.05, float(raw))
        except ValueError:
            pass
    cfg = _cfg()
    if cfg is not None:
        weights = getattr(cfg, "provider_weights", {}) or {}
        if name in weights:
            return max(0.05, float(weights[name]))
    return 1.0


class _ProviderState:
    __slots__ = (
        "name",
        "lock",
        "configured_rpm",
        "effective_rpm",
        "capacity",
        "tokens",
        "refill",
        "updated",
        "state",
        "since",
        "hold_until",
        "hold_seconds",
        "strikes",
        "disabled_reason",
        "last_error",
        "last_ok_at",
        "ewma_latency",
        "inflight",
        "concurrency",
        "window",
        "health_window",
        "gone_minutes",
        "gone_count",
        "cooldown_until",
        "aimd_ok_counter",
        "recovery_ok_counter",
        "slow_start_remaining",
        "probe_inflight",
        "suspect_probing",
        "successes",
        "errors",
        "not_found",
        "rejected",
        "latencies",
        "last_latency",
        "last_redis_sync",
    )

    def __init__(self, name: str) -> None:
        self.name = name
        self.lock = threading.RLock()
        self.configured_rpm = _configured_rpm(name)
        self.effective_rpm = self.configured_rpm
        self.capacity = max(1.0, self.effective_rpm * _SAFETY_FACTOR)
        self.tokens = self.capacity
        self.refill = self.capacity / 60.0
        now = time.time()
        self.updated = now
        self.state = "disabled" if name in _DISABLED_ENV else "healthy"
        self.since = now
        self.hold_until = 0.0
        self.hold_seconds = _configured_hold_seconds(name)
        self.strikes = 0
        self.disabled_reason = "disabled via LYRICA_DISABLED_PROVIDERS" if name in _DISABLED_ENV else ""
        self.last_error = ""
        self.last_ok_at = 0.0
        self.ewma_latency = 0.0
        self.inflight = 0
        try:
            self.concurrency = max(1, int(os.getenv(f"LYRICA_PROVIDER_{name.upper()}_CONCURRENCY", _DEFAULT_CONCURRENCY)))
        except ValueError:
            self.concurrency = _DEFAULT_CONCURRENCY

        win_size = _cfg_int("LYRICA_WINDOW_SIZE", "window_size", 10)
        self.window: deque[str] = deque(maxlen=win_size)
        self.health_window: deque[str] = deque(maxlen=20)
        self.gone_minutes: set[int] = set()
        self.gone_count = 0
        self.cooldown_until = 0.0
        self.aimd_ok_counter = 0
        self.recovery_ok_counter = 0
        self.slow_start_remaining = 0
        self.probe_inflight = False
        self.suspect_probing = False

        self.successes = 0
        self.errors = 0
        self.not_found = 0
        self.rejected = 0
        self.latencies: deque[float] = deque(maxlen=128)
        self.last_latency = 0.0
        self.last_redis_sync = 0.0

    def _recompute_bucket_locked(self) -> None:
        self.capacity = max(1.0, self.effective_rpm * _SAFETY_FACTOR)
        self.refill = self.capacity / 60.0
        self.tokens = min(self.tokens, self.capacity)

    def _refill_locked(self, now: float) -> None:
        elapsed = max(0.0, now - self.updated)
        if elapsed:
            self.tokens = min(self.capacity, self.tokens + elapsed * self.refill)
            self.updated = now

    def _latency_percentiles_locked(self) -> tuple[float, float]:
        lats = sorted(self.latencies)
        n = len(lats)
        if not n:
            return 0.0, 0.0
        return lats[n // 2], lats[min(n - 1, int(n * 0.95))]

    def _to_store_dict_locked(self) -> dict[str, Any]:
        p50, p95 = self._latency_percentiles_locked()
        return {
            "state": self.state,
            "since": round(self.since, 3),
            "hold_until": round(self.hold_until, 3),
            "hold_seconds": self.hold_seconds,
            "strikes": self.strikes,
            "disabled_reason": self.disabled_reason,
            "last_error": self.last_error,
            "last_ok_at": round(self.last_ok_at, 3),
            "ewma_latency": round(self.ewma_latency, 4),
            "p50": round(p50, 4),
            "p95": round(p95, 4),
            "inflight": self.inflight,
        }

    def _limits_dict_locked(self) -> dict[str, Any]:
        return {
            "configured_rpm": self.configured_rpm,
            "effective_rpm": self.effective_rpm,
            "tokens": round(self.tokens, 3),
            "updated_at": round(self.updated, 3),
            "cooldown_until": round(self.cooldown_until, 3),
        }

    def _apply_persisted_locked(self, data: dict[str, Any]) -> None:
        s = data.get("state") or {}
        if not isinstance(s, dict) or not s:
            return
        st = s.get("state")
        if st in ("healthy", "degraded", "suspect", "held", "probing", "disabled"):
            if self.name in _DISABLED_ENV:
                self.state = "disabled"
            else:
                self.state = st
        for fld, conv in (
            ("since", float),
            ("hold_until", float),
            ("hold_seconds", int),
            ("strikes", int),
            ("last_ok_at", float),
            ("ewma_latency", float),
        ):
            val = s.get(fld)
            if val not in (None, ""):
                try:
                    setattr(self, fld, conv(val))
                except (TypeError, ValueError):
                    pass
        if s.get("disabled_reason"):
            self.disabled_reason = str(s["disabled_reason"])
        if s.get("last_error"):
            self.last_error = str(s["last_error"])

    def _persist_locked(self) -> None:
        state_copy = self._to_store_dict_locked()
        win_copy = list(self.health_window)
        limits_copy = self._limits_dict_locked()
        self.last_redis_sync = time.time()
        if _in_event_loop():
            save_fn = save_provider_state_redis
            threading.Thread(
                target=save_fn,
                args=(self.name, state_copy, win_copy, limits_copy),
                name=f"redis-persist-{self.name}",
                daemon=True,
            ).start()
        else:
            save_provider_state_redis(self.name, state_copy, win_copy, limits_copy)

    def _sync_from_redis_if_stale_locked(self, now: float) -> None:
        if now - self.last_redis_sync < 1.5:
            return
        self.last_redis_sync = now
        remote = load_provider_state_redis(self.name)
        if remote:
            self._apply_persisted_locked(remote)

    def try_acquire(self, cost: int = 1, *, allow_probing: bool = False) -> tuple[bool, str]:
        now = time.time()
        transitioned = False
        with self.lock:
            self._sync_from_redis_if_stale_locked(now)
            if self.name in _DISABLED_ENV or self.state == "disabled":
                return False, "disabled"
            if self.state == "held":
                if now < self.hold_until:
                    return False, "held"
                self._transition_locked("probing", now, "hold expired")
                self._persist_locked()
                transitioned = True
            if self.state == "suspect":
                if not self.suspect_probing:
                    _trigger_suspect_probes(self.name)
                return False, "suspect"
            if self.state == "probing" and not allow_probing:
                if not self.probe_inflight:
                    _trigger_hold_probe(self.name)
                if transitioned:
                    _schedule_disk_flush()
                return False, "probing"
            if now < self.cooldown_until:
                if transitioned:
                    _schedule_disk_flush()
                return False, "rate_limited"
        if transitioned:
            _schedule_disk_flush()

        shared = redis_try_acquire_bucket(self.name, self.capacity, cost=cost)
        if shared is not None:
            allowed, rem = shared
            with self.lock:
                self.tokens = rem
            return (True, "ok") if allowed else (False, "quota_exhausted")

        with self.lock:
            self._refill_locked(now)
            if self.tokens < cost:
                return False, "quota_exhausted"
            self.tokens -= cost
            return True, "ok"

    def refund(self, cost: int = 1) -> None:
        with self.lock:
            self.tokens = min(self.capacity, self.tokens + cost)
        redis_refund_token(self.name, self.capacity, cost=cost)

    def _transition_locked(self, new_state: str, now: float, reason: str = "") -> None:
        old = self.state
        if old == new_state:
            return
        self.state = new_state
        self.since = now
        if new_state == "held":
            logger.warning("Provider %s HELD for %ds (%s)", self.name, int(max(0, self.hold_until - now)), reason or self.last_error)
        elif new_state == "healthy" and old in ("held", "probing", "suspect", "degraded"):
            logger.info("Provider %s RECOVERED -> healthy (from %s)", self.name, old)
        elif new_state == "disabled":
            self.disabled_reason = reason or self.last_error or "max_strikes exceeded"
            logger.error(
                "Provider %s DISABLED (reason=%s, strikes=%d, last_error=%s)",
                self.name,
                self.disabled_reason,
                self.strikes,
                self.last_error,
            )

    def record_outcome(
        self,
        outcome: str,
        latency: float = 0.0,
        *,
        status: Optional[int] = None,
        retry_after: Optional[float] = None,
        error: str = "",
        not_found: bool = False,
        from_probe: bool = False,
    ) -> None:
        now = time.time()
        should_flush = False
        should_spawn_suspect = False
        should_spawn_gone_probe = False
        max_strikes = _cfg_int("LYRICA_MAX_STRIKES", "max_strikes", 5)
        max_hold = _cfg_int("LYRICA_MAX_HOLD_SECONDS", "max_hold_seconds", 604800)
        hold_404 = _cfg_int("LYRICA_HOLD_404_SECONDS", "hold_404_seconds", 3600)

        with self.lock:
            if latency > 0:
                self.last_latency = latency
                self.latencies.append(latency)
                self.ewma_latency = latency if self.ewma_latency == 0.0 else (0.3 * latency + 0.7 * self.ewma_latency)

            if outcome == "ok":
                self.successes += 1
                if not_found:
                    self.not_found += 1
                self.last_ok_at = now
                self.gone_count = 0
                self.gone_minutes.clear()
                self.window.append("ok")
                self.health_window.append("ok")

                # AIMD recovery for effective_rpm
                if self.effective_rpm < self.configured_rpm:
                    self.aimd_ok_counter += 1
                    if self.aimd_ok_counter >= 20:
                        self.aimd_ok_counter = 0
                        self.effective_rpm = min(self.configured_rpm, self.effective_rpm + 1)
                        self._recompute_bucket_locked()

                if self.slow_start_remaining > 0:
                    self.slow_start_remaining -= 1

                if self.state in ("probing", "suspect"):
                    self.probe_inflight = False
                    self.suspect_probing = False
                    self.window.clear()
                    self.health_window.clear()
                    self.hold_seconds = _configured_hold_seconds(self.name)
                    self.recovery_ok_counter = 0
                    cfg = _cfg()
                    if cfg is not None and getattr(cfg, "slow_start", False):
                        self.slow_start_remaining = 50
                    self._transition_locked("healthy", now)
                elif self.state == "degraded":
                    if "fail" not in self.window:
                        self._transition_locked("healthy", now)
                elif self.state == "healthy" and self.strikes > 0:
                    self.recovery_ok_counter += 1
                    if self.recovery_ok_counter >= 20:
                        self.strikes = 0
                        self.recovery_ok_counter = 0

                self._persist_locked()
                should_flush = True
            elif outcome == "limited":
                delay = retry_after if (retry_after and retry_after > 0) else 60.0
                self.cooldown_until = max(self.cooldown_until, now + delay)
                self.effective_rpm = max(1, self.effective_rpm // 2)
                self.aimd_ok_counter = 0
                self._recompute_bucket_locked()
                self.last_error = f"rate_limited (429, cooldown {int(delay)}s)"
                self._persist_locked()
                should_flush = True
            elif outcome == "gone":
                self.errors += 1
                self.gone_count += 1
                self.gone_minutes.add(int(now // 60))
                self.last_error = redact(error or f"HTTP {status or 404}")[:200]
                old_state = self.state
                if self.state == "probing" and from_probe:
                    self._handle_probe_failure_locked(now, max_strikes, max_hold, hold_override=hold_404, reason="404 gone")
                elif self.gone_count >= 5 and len(self.gone_minutes) >= 2 and self.state in ("healthy", "degraded"):
                    should_spawn_gone_probe = True
                if self.state != old_state:
                    should_flush = True
                self._persist_locked()
            else:
                # "fail" or "auth"
                self.errors += 1
                if outcome == "auth":
                    logger.error("Provider %s credential invalid (HTTP %s)", self.name, status or 401)
                self.last_error = redact(error or (f"HTTP {status}" if status else "transport failure"))[:200]
                self.window.append("fail")
                self.health_window.append("fail")
                old_state = self.state

                if self.state == "probing" and from_probe:
                    self._handle_probe_failure_locked(now, max_strikes, max_hold, reason=self.last_error)
                elif self.state in ("healthy", "degraded"):
                    degrade_threshold = max(2, _cfg_int("LYRICA_DEGRADE_THRESHOLD", "degrade_threshold", 3))
                    fail_count = sum(1 for x in self.window if x == "fail")
                    if self.window.maxlen is not None and len(self.window) >= self.window.maxlen and all(x == "fail" for x in self.window):
                        self._transition_locked("suspect", now, self.last_error)
                        should_spawn_suspect = True
                    elif self.state == "healthy" and fail_count >= degrade_threshold:
                        self._transition_locked("degraded", now, self.last_error)

                if self.state != old_state:
                    should_flush = True
                self._persist_locked()

        if should_flush:
            _schedule_disk_flush()
        if should_spawn_gone_probe:
            _trigger_gone_probe(self.name, hold_404)
        if should_spawn_suspect:
            _trigger_suspect_probes(self.name)

    def _handle_probe_failure_locked(
        self,
        now: float,
        max_strikes: int,
        max_hold: int,
        *,
        hold_override: int | None = None,
        reason: str = "",
    ) -> None:
        self.probe_inflight = False
        self.strikes += 1
        if self.strikes >= max_strikes:
            self._transition_locked("disabled", now, reason or self.last_error)
            return
        dur = hold_override if hold_override is not None else self.hold_seconds
        self.hold_seconds = min(max_hold, self.hold_seconds * 2)
        self.hold_until = now + dur
        self._transition_locked("held", now, reason or self.last_error)

    # Backwards-compatible wrappers
    def record_success(self, latency: float, *, not_found: bool = False) -> None:
        self.record_outcome("ok", latency, not_found=not_found)

    def record_failure(self, error: str = "") -> None:
        self.record_outcome("fail", error=error)

    def record_rejected(self, reason: str) -> None:
        with self.lock:
            self.rejected += 1
            self.last_error = f"rejected: {reason}"[:200]
        # Wrong-song rejection still proves the provider responded cleanly.
        self.record_outcome("ok", 0.0, not_found=False)

    def record_aborted(self, *, from_probe: bool = False) -> None:
        if from_probe:
            with self.lock:
                self.probe_inflight = False

    def health_factor_locked(self) -> float:
        if not self.health_window:
            return 1.0
        fails = sum(1 for x in self.health_window if x == "fail")
        rate = fails / len(self.health_window)
        return max(0.01, (1.0 - rate) ** 2)

    def headroom_factor_locked(self, now: float) -> float:
        self._refill_locked(now)
        if self.tokens < 1.0:
            return 0.0
        ratio = self.tokens / max(1.0, self.capacity)
        if ratio >= 0.5:
            return 1.0
        if ratio <= 0.1:
            return 0.05
        # Linear from 0.05 at 10% to 1.0 at 50%
        return 0.05 + (ratio - 0.1) * (0.95 / 0.4)

    def snapshot(self) -> dict:
        now = time.time()
        with self.lock:
            self._refill_locked(now)
            p50, p95 = self._latency_percentiles_locked()
            return {
                "state": self.state,
                "disabled": self.state == "disabled",
                "hold_until": round(self.hold_until, 1) if self.hold_until else 0,
                "strikes": self.strikes,
                "effective_rpm": self.effective_rpm,
                "rpm_capacity": round(self.capacity, 1),
                "tokens": round(self.tokens, 2),
                "headroom": round(self.headroom_factor_locked(now), 3),
                "weight": round(_configured_weight(self.name) * self.health_factor_locked() * self.headroom_factor_locked(now), 3),
                "window": list(self.window),
                "successes": self.successes,
                "errors": self.errors,
                "not_found": self.not_found,
                "rejected": self.rejected,
                "p50_ms": round(p50 * 1000, 1),
                "p95_ms": round(p95 * 1000, 1),
                "last_error": self.last_error,
            }


_STATES: dict[str, _ProviderState] = {}
_STATES_LOCK = threading.Lock()
_SWRR_LOCAL: dict[str, dict[str, float]] = {}
_SWRR_LOCK = threading.Lock()
_DISK_LOADED = False
_DISK_FLUSH_LOCK = threading.Lock()

_SEMAPHORES: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Semaphore]]" = (
    weakref.WeakKeyDictionary()
)
_SEM_LOCK = threading.Lock()


def _in_event_loop() -> bool:
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def _schedule_disk_flush() -> None:
    if not _DISK_FLUSH_LOCK.acquire(blocking=False):
        return
    try:
        with _STATES_LOCK:
            payload = {}
            for name, st in _STATES.items():
                with st.lock:
                    payload[name] = {"state": st._to_store_dict_locked(), "limits": st._limits_dict_locked()}
    except Exception:
        _DISK_FLUSH_LOCK.release()
        raise

    if _in_event_loop():
        save_fn = save_all_disk

        def _bg_flush() -> None:
            try:
                save_fn(payload)
            finally:
                _DISK_FLUSH_LOCK.release()

        threading.Thread(target=_bg_flush, name="provider-disk-flush", daemon=True).start()
    else:
        try:
            save_all_disk(payload)
        finally:
            _DISK_FLUSH_LOCK.release()


def _ensure_disk_loaded() -> None:
    global _DISK_LOADED
    if _DISK_LOADED:
        return
    _DISK_LOADED = True
    saved = load_all_disk()
    suspect_names: list[str] = []
    for name, data in saved.items():
        if not isinstance(data, dict):
            continue
        # Never clobber an active in-memory state machine with a stale disk snapshot.
        with _STATES_LOCK:
            if name in _STATES:
                continue
        st = get_state(name)
        with st.lock:
            st._apply_persisted_locked(data)
            if st.state == "suspect":
                suspect_names.append(name)
    for name in suspect_names:
        _trigger_suspect_probes(name)


def get_state(name: str) -> _ProviderState:
    state = _STATES.get(name)
    if state is None:
        with _STATES_LOCK:
            state = _STATES.get(name)
            if state is None:
                state = _ProviderState(name)
                _STATES[name] = state
    return state


def try_acquire(name: str, cost: int = 1, *, allow_probing: bool = False) -> tuple[bool, str]:
    _ensure_disk_loaded()
    return get_state(name).try_acquire(cost=cost, allow_probing=allow_probing)


def refund_token(name: str, cost: int = 1) -> None:
    get_state(name).refund(cost=cost)


def available(name: str) -> bool:
    _ensure_disk_loaded()
    st = get_state(name)
    now = time.time()
    with st.lock:
        if st.state in ("disabled", "suspect", "probing"):
            return False
        if st.state == "held" and now < st.hold_until:
            return False
        if now < st.cooldown_until:
            return False
        st._refill_locked(now)
        return st.tokens >= 1.0


def get_provider_state(name: str) -> _ProviderState:
    return get_state(name)


def rank(
    tier: str,
    candidates: list[str] | tuple[str, ...],
    *,
    tie_breaker: dict[str, int] | None = None,
    index_priors: dict[str, float] | None = None,
    script_multipliers: dict[str, float] | None = None,
) -> list[str]:
    """Return eligible providers ordered by Smooth Weighted Round-Robin + health/headroom/latency."""
    _ensure_disk_loaded()
    now = time.time()
    states = [get_state(name) for name in candidates]

    # Compute global concurrency ratio & peer median p50
    total_inflight = 0
    total_conc = 0
    p50_values: list[float] = []
    for st in states:
        with st.lock:
            total_inflight += st.inflight
            total_conc += st.concurrency
            p50, _ = st._latency_percentiles_locked()
            if p50 > 0:
                p50_values.append(p50)

    peak = (total_inflight / max(1, total_conc)) >= 0.7
    median_p50 = sorted(p50_values)[len(p50_values) // 2] if p50_values else 0.0

    weights: dict[str, float] = {}
    transitioned_any = False
    for st in states:
        with st.lock:
            st._sync_from_redis_if_stale_locked(now)
            if st.state in ("disabled", "suspect"):
                continue
            if st.state == "held":
                if now < st.hold_until:
                    continue
                st._transition_locked("probing", now, "hold expired")
                st._persist_locked()
                transitioned_any = True
            if st.state == "probing":
                if not st.probe_inflight:
                    _trigger_hold_probe(st.name)
                continue
            if now < st.cooldown_until:
                continue
            if st.inflight >= st.concurrency:
                continue
            headroom = st.headroom_factor_locked(now)
            if headroom <= 0.0:
                continue

            base = _configured_weight(st.name)
            health = st.health_factor_locked()
            p50, _ = st._latency_percentiles_locked()
            if median_p50 > 0 and p50 > 0:
                lat_factor = max(0.25, min(1.0, median_p50 / p50))
            else:
                lat_factor = 1.0
            if peak:
                lat_factor = lat_factor ** 2
            slow_factor = 1.0
            if st.slow_start_remaining > 0:
                slow_factor = max(0.1, 1.0 - (st.slow_start_remaining / 50.0) * 0.9)

            prior = 1.0
            if index_priors and st.name in index_priors:
                prior = max(0.5, min(1.5, float(index_priors[st.name])))
            s_mult = float(script_multipliers.get(st.name, 1.0)) if script_multipliers else 1.0
            w = base * prior * s_mult * health * headroom * lat_factor * slow_factor
            if w > 0:
                weights[st.name] = w

    if transitioned_any:
        _schedule_disk_flush()

    if not weights:
        return []

    chosen = swrr_next_redis(tier, weights)
    if chosen is None:
        with _SWRR_LOCK:
            cur = _SWRR_LOCAL.setdefault(tier, {})
            total = sum(weights.values())
            best_name = None
            best_val = -1e18
            for name, w in weights.items():
                cur[name] = cur.get(name, 0.0) + w
                if cur[name] > best_val:
                    best_val = cur[name]
                    best_name = name
            if best_name is not None:
                cur[best_name] -= total
            chosen = best_name

    rest = sorted(
        (n for n in weights if n != chosen),
        key=lambda n: (-weights[n], (tie_breaker or {}).get(n, 999)),
    )
    return ([chosen] if chosen in weights else []) + rest


# ── Background canary probes ─────────────────────────────────────────────────

def _run_canary_once(name: str) -> bool:
    """Execute one real canary fetch for *name*. Returns True if healthy."""
    from src.sources import ALL_FETCHERS
    from src.sources.base_fetcher import ProviderError
    from src.lyrics_core import run_async

    fetcher = ALL_FETCHERS.get(name)
    if fetcher is None:
        return False
    canary = getattr(fetcher, "canary", None) or ("Coldplay", "Yellow")
    artist, song = canary
    t0 = time.perf_counter()
    try:
        res = run_async(fetcher.fetch(artist, song, False), timeout=15)
        dt = time.perf_counter() - t0
        if res is None:
            # Canary is a known-good song: "not found" counts as fail for probes
            return False
        get_state(name).record_outcome("ok", dt, from_probe=True)
        return True
    except ProviderError:
        return False
    except Exception:
        return False


def _trigger_suspect_probes(name: str) -> None:
    st = get_state(name)
    with st.lock:
        if st.suspect_probing or st.state != "suspect":
            return
        st.suspect_probing = True

    def _worker() -> None:
        interval = _cfg_int("LYRICA_PROBE_INTERVAL_SECONDS", "probe_interval_seconds", 5)
        win_size = _cfg_int("LYRICA_WINDOW_SIZE", "window_size", 10)
        hold_secs = _configured_hold_seconds(name)
        try:
            if not acquire_probe_lock(name):
                return
            try:
                for _ in range(win_size):
                    if get_state(name).state != "suspect":
                        return
                    if _run_canary_once(name):
                        return
                    time.sleep(interval)
                # 10 of 10 probes failed -> held
                now = time.time()
                transitioned = False
                with st.lock:
                    if st.state == "suspect":
                        st.hold_until = now + hold_secs
                        st._transition_locked("held", now, st.last_error or "suspect probes failed")
                        st._persist_locked()
                        transitioned = True
                if transitioned:
                    _schedule_disk_flush()
            finally:
                release_probe_lock(name)
        finally:
            with st.lock:
                st.suspect_probing = False

    threading.Thread(target=_worker, name=f"probe-suspect-{name}", daemon=True).start()


def _trigger_gone_probe(name: str, hold_404: int) -> None:
    st = get_state(name)
    with st.lock:
        if st.probe_inflight:
            return
        st.probe_inflight = True

    def _worker() -> None:
        try:
            if not acquire_probe_lock(name):
                return
            try:
                if _run_canary_once(name):
                    return
                now = time.time()
                with st.lock:
                    st.hold_until = now + hold_404
                    st._transition_locked("held", now, "404 gone canary failed")
                    st._persist_locked()
                _schedule_disk_flush()
            finally:
                release_probe_lock(name)
        finally:
            with st.lock:
                st.probe_inflight = False

    threading.Thread(target=_worker, name=f"probe-gone-{name}", daemon=True).start()


def _trigger_hold_probe(name: str) -> None:
    st = get_state(name)
    with st.lock:
        if st.probe_inflight or st.state != "probing":
            return
        st.probe_inflight = True

    def _worker() -> None:
        try:
            if not acquire_probe_lock(name):
                return
            try:
                if not _run_canary_once(name):
                    st.record_outcome("fail", error="hold-expiry probe failed", from_probe=True)
            finally:
                release_probe_lock(name)
        finally:
            with st.lock:
                st.probe_inflight = False

    threading.Thread(target=_worker, name=f"probe-hold-{name}", daemon=True).start()


# ── Bulkhead slot ────────────────────────────────────────────────────────────

def _semaphore(name: str) -> asyncio.Semaphore:
    loop = asyncio.get_running_loop()
    with _SEM_LOCK:
        per_loop = _SEMAPHORES.get(loop)
        if per_loop is None:
            per_loop = {}
            _SEMAPHORES[loop] = per_loop
        sem = per_loop.get(name)
        if sem is None:
            sem = asyncio.Semaphore(get_state(name).concurrency)
            per_loop[name] = sem
        return sem


class _Slot:
    __slots__ = ("name", "sem")

    def __init__(self, name: str) -> None:
        self.name = name
        self.sem = None

    async def __aenter__(self):
        self.sem = _semaphore(self.name)
        await self.sem.acquire()
        st = get_state(self.name)
        with st.lock:
            st.inflight += 1
        return self

    async def __aexit__(self, exc_type, exc, tb):
        st = get_state(self.name)
        with st.lock:
            st.inflight = max(0, st.inflight - 1)
        if self.sem is not None:
            self.sem.release()


def slot(name: str) -> _Slot:
    """Async context manager bounding in-flight calls per provider/loop."""
    return _Slot(name)


def record_outcome(
    name: str,
    outcome: str,
    latency: float = 0.0,
    *,
    status: Optional[int] = None,
    retry_after: Optional[float] = None,
    error: str = "",
    not_found: bool = False,
) -> None:
    get_state(name).record_outcome(
        outcome,
        latency,
        status=status,
        retry_after=retry_after,
        error=error,
        not_found=not_found,
    )


def record_success(name: str, latency: float, *, not_found: bool = False) -> None:
    get_state(name).record_success(latency, not_found=not_found)


def record_failure(name: str, error: str = "") -> None:
    get_state(name).record_failure(error)


def record_rejected(name: str, reason: str) -> None:
    get_state(name).record_rejected(reason)


def record_aborted(name: str) -> None:
    get_state(name).record_aborted()


# ── Admin actions ────────────────────────────────────────────────────────────

def hold_provider(name: str, seconds: Optional[int] = None, reason: str = "admin hold") -> dict:
    st = get_state(name)
    now = time.time()
    dur = seconds if (seconds and seconds > 0) else _configured_hold_seconds(name)
    with st.lock:
        st.hold_until = now + dur
        st._transition_locked("held", now, reason)
        st._persist_locked()
    _schedule_disk_flush()
    return st.snapshot()


def release_provider(name: str) -> dict:
    st = get_state(name)
    now = time.time()
    with st.lock:
        st.hold_until = 0.0
        st.cooldown_until = 0.0
        st.strikes = 0
        st.window.clear()
        st.health_window.clear()
        st.disabled_reason = ""
        st._transition_locked("healthy", now, "admin release")
        st._persist_locked()
    _schedule_disk_flush()
    return st.snapshot()


def enable_provider(name: str) -> dict:
    return release_provider(name)


def disable_provider(name: str, reason: str = "admin disable") -> dict:
    st = get_state(name)
    now = time.time()
    with st.lock:
        st._transition_locked("disabled", now, reason)
        st._persist_locked()
    _schedule_disk_flush()
    return st.snapshot()


# ── Async wrappers (avoid blocking event loops on Redis/disk I/O) ───────────

async def atry_acquire(name: str, cost: int = 1, *, allow_probing: bool = False) -> tuple[bool, str]:
    return await asyncio.to_thread(try_acquire, name, cost, allow_probing=allow_probing)


async def arefund_token(name: str, cost: int = 1) -> None:
    await asyncio.to_thread(refund_token, name, cost)


async def aavailable(name: str) -> bool:
    return await asyncio.to_thread(available, name)


async def arank(
    tier: str,
    candidates: list[str] | tuple[str, ...],
    *,
    tie_breaker: dict[str, int] | None = None,
    index_priors: dict[str, float] | None = None,
    script_multipliers: dict[str, float] | None = None,
) -> list[str]:
    return await asyncio.to_thread(
        rank,
        tier,
        candidates,
        tie_breaker=tie_breaker,
        index_priors=index_priors,
        script_multipliers=script_multipliers,
    )


async def arecord_outcome(
    name: str,
    outcome: str,
    latency: float = 0.0,
    *,
    status: Optional[int] = None,
    retry_after: Optional[float] = None,
    error: str = "",
    not_found: bool = False,
) -> None:
    await asyncio.to_thread(
        record_outcome,
        name,
        outcome,
        latency,
        status=status,
        retry_after=retry_after,
        error=error,
        not_found=not_found,
    )


def snapshot() -> dict[str, dict]:
    _ensure_disk_loaded()
    return {name: state.snapshot() for name, state in sorted(_STATES.items())}


def reset() -> None:
    """Test helper: forget every provider state."""
    global _DISK_LOADED
    _DISK_LOADED = False
    with _STATES_LOCK:
        _STATES.clear()
    with _SWRR_LOCK:
        _SWRR_LOCAL.clear()
    with _SEM_LOCK:
        _SEMAPHORES.clear()
