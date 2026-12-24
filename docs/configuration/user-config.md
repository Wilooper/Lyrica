# User Configuration (`.lyrica.config`)

`.lyrica.config` is an optional INI file for user-facing defaults and `[providers]` tuning. Environment variables always override values in `.lyrica.config`.

Copy the template to get started:

```bash
cp .lyrica.config.example .lyrica.config
```

## Schema (`config_version = 2`)

```ini
[general]
config_version = 2
# profile = balanced

[lyrics]
default_tier = line
allow_lower_tier = true
include_metadata = false

[providers]
hold_seconds = 86400
hold_404_seconds = 3600
max_hold_seconds = 604800
max_strikes = 5
window_size = 10
probe_interval_seconds = 5
fast_max_parallel = 2
# Per-provider overrides:
# hold_seconds.lrclib = 3600
# weight.lrclib = 1.2
```

## Sections

### `[general]`

| Key | Values | Notes |
|-----|--------|-------|
| `config_version` | `2` | Checked at startup and by `python -m src.cli check` |
| `profile` | `low` \| `balanced` \| `high` | Optional; overridden by `LYRICA_PROFILE` env var |

### `[lyrics]`

Applied to `/v2/lyrics` requests when `config=true` (or omitted per endpoint defaults).

| Key | Default | Description |
|-----|---------|-------------|
| `default_tier` | `line` | One of `plain`, `line`, `word`, `syllable` |
| `allow_lower_tier` | `true` | Return a lower tier when the requested tier is unavailable while upgrading in background |
| `include_metadata` | `false` | Include track metadata by default |

### `[providers]`

Controls the health state machine, canary probes, hedged fast mode, and SWRR weights in `src/core/providers.py`.

| Key | Default | Description |
|-----|---------|-------------|
| `hold_seconds` | `86400` (24h) | Hold duration after repeated probe failures (10/10) |
| `hold_404_seconds` | `3600` (1h) | Hold duration after repeated 404 endpoint-gone failures |
| `max_hold_seconds` | `604800` (7d) | Backoff cap for repeated holds |
| `max_strikes` | `5` | Consecutive failed probe cycles before disabling a provider |
| `window_size` | `10` | Sliding health window size |
| `probe_interval_seconds` | `5` | Interval between background canary probes for `suspect` providers |
| `fast_max_parallel` | `2` | Max parallel providers in hedged `fast=true` mode |
| `hold_seconds.<name>` | *(unset)* | Per-provider hold duration override (unknown names trigger a startup warning) |
| `weight.<name>` | *(unset)* | Per-provider SWRR weight multiplier (e.g. `weight.lrclib = 1.2`) |

## Validating & Reloading

Validate your file from the CLI:

```bash
python -m src.cli check
```

Reload `.lyrica.config` without restarting the server (admin auth required):

```bash
curl -X POST -H "Authorization: Bearer $ADMIN_KEY" http://localhost:7860/config/reload
curl -H "Authorization: Bearer $ADMIN_KEY" http://localhost:7860/config/status
```
