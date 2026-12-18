"""Process-wide engine singletons (Flask-free)."""

from __future__ import annotations

from src.trending_analytics import TrendingAnalyticsEngine

# Initialize Trending Analytics Engine (global instance)
trending_engine = TrendingAnalyticsEngine(cache_ttl_hours=24)
