# Provider Fallback, Verification & Resilience

Lyrica aggregates lyrics from unreliable, rate-limited third-party sources. This document explains how `src/fetch_controller.py`, `src/core/providers.py`, and `src/core/verifier.py` work together to return accurate lyrics fast while isolating failing providers.

---

## 1. Sync-Tier Fallback Hierarchy

Lyrics synchronization has four quality levels (`src/core/tiers.py`):

$$\text{plain} < \text{line} < \text{word} < \text{syllable}$$

When a client requests a higher tier (e.g. `tier=word`), Lyrica routes the request only to providers capable of that tier. If none can satisfy it:
- With `allow_lower=true` (the default), Lyrica gracefully returns the best lower tier available.
- With `allow_lower=false`, Lyrica returns `404 tier_unavailable`.

```mermaid
graph TD
    Req["Request: tier=syllable or word"] --> P1{"Syllable-Capable Providers<br/>(Apple Music)"}
    P1 -- Found --> R1["Return Syllable Sync"]
    P1 -- Miss --> P2{"Word-Capable Providers<br/>(Lrcmux, Apple Music, Better Lyrics, Unison, ...)"}
    P2 -- Found --> R2["Return Word Sync"]
    P2 -- Miss --> Lower{"allow_lower=true?"}
    Lower -- Yes --> R3["Return best lower tier (line / plain)"]
    Lower -- No --> Err["404 tier_unavailable"]
```

---

## 2. Execution Modes: Sequential, Fast, and Strict

| Mode | Query Flag | Behavior | Trade-off |
|---|---|---|---|
| **Sequential** | *(default)* | Queries providers one by one in `sequence` order; stops on first verified hit | Lowest upstream traffic |
| **Fast Hedged** | `fast=true` | Starts top-ranked provider; if it hasn't answered after `max(own_p95, 1.5s)`, hedges to the next up to `fast_max_parallel` (default 2) and refunds unused tokens on cancel | Low tail latency without blind fan-out |
| **Strict** | `pass=true` | Queries **only** the providers listed in `sequence` with no fallback | Predictable source, returns `404` if absent |

---

## 3. Confidence Verification (`src/core/verifier.py`)

A major pitfall in lyrics APIs is returning the **wrong song** (e.g. a cover, remix, or completely different track with a similar title). Before any provider response is served or cached, `src/core/verifier.py` scores it against:
- **Artist & title similarity** (using `rapidfuzz` / `difflib` and `split_artists` in `src/validator.py`).
- **Duration match** (when `duration` is supplied by the client, rejecting tracks whose length differs significantly).
- **Content sanity** (rejecting empty/instrumental placeholders or malformed LRC).

Rejected results are marked `outcome: "rejected"` (`404 no_match`) and are **never** written to the negative cache.

---

## 4. SWRR Load Balancing & Health State Machine (`src/core/providers.py`)

Each provider is managed by a shared **Smooth Weighted Round-Robin (SWRR)** load balancer and health state machine (persisted in Redis under `lyrica:prov:*` / `lyrica:lb:*` with atomic disk fallback in `cache_data/provider_state.json`):

1. **Dynamic Ranking (`providers.rank`)**: Ranks eligible providers (`healthy` or `degraded`, with available tokens and concurrency headroom) by `weight = base × health × headroom × latency` (squaring the latency penalty under high load).
2. **Health States**: `healthy → degraded → suspect → held → probing → healthy` (and `held → disabled` after `max_strikes` failed probe cycles).
   - Clean "not found" and `not_found_is_404=True` 404s count as `ok` (never penalized).
   - `429` triggers a `Retry-After` cooldown and AIMD RPM halving (`+1` RPM per 20 successes).
   - 10 consecutive failures move a provider to `suspect` (background canary probes off the request path) before `held` (exponential backoff up to `max_hold_seconds`).
3. **Admin Controls**: `GET /admin/providers` and `POST /admin/providers/{name}/{hold|release|enable|disable}` allow live inspection and manual overrides, while `GET /v2/health` exposes live state, weights, headroom, and latency percentiles.
