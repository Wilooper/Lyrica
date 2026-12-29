"""Provider routing helpers (phase construction, tier filtering, SWRR ranking)."""

from __future__ import annotations

from typing import Iterable

from src.core import providers as _legacy_providers
from src.core.tiers import tier_rank
from src.providers.contract import Provider


def filter_by_tier(providers: Iterable[Provider], min_tier: str) -> list[Provider]:
    """Keep providers capable of serving at least ``min_tier``."""
    min_r = tier_rank(min_tier)
    out: list[Provider] = []
    for p in providers:
        if any(tier_rank(t) >= min_r for t in p.tiers):
            out.append(p)
    return out


async def rank_providers(
    tier_name: str,
    providers: list[Provider],
    *,
    index_priors: dict[str, float] | None = None,
    script_multipliers: dict[str, float] | None = None,
) -> list[Provider]:
    """Order providers using the existing SWRR ranker and health state machine."""
    if not providers:
        return []
    by_name = {p.name: p for p in providers}
    tie = {p.name: i for i, p in enumerate(providers)}
    ranked_names = await _legacy_providers.arank(
        tier_name,
        list(by_name.keys()),
        tie_breaker=tie,
        index_priors=index_priors,
        script_multipliers=script_multipliers,
    )
    return [by_name[n] for n in ranked_names if n in by_name]
