"""User configuration loader for optional .lyrica.config files."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
import configparser
import os
from threading import RLock


def _parse_bool(value: str | bool | None, default: bool = False) -> bool:
	if value is None:
		return default
	if isinstance(value, bool):
		return value
	return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int) -> int:
	if value is None or not value.strip():
		return default
	try:
		return int(value.strip())
	except ValueError:
		return default


def _parse_sequence(value: str | None) -> list[int]:
	if not value:
		return [1, 2, 3, 4, 5, 6, 7, 8]
	items: list[int] = []
	for part in value.split(","):
		part = part.strip()
		if not part:
			continue
		try:
			items.append(int(part))
		except ValueError:
			continue
	return items or [1, 2, 3, 4, 5, 6, 7, 8]


@dataclass
class UserConfig:
	config_path: str | None = None
	default_timestamps: bool = False
	default_mood: bool = False
	default_metadata: bool = False
	default_fast: bool = False
	default_translate: bool = False
	default_romanize: bool = False
	default_word: bool = False
	default_syllabus: bool = False
	default_language: str = "en"
	default_tier: str | None = None
	allow_lower_tier: bool | None = None
	include_metadata: bool | None = None
	default_sequence: list[int] = field(default_factory=lambda: [1, 2, 3, 4, 5, 6, 7, 8])
	reload_on_config_change: bool = False
	genius_rpm: int = 15
	lrclib_rpm: int = 15
	youtube_rpm: int = 15
	netease_rpm: int = 15
	megalobiz_rpm: int = 15
	musixmatch_rpm: int = 15
	lrcmux_rpm: int = 15
	apple_music_rpm: int = 20
	fast_timeout: int = 20
	request_timeout: int = 60
	cache_ttl: int | None = None
	cache_dir: str | None = None
	proxies: list[str] = field(default_factory=list)
	hold_seconds: int = 86400
	hold_404_seconds: int = 3600
	max_hold_seconds: int = 604800
	max_strikes: int = 5
	window_size: int = 10
	probe_interval_seconds: int = 5
	fast_max_parallel: int = 2
	slow_start: bool = False
	provider_hold_seconds: dict[str, int] = field(default_factory=dict)
	provider_weights: dict[str, float] = field(default_factory=dict)

	def to_dict(self) -> dict:
		from src.proxy_manager import _mask_url

		return {
			"config_path": None,
			"defaults": {
				"timestamps": self.default_timestamps,
				"mood": self.default_mood,
				"metadata": self.default_metadata,
				"fast": self.default_fast,
				"translate": self.default_translate,
				"romanize": self.default_romanize,
				"word": self.default_word,
				"syllabus": self.default_syllabus,
				"language": self.default_language,
				"default_tier": self.default_tier,
				"allow_lower_tier": self.allow_lower_tier,
				"include_metadata": self.include_metadata,
				"sequence": self.default_sequence,
			},
			"reload": {"reload_on_config_change": self.reload_on_config_change},
			"rate_limits": {
				"genius_rpm": self.genius_rpm,
				"lrclib_rpm": self.lrclib_rpm,
				"youtube_rpm": self.youtube_rpm,
				"netease_rpm": self.netease_rpm,
				"megalobiz_rpm": self.megalobiz_rpm,
				"musixmatch_rpm": self.musixmatch_rpm,
				"lrcmux_rpm": self.lrcmux_rpm,
				"apple_music_rpm": self.apple_music_rpm,
			},
			"proxies": {"items": [_mask_url(p) for p in self.proxies], "persist": False},
			"cache": {"ttl": self.cache_ttl, "dir": None},
			"server": {"fast_timeout": self.fast_timeout, "request_timeout": self.request_timeout},
			"providers": {
				"hold_seconds": self.hold_seconds,
				"hold_404_seconds": self.hold_404_seconds,
				"max_hold_seconds": self.max_hold_seconds,
				"max_strikes": self.max_strikes,
				"window_size": self.window_size,
				"probe_interval_seconds": self.probe_interval_seconds,
				"fast_max_parallel": self.fast_max_parallel,
				"slow_start": self.slow_start,
			},
		}


_LOCK = RLock()
_USER_CONFIG = UserConfig()


def _candidate_paths() -> list[Path]:
	paths: list[Path] = []
	env_path = os.getenv("LYRICA_CONFIG")
	if env_path:
		paths.append(Path(env_path).expanduser())
	paths.append(Path.cwd() / ".lyrica.config")
	paths.append(Path.home() / ".lyrica.config")
	return paths


def _load_from_path(path: Path) -> UserConfig:
	cfg = UserConfig(config_path=str(path))
	parser = configparser.ConfigParser(interpolation=None)
	parser.read(path, encoding="utf-8")

	if parser.has_section("defaults"):
		defaults = parser["defaults"]
		cfg.default_timestamps = _parse_bool(defaults.get("timestamps"), cfg.default_timestamps)
		cfg.default_mood = _parse_bool(defaults.get("mood"), cfg.default_mood)
		cfg.default_metadata = _parse_bool(defaults.get("metadata"), cfg.default_metadata)
		cfg.default_fast = _parse_bool(defaults.get("fast"), cfg.default_fast)
		cfg.default_translate = _parse_bool(defaults.get("translate"), cfg.default_translate)
		cfg.default_romanize = _parse_bool(defaults.get("romanize"), cfg.default_romanize)
		cfg.default_word = _parse_bool(defaults.get("word"), cfg.default_word)
		cfg.default_syllabus = _parse_bool(defaults.get("syllabus"), cfg.default_syllabus)
		cfg.default_language = (defaults.get("language") or cfg.default_language).strip().lower()
		cfg.default_sequence = _parse_sequence(defaults.get("sequence"))
		if defaults.get("default_tier") is not None:
			tier_val = (defaults.get("default_tier") or "").strip().lower()
			cfg.default_tier = tier_val or None
		if defaults.get("allow_lower_tier") is not None:
			cfg.allow_lower_tier = _parse_bool(defaults.get("allow_lower_tier"), True)
		if defaults.get("include_metadata") is not None:
			cfg.include_metadata = _parse_bool(defaults.get("include_metadata"), cfg.default_metadata)

	if parser.has_section("lyrics"):
		lyrics_sec = parser["lyrics"]
		if lyrics_sec.get("default_tier") is not None:
			tier_val = (lyrics_sec.get("default_tier") or "").strip().lower()
			cfg.default_tier = tier_val or None
		if lyrics_sec.get("allow_lower_tier") is not None:
			cfg.allow_lower_tier = _parse_bool(lyrics_sec.get("allow_lower_tier"), True)
		if lyrics_sec.get("include_metadata") is not None:
			cfg.include_metadata = _parse_bool(lyrics_sec.get("include_metadata"), cfg.default_metadata)

	if parser.has_section("reload"):
		cfg.reload_on_config_change = _parse_bool(parser["reload"].get("reload_on_config_change"), False)

	if parser.has_section("rate_limits"):
		rate_limits = parser["rate_limits"]
		cfg.genius_rpm = _parse_int(rate_limits.get("genius_rpm"), cfg.genius_rpm)
		cfg.lrclib_rpm = _parse_int(rate_limits.get("lrclib_rpm"), cfg.lrclib_rpm)
		cfg.youtube_rpm = _parse_int(rate_limits.get("youtube_rpm"), cfg.youtube_rpm)
		cfg.netease_rpm = _parse_int(rate_limits.get("netease_rpm"), cfg.netease_rpm)
		cfg.megalobiz_rpm = _parse_int(rate_limits.get("megalobiz_rpm"), cfg.megalobiz_rpm)
		cfg.musixmatch_rpm = _parse_int(rate_limits.get("musixmatch_rpm"), cfg.musixmatch_rpm)
		cfg.lrcmux_rpm = _parse_int(rate_limits.get("lrcmux_rpm"), cfg.lrcmux_rpm)
		cfg.apple_music_rpm = _parse_int(rate_limits.get("apple_music_rpm"), cfg.apple_music_rpm)

	if parser.has_section("cache"):
		cache = parser["cache"]
		ttl = cache.get("ttl")
		cfg.cache_ttl = _parse_int(ttl, 86400) if ttl is not None else None
		cfg.cache_dir = cache.get("dir") or None

	if parser.has_section("server"):
		server = parser["server"]
		cfg.fast_timeout = _parse_int(server.get("fast_timeout"), cfg.fast_timeout)
		cfg.request_timeout = _parse_int(server.get("request_timeout"), cfg.request_timeout)

	if parser.has_section("proxies"):
		cfg.proxies = [value for key, value in parser["proxies"].items() if key.startswith("proxy_") and value.strip()]

	if parser.has_section("providers"):
		prov = parser["providers"]
		cfg.hold_seconds = max(1, _parse_int(prov.get("hold_seconds"), cfg.hold_seconds))
		cfg.hold_404_seconds = max(1, _parse_int(prov.get("hold_404_seconds"), cfg.hold_404_seconds))
		cfg.max_hold_seconds = max(cfg.hold_seconds, _parse_int(prov.get("max_hold_seconds"), cfg.max_hold_seconds))
		cfg.max_strikes = max(1, _parse_int(prov.get("max_strikes"), cfg.max_strikes))
		cfg.window_size = max(1, _parse_int(prov.get("window_size"), cfg.window_size))
		cfg.probe_interval_seconds = max(1, _parse_int(prov.get("probe_interval_seconds"), cfg.probe_interval_seconds))
		cfg.fast_max_parallel = max(1, _parse_int(prov.get("fast_max_parallel"), cfg.fast_max_parallel))
		cfg.slow_start = _parse_bool(prov.get("slow_start"), cfg.slow_start)
		for key, val in prov.items():
			if key.endswith("_hold_seconds") and key not in ("hold_seconds", "max_hold_seconds"):
				pname = key[: -len("_hold_seconds")].strip().lower()
				cfg.provider_hold_seconds[pname] = max(1, _parse_int(val, cfg.hold_seconds))
			elif key.endswith("_weight"):
				pname = key[: -len("_weight")].strip().lower()
				try:
					cfg.provider_weights[pname] = max(0.05, float(val))
				except (TypeError, ValueError):
					pass

	return cfg


def load_user_config() -> UserConfig:
	with _LOCK:
		global _USER_CONFIG
		for path in _candidate_paths():
			if path.is_file():
				_USER_CONFIG = _load_from_path(path)
				return _USER_CONFIG
		_USER_CONFIG = UserConfig()
		return _USER_CONFIG


def get_user_config() -> UserConfig:
	with _LOCK:
		return _USER_CONFIG


def reload_user_config() -> UserConfig:
	return load_user_config()
