"""Orchestrate source fetchers and return a canonical API response.

Sync-level fallback hierarchy (when pass_param=False):

  syllabus=true   → apple_music(syllable) → lrcmux+apple_music(word) → all sources(line)
  word=true       → lrcmux+apple_music(word) → all sources(line)
  timestamps=true → all sources (line-level)
  timestamps=false → all sources except apple_music (plain only)

Apple Music is the only source that does NOT provide plain (unsynced) lyrics,
so it is excluded when timestamps=False.

When pass_param=true (explicit &pass=true), the user's sequence is used as-is
with a single phase — no sync-level fallback.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import time

from src.core import providers
from src.core.tiers import detect_tier, requested_tier, tier_rank
from src.core.verifier import verdict_summary, verify_result
from src.logger import get_logger
from src.sources import ALL_FETCHERS
from src.sources.base_fetcher import (
	ProviderAuthError,
	ProviderError,
	ProviderHTTPError,
	ProviderRateLimited,
	fetcher_tiers,
)

logger = get_logger("fetch_controller")

# Provider preference order for the default fetch chain. Sources that are
# registered but not listed here are appended automatically, so a newly added
# fetcher is never silently skipped (the old hardcoded list drifted from
# ALL_FETCHERS every time a source was added).
_SOURCE_PRIORITY = [
	"lrclib", "unison", "lrcmux", "lrc_red", "genius", "ytmusic",
	"kugou", "melon", "better_lyrics", "qqmusic", "kuwo",
	"petitlyrics", "vibe", "genie", "lyricsovh", "apple_music",
]


def _build_source_order() -> list[str]:
	ordered = [name for name in _SOURCE_PRIORITY if name in ALL_FETCHERS]
	ordered += sorted(name for name in ALL_FETCHERS if name not in ordered)
	return ordered


_SOURCE_ORDER = _build_source_order()

# Numeric IDs are a public API contract (clients pass &sequence=2). Never
# renumber an existing entry; new sources get appended IDs automatically.
_SOURCE_BY_ID = {
	1: "genius",
	2: "lrclib",
	7: "lrcmux",
	8: "apple_music",
	9: "kugou",
	10: "melon",
	11: "better_lyrics",
	12: "lrc_red",
	14: "ytmusic",
	15: "qqmusic",
	16: "kuwo",
	17: "petitlyrics",
	18: "vibe",
	19: "lyricsovh",
	20: "genie",
	21: "unison",
}


def _append_missing_source_ids() -> None:
	_next = max(_SOURCE_BY_ID) + 1
	mapped = set(_SOURCE_BY_ID.values())
	for name in _SOURCE_ORDER:
		if name not in mapped:
			_SOURCE_BY_ID[_next] = name
			mapped.add(name)
			_next += 1


_append_missing_source_ids()

# Capability tables are DERIVED from each fetcher's declared ``tiers`` (see
# BaseFetcher), so adding a source never requires editing a list here. The
# ``*_PREFERRED`` tuples only fix the try-order among capable providers
# (richest/most reliable first); capable providers not named are appended.
_WORD_PREFERRED = ("lrcmux", "apple_music", "lrc_red", "lrclib", "unison", "better_lyrics")
_SYLLABLE_PREFERRED = ("apple_music",)


def _providers_with_tier(wanted: tuple[str, ...], preferred: tuple[str, ...]) -> tuple[str, ...]:
	capable = [
		name for name in _SOURCE_ORDER
		if name in ALL_FETCHERS and any(tier in fetcher_tiers(ALL_FETCHERS[name]) for tier in wanted)
	]
	ordered = [name for name in preferred if name in capable]
	return tuple(ordered + [name for name in capable if name not in ordered])


# Providers that can return word (or richer) / syllable sync. Used to restrict
# word and syllable requests.
_WORD_CAPABLE = _providers_with_tier(("word", "syllable"), _WORD_PREFERRED)
_SYLLABLE_CAPABLE = _providers_with_tier(("syllable",), _SYLLABLE_PREFERRED)
# Providers whose best output is plain text: a plain request tries these first
# so it does not spend a richer provider's quota on unsynced lyrics.
_PLAIN_ONLY = tuple(
	name for name in _SOURCE_ORDER if fetcher_tiers(ALL_FETCHERS[name]) == ("plain",)
)
_TIER_ORDER = ("syllable", "word", "line", "plain")


def _normalize_sequence(sequence) -> list[str]:
	if sequence is None:
		return [name for name in _SOURCE_ORDER if name in ALL_FETCHERS]

	if isinstance(sequence, str):
		parts = [part.strip() for part in sequence.split(",")]
	else:
		parts = list(sequence)

	normalized: list[str] = []
	for part in parts:
		if part in (None, ""):
			continue
		try:
			source_name = _SOURCE_BY_ID[int(part)]
		except (ValueError, KeyError, TypeError):
			source_name = str(part).strip().lower()
		if source_name in ALL_FETCHERS and source_name not in normalized:
			normalized.append(source_name)

	if not normalized:
		return [name for name in _SOURCE_ORDER if name in ALL_FETCHERS]
	return normalized


def _meta_init(meta: dict | None) -> dict:
	if meta is None:
		meta = {}
	meta.setdefault("accepted", [])
	meta.setdefault("rejected", [])
	meta.setdefault("errors", [])
	meta.setdefault("not_found", [])
	meta.setdefault("skipped", [])
	meta.setdefault("held", [])
	meta.setdefault("timed_out", [])
	meta.setdefault("attempts", 0)
	return meta


# Fetchers opt in to the requested duration by naming a ``duration_ms`` parameter.
# A bare ``**kwargs`` does not count, so existing fetchers never get a surprise.
_FETCHER_PARAMS: dict[type, frozenset] = {}
_OPTIONAL_PARAMS = ("duration_ms", "word_level", "syllabus")


def _fetcher_params(fetcher) -> frozenset:
	"""Optional keyword parameters (by name) that ``fetcher.fetch`` accepts."""
	if "fetch" in getattr(fetcher, "__dict__", ()):
		try:
			names = inspect.signature(fetcher.fetch).parameters
			return frozenset(name for name in _OPTIONAL_PARAMS if name in names)
		except (TypeError, ValueError):
			return frozenset()
	cls = type(fetcher)
	accepted = _FETCHER_PARAMS.get(cls)
	if accepted is None:
		try:
			names = inspect.signature(fetcher.fetch).parameters
			accepted = frozenset(name for name in _OPTIONAL_PARAMS if name in names)
		except (TypeError, ValueError):
			accepted = frozenset()
		_FETCHER_PARAMS[cls] = accepted
	return accepted


async def _try_fetcher(
	source_name: str,
	artist: str,
	song: str,
	timestamps: bool,
	word_level: bool = False,
	syllabus: bool = False,
	meta: dict | None = None,
	expected_duration_ms: int | None = None,
	*,
	identity_hash: str | None = None,
	track_id: str | None = None,
):
	fetcher = ALL_FETCHERS.get(source_name)
	if not fetcher:
		return None

	cost = max(1, int(getattr(fetcher, "cost_per_fetch", 1)))
	# Single choke point: quota, breaker, and bulkhead before any network I/O (off-loop for Redis).
	allowed, reason = await providers.atry_acquire(source_name, cost=cost)
	if not allowed:
		st = providers.get_state(source_name)
		if meta is not None:
			if reason in ("held", "disabled", "suspect"):
				meta["held"].append({"provider": source_name, "reason": reason, "breaker": st.state})
			else:
				meta["skipped"].append({"provider": source_name, "reason": reason, "breaker": st.state})
		logger.info(
			"Skipping %s for %r - %r: reason=%s breaker=%s tokens=%.2f",
			source_name, artist, song, reason, st.state, getattr(st, "tokens", -1.0),
		)
		return None

	if meta is not None:
		meta["attempts"] += 1

	started = time.perf_counter()
	started_network = False
	try:
		async with providers.slot(source_name):
			started_network = True
			accepted = _fetcher_params(fetcher)
			extra = {}
			if expected_duration_ms and "duration_ms" in accepted:
				extra["duration_ms"] = expected_duration_ms
			if "word_level" in accepted:
				extra["word_level"] = word_level
			if "syllabus" in accepted:
				extra["syllabus"] = syllabus
			result = None
			if track_id:
				try:
					by_id = fetcher.fetch_by_id(
						track_id,
						artist=artist,
						song=song,
						timestamps=timestamps,
						word_level=word_level,
						syllabus=syllabus,
					)
					result = await by_id if inspect.isawaitable(by_id) else by_id
				except (ProviderRateLimited, ProviderAuthError):
					raise
				except ProviderError:
					result = None
				if result is None and identity_hash:
					from src.core.provider_index import get_provider_index
					get_provider_index().mark_stale(identity_hash, source_name)
			if result is None:
				if hasattr(fetcher, "fetch_outcome"):
					po = await fetcher.fetch_outcome(artist, song, timestamps=timestamps, **extra)
					if po.status == "error":
						latency = time.perf_counter() - started
						error = providers.redact(f"{po.error_type or 'ProviderError'}: {po.error}")
						outcome_kind = "fail"
						if po.error_type == "ProviderRateLimited":
							outcome_kind = "limited"
						elif po.error_type == "ProviderAuthError":
							outcome_kind = "auth"
						providers.record_outcome(source_name, outcome_kind, latency, error=error)
						logger.warning("Provider %s failed for %r - %r: %s", source_name, artist, song, error)
						if meta is not None:
							meta["errors"].append({"provider": source_name, "error": error})
						return None
					result = po.data
				else:
					outcome = fetcher.fetch(artist, song, timestamps=timestamps, **extra)
					result = await outcome if inspect.isawaitable(outcome) else outcome
	except asyncio.CancelledError:
		providers.record_aborted(source_name)
		if not started_network:
			providers.refund_token(source_name, cost=cost)
		raise
	except ProviderRateLimited as e:
		latency = time.perf_counter() - started
		error = providers.redact(f"{type(e).__name__}: {e}")
		providers.record_outcome(source_name, "limited", latency, status=429, retry_after=e.retry_after, error=error)
		logger.warning("Provider %s rate-limited for %r - %r: %s", source_name, artist, song, error)
		if meta is not None:
			meta["errors"].append({"provider": source_name, "error": error})
		return None
	except ProviderAuthError as e:
		latency = time.perf_counter() - started
		error = providers.redact(f"{type(e).__name__}: {e}")
		providers.record_outcome(source_name, "auth", latency, status=e.status, error=error)
		logger.error("Provider %s auth error for %r - %r: %s", source_name, artist, song, error)
		if meta is not None:
			meta["errors"].append({"provider": source_name, "error": error})
		return None
	except ProviderHTTPError as e:
		latency = time.perf_counter() - started
		error = providers.redact(f"{type(e).__name__}: {e}")
		outcome_kind = "gone" if e.status == 404 else "fail"
		providers.record_outcome(source_name, outcome_kind, latency, status=e.status, error=error)
		logger.warning("Provider %s HTTP %s for %r - %r: %s", source_name, e.status, artist, song, error)
		if meta is not None:
			meta["errors"].append({"provider": source_name, "error": error})
		return None
	except (ProviderError, Exception) as e:
		latency = time.perf_counter() - started
		error = providers.redact(f"{type(e).__name__}: {e}")
		providers.record_outcome(source_name, "fail", latency, error=error)
		logger.warning("Provider %s failed for %r - %r: %s", source_name, artist, song, error)
		if meta is not None:
			meta["errors"].append({"provider": source_name, "error": error})
		return None

	latency = time.perf_counter() - started

	if result is None:
		providers.record_outcome(source_name, "ok", latency, not_found=True)
		logger.info(
			"Provider %s not_found for %r - %r in %.0fms (breaker=%s)",
			source_name, artist, song, latency * 1000, providers.get_state(source_name).state,
		)
		if identity_hash:
			from src.core.provider_index import get_provider_index
			get_provider_index().record(identity_hash, source_name, False, latency_ms=latency * 1000)
		if meta is not None:
			meta["not_found"].append(source_name)
		return None

	verdict = verify_result(artist, song, result, expected_duration_ms=expected_duration_ms)
	if not verdict.get("accepted"):
		providers.record_rejected(source_name, str(verdict.get("reason", "invalid")))
		# Do not negatively index a duration mismatch: the provider has the song (a different cut).
		if identity_hash and not verdict.get("duration_mismatch"):
			from src.core.provider_index import get_provider_index
			get_provider_index().record(identity_hash, source_name, False, latency_ms=latency * 1000)
		logger.warning(
			"Provider %s returned a wrong-song result for %r - %r (confidence %.2f): %s",
			source_name,
			artist,
			song,
			verdict.get("confidence", 0.0),
			verdict.get("reason", ""),
		)
		if meta is not None:
			meta["rejected"].append({
				"provider": source_name,
				**verdict_summary(verdict),
			})
		return None

	providers.record_outcome(source_name, "ok", latency)
	logger.info(
		"Provider %s ok for %r - %r in %.0fms (breaker=%s)",
		source_name, artist, song, latency * 1000, providers.get_state(source_name).state,
	)
	conf = verdict.get("confidence", 0.0)
	if identity_hash:
		from src.core.provider_index import get_provider_index
		dur_ms = result.get("duration_ms")
		if dur_ms is None and isinstance(result.get("duration"), (int, float)):
			d = float(result["duration"])
			dur_ms = int(d) if d > 10000 else int(d * 1000)
		get_provider_index().record(
			identity_hash,
			source_name,
			True,
			best_tier=detect_tier(result),
			confidence=conf,
			duration_ms=dur_ms,
			provider_track_id=str(result["song_id"]) if result.get("song_id") is not None else None,
			latency_ms=latency * 1000,
		)
	if meta is not None:
		meta["confidence"] = conf
		meta["accepted"].append({
			"provider": source_name,
			"confidence": conf,
			"latency_ms": round(latency * 1000, 1),
		})
	return result


def _is_timestamped_result(result: dict | None) -> bool:
	if not result:
		return False
	return bool(result.get("hasTimestamps") or result.get("timed_lyrics"))


def _is_word_synced_result(result: dict | None) -> bool:
	# Delegates to detect_tier so the controller and the tier resolver agree
	# (a line carrying ``"words": None`` is NOT word-synced).
	if not result:
		return False
	if result.get("sync_level") in ("word", "syllable"):
		return True
	return tier_rank(detect_tier(result)) >= tier_rank("word")


def _is_syllable_synced_result(result: dict | None) -> bool:
	if not result:
		return False
	if result.get("sync_level") == "syllable":
		return True
	return tier_rank(detect_tier(result)) >= tier_rank("syllable")


# ── Phase-based sync-level fallback ────────────────────────────────────────────

def _accept_check(word_level: bool, syllabus: bool, timestamps: bool):
	"""Return a predicate that checks whether a result matches the requested sync level."""
	if syllabus:
		return _is_syllable_synced_result
	if word_level:
		return _is_word_synced_result
	if timestamps:
		return _is_timestamped_result
	return lambda r: r is not None


def _tier_chain(requested: str) -> list[str]:
	"""Ordered sync tiers to try for a request of ``requested`` level.

	Low-tier requests try their own level first, then upgrade; high-tier
	requests try richest first, then fall back (word -> line -> plain).
	"""
	if requested == "plain":
		return ["plain", "line", "word"]
	if requested == "line":
		return ["line", "word", "plain"]
	if requested == "word":
		return ["word", "line", "plain"]
	return ["syllable", "word", "line", "plain"]


def _phase_spec(kind: str) -> dict:
	if kind == "syllable":
		return {"word_level": True, "syllabus": True, "accept": _is_syllable_synced_result, "timestamps": True}
	if kind == "word":
		return {"word_level": True, "syllabus": False, "accept": _is_word_synced_result, "timestamps": True}
	if kind == "line":
		return {"word_level": False, "syllabus": False, "accept": _is_timestamped_result, "timestamps": True}
	return {"word_level": False, "syllabus": False, "accept": (lambda r: r is not None), "timestamps": False}


def _promotion_allowed(sources: list[str]) -> bool:
	"""Whether scarce quota may be spent on a RICHER tier than requested.

	Every provider call costs one token regardless of tier, so under pressure
	(or when the bucket is nearly empty) promotions are refused, keeping tokens
	for requests that actually need the richer sync. Downgrades are always
	allowed - returning something beats returning nothing.
	"""
	reserve = max(1, int(os.getenv("LYRICA_PROMOTION_RESERVE", "5")))
	available = 0.0
	for name in sources:
		try:
			available += float(getattr(providers.get_state(name), "tokens", 0.0))
		except Exception:
			continue
	return available > reserve


def _attempted_providers(meta: dict) -> set[str]:
	"""Provider names that have already answered in this request."""
	names: set[str] = set()
	for key in ("accepted", "rejected", "errors", "not_found"):
		for entry in meta.get(key, []) or []:
			if isinstance(entry, dict) and entry.get("provider"):
				names.add(entry["provider"])
			elif isinstance(entry, str):
				names.add(entry)
	return names


def _build_sync_phases(
	source_names: list[str],
	word_level: bool,
	syllabus: bool,
	timestamps: bool,
	min_tier: str | None = None,
) -> list[dict]:
	"""Build ordered phase list for the sync-level fallback hierarchy.

	Each phase is a dict with:
		sources    — list of source names to try
		word_level — whether to request word-level timing
		syllabus   — whether to request syllable-level timing
		accept     — function(result) -> bool, checks if the result matches this phase
	"""
	phases: list[dict] = []
	requested = requested_tier(timestamps, word_level, syllabus)
	min_rank = tier_rank(min_tier) if min_tier else 0

	for kind in _tier_chain(requested):
		if min_tier and tier_rank(kind) < min_rank:
			continue
		spec = _phase_spec(kind)
		if kind == "syllable":
			srcs = [
				s for s in source_names
				if s in _SYLLABLE_CAPABLE or (s in ALL_FETCHERS and "syllable" in fetcher_tiers(ALL_FETCHERS[s]))
			]
		elif kind == "word":
			srcs = [
				s for s in source_names
				if s in _WORD_CAPABLE or (s in ALL_FETCHERS and any(t in fetcher_tiers(ALL_FETCHERS[s]) for t in ("word", "syllable")))
			]
		elif kind == "line":
			if min_tier and min_rank >= tier_rank("line"):
				srcs = [s for s in source_names if s in ALL_FETCHERS and fetcher_tiers(ALL_FETCHERS[s]) != ("plain",)]
			else:
				srcs = list(source_names)
		elif kind == "plain":
			# Plain-only providers first, then everyone else.
			srcs = [s for s in source_names if s in ALL_FETCHERS and fetcher_tiers(ALL_FETCHERS[s]) == ("plain",)]
			srcs += [s for s in source_names if s not in srcs]
		else:
			srcs = list(source_names)
		if not srcs:
			continue
		phases.append({
			"sources": srcs,
			"word_level": spec["word_level"],
			"syllabus": spec["syllabus"],
			"accept": spec["accept"],
			"timestamps": spec["timestamps"] or timestamps,
			"tier": kind,
		})
	return phases


async def _try_phase(
	phase: dict,
	artist: str,
	song: str,
	timestamps: bool,
	fast_mode: bool,
	fast_timeout: int,
	meta: dict | None = None,
	expected_duration_ms: int | None = None,
	*,
	identity_hash: str | None = None,
	index_priors: dict[str, float] | None = None,
	script_multipliers: dict[str, float] | None = None,
	deadline: float | None = None,
) -> dict | None:
	"""Try sources within a phase using SWRR ranking, response deadline, and hedging."""
	raw_sources = phase["sources"]
	wl = phase["word_level"]
	syl = phase["syllabus"]
	accept = phase["accept"]
	tier_name = phase.get("tier") or "line"

	if not raw_sources:
		return None

	tie = {name: i for i, name in enumerate(raw_sources)}
	sources = await providers.arank(
		tier_name,
		raw_sources,
		tie_breaker=tie,
		index_priors=index_priors,
		script_multipliers=script_multipliers,
	)
	if meta is not None:
		ranked_set = set(sources)
		now = time.time()
		for name in raw_sources:
			if name not in ranked_set:
				st = providers.get_state(name)
				if st.state in ("held", "disabled", "suspect"):
					meta["held"].append({"provider": name, "reason": st.state})
				elif now < getattr(st, "cooldown_until", 0.0):
					meta["skipped"].append({"provider": name, "reason": "rate_limited", "breaker": st.state})
				elif getattr(st, "tokens", 1.0) < 1.0:
					meta["skipped"].append({"provider": name, "reason": "quota_exhausted", "breaker": st.state})

	if not sources:
		return None

	loop = asyncio.get_running_loop()
	phase_deadline = deadline if deadline is not None else (loop.time() + float(fast_timeout))

	if len(sources) > 1:
		# Hedged requests — start top-ranked provider; if it hasn't answered
		# after hedge_delay (within quota via atry_acquire inside _try_fetcher),
		# launch a second provider up to fast_max_parallel.
		max_parallel = providers._cfg_int("LYRICA_FAST_MAX_PARALLEL", "fast_max_parallel", 2)
		min_hedge = 1.5 if fast_mode else 3.0
		best_fallback = None
		active: dict[asyncio.Task, str] = {}
		next_idx = 0

		def _start_next() -> None:
			nonlocal next_idx
			if next_idx >= len(sources):
				return
			pname = sources[next_idx]
			next_idx += 1
			t = asyncio.create_task(
				_try_fetcher(
					pname, artist, song, timestamps, wl, syl, meta,
					expected_duration_ms=expected_duration_ms,
					identity_hash=identity_hash,
				)
			)
			active[t] = pname

		try:
			if loop.time() < phase_deadline:
				_start_next()
			while active:
				remaining = max(0.0, phase_deadline - loop.time())
				if remaining <= 0:
					break
				# Hedge delay based on the currently running primary's p95
				if len(active) < max_parallel and next_idx < len(sources):
					first_name = next(iter(active.values()))
					st = providers.get_state(first_name)
					with st.lock:
						_, p95 = st._latency_percentiles_locked()
					wait_for = min(remaining, max(p95, min_hedge))
				else:
					wait_for = remaining

				done, _pending = await asyncio.wait(
					set(active.keys()), timeout=wait_for, return_when=asyncio.FIRST_COMPLETED
				)
				if not done:
					if len(active) < max_parallel and next_idx < len(sources) and loop.time() < phase_deadline:
						_start_next()
						continue
					break

				for task in done:
					active.pop(task, None)
					try:
						result = task.result()
					except asyncio.CancelledError:
						continue
					except Exception:
						continue
					if result and accept(result):
						return result
					if result and best_fallback is None:
						best_fallback = result
				if not active and next_idx < len(sources) and loop.time() < phase_deadline:
					_start_next()

			if active and meta is not None:
				meta["timed_out"].extend(active.values())
			return best_fallback
		finally:
			for task in list(active.keys()):
				if not task.done():
					task.cancel()

	# Single source in phase — still bound by overall response deadline.
	remaining = max(0.0, phase_deadline - loop.time())
	if remaining <= 0:
		if meta is not None:
			meta["timed_out"].append(sources[0])
		return None
	try:
		result = await asyncio.wait_for(
			_try_fetcher(
				sources[0], artist, song, timestamps, wl, syl, meta,
				expected_duration_ms=expected_duration_ms,
				identity_hash=identity_hash,
			),
			timeout=remaining,
		)
	except asyncio.TimeoutError:
		if meta is not None:
			meta["timed_out"].append(sources[0])
		return None
	if result and accept(result):
		return result
	return result


async def fetch_lyrics_controller(
	artist: str,
	song: str,
	timestamps: bool = False,
	pass_param: bool = False,
	sequence=None,
	fast_mode: bool = False,
	fast_timeout: int = 20,
	word_level: bool = False,
	syllabus: bool = False,
	meta: dict | None = None,
	expected_duration_ms: int | None = None,
	min_tier: str | None = None,
) -> dict:
	meta = _meta_init(meta)
	try:
		fast_timeout = max(1, min(int(fast_timeout or 20), 60))
	except (TypeError, ValueError):
		fast_timeout = 20

	source_names = _normalize_sequence(sequence)
	if not pass_param and sequence is None:
		source_names = [name for name in _SOURCE_ORDER if name in ALL_FETCHERS]

	# Apple Music does not provide plain lyrics — exclude when timestamps=False
	if not timestamps:
		source_names = [s for s in source_names if s != "apple_music"]

	# ── P6 routing index & P7 script weighting ─────────────────────────────
	from src.cache import make_lyrics_cache_key
	from src.core.provider_index import get_provider_index
	from src.core.script_detect import detect_scripts, script_multiplier

	identity_hash = make_lyrics_cache_key(artist, song)
	idx = get_provider_index()
	idx_rows = await idx.lookup_async(identity_hash)
	index_priors = await asyncio.to_thread(idx.get_priors)
	q_scripts = detect_scripts(f"{artist} {song}")
	script_mults = {
		name: script_multiplier(getattr(ALL_FETCHERS.get(name), "scripts", ()), q_scripts)
		for name in source_names
	}

	requested_name = requested_tier(timestamps, word_level, syllabus)
	requested_rank = tier_rank(requested_name)
	effective_min_rank = max(requested_rank, tier_rank(min_tier)) if min_tier else requested_rank
	attempted: set[str] = set()
	overall_fallback = None

	if idx_rows:
		routed = [
			pname
			for pname in source_names
			if pname in idx_rows
			and idx_rows[pname].get("has_song")
			and tier_rank(idx_rows[pname].get("best_tier") or "plain") >= effective_min_rank
		]
		if routed:
			ranked_routed = await providers.arank(
				requested_name,
				routed,
				index_priors=index_priors,
				script_multipliers=script_mults,
			)
			accept_req = _accept_check(word_level, syllabus, timestamps)
			for r_name in ranked_routed:
				attempted.add(r_name)
				row = idx_rows[r_name]
				res = await _try_fetcher(
					r_name,
					artist,
					song,
					timestamps,
					word_level,
					syllabus,
					meta,
					expected_duration_ms=expected_duration_ms,
					identity_hash=identity_hash,
					track_id=row.get("provider_track_id"),
				)
				if res and accept_req(res):
					meta["tier"] = detect_tier(res)
					meta["outcome"] = "success"
					meta["routed"] = True
					return {"status": "success", "data": res}
				if res and overall_fallback is None:
					overall_fallback = res

	neg_skip = (
		{p for p, row in idx_rows.items() if not row.get("has_song")}
		if (idx_rows and not pass_param)
		else set()
	)
	if neg_skip:
		meta["not_found"].extend(p for p in source_names if p in neg_skip)

	# ── Build phase list ────────────────────────────────────────────────────
	if pass_param:
		# User explicitly requested specific sources — single phase, no fallback
		phases = [{
			"sources": source_names,
			"word_level": word_level,
			"syllabus": syllabus,
			"accept": _accept_check(word_level, syllabus, timestamps),
		}]
	else:
		# Phase-based sync-level fallback
		phases = _build_sync_phases(source_names, word_level, syllabus, timestamps, min_tier=min_tier)

	# ── Try phases in order ─────────────────────────────────────────────────
	import os as _os
	try:
		_dl_secs = float(_os.getenv("LYRICA_RESPONSE_DEADLINE_SECONDS", str(fast_timeout)))
	except (TypeError, ValueError):
		_dl_secs = float(fast_timeout)
	_dl_secs = max(1.0, min(_dl_secs, 60.0))
	if fast_mode:
		_dl_secs = min(_dl_secs, float(fast_timeout))
	overall_deadline = asyncio.get_running_loop().time() + _dl_secs

	for phase in phases:
		if asyncio.get_running_loop().time() >= overall_deadline:
			break
		# Never re-query a provider already tried in this request or negatively indexed.
		phase = {**phase, "sources": [s for s in phase["sources"] if s not in attempted and s not in neg_skip]}
		if not phase["sources"]:
			continue
		# Refuse promotions (a richer tier than requested) when quota is scarce.
		if phase.get("tier") and tier_rank(phase["tier"]) > requested_rank and not _promotion_allowed(phase["sources"]):
			meta["skipped"].append({"provider": ",".join(phase["sources"]), "reason": "reserved_for_richer"})
			continue
		result = await _try_phase(
			phase, artist, song, phase.get("timestamps", timestamps), fast_mode, fast_timeout, meta,
			expected_duration_ms=expected_duration_ms,
			identity_hash=identity_hash,
			index_priors=index_priors,
			script_multipliers=script_mults,
			deadline=overall_deadline,
		)
		attempted |= _attempted_providers(meta)
		if result and phase["accept"](result):
			meta["tier"] = detect_tier(result)
			meta["outcome"] = "success"
			return {"status": "success", "data": result}
		if result and overall_fallback is None:
			overall_fallback = result

	if overall_fallback:
		meta["tier"] = detect_tier(overall_fallback)
		meta["outcome"] = "success"
		return {"status": "success", "data": overall_fallback}

	# Distinguish "nobody has this song" from "every provider broke", held/skipped
	# providers, or a wrong-song rejection. Only a clean absence (or strong multi-provider
	# not_found consensus) may be negative-cached.
	not_found_count = len(meta["not_found"])
	error_count = len(meta["errors"])
	if meta["skipped"] or meta["held"]:
		meta["outcome"] = "incomplete"
	elif not_found_count >= 4 and not_found_count > error_count:
		meta["outcome"] = "not_found"
	elif meta["timed_out"]:
		meta["outcome"] = "incomplete"
	elif meta["errors"]:
		meta["outcome"] = "error"
	elif meta["rejected"] or not meta["not_found"]:
		meta["outcome"] = "rejected" if meta["rejected"] else "error"
	else:
		meta["outcome"] = "not_found"
	return {
		"status": "error",
		"error": {
			"message": "No lyrics found",
			"details": "All enabled fetchers returned no result",
		},
	}
