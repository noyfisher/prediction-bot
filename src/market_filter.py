"""Market quality filter — scores markets before expensive LLM analysis.

Runs in SHADOW MODE by default: scores all markets and logs results,
but does not actually filter. Activate hard filtering after 2 weeks
of data to validate the filter isn't excluding profitable opportunities.
"""

import re
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from src.models import Market


@dataclass
class ScoredMarket:
    market: Market
    quality_score: float
    components: dict = field(default_factory=dict)


# Title patterns that indicate low-quality markets
BAD_TITLE_PATTERNS = [
    r"\[ADD OPTIONS\]",
    r"\[READ DESCRIPTION\]",
    r"\bN/A\b",
    r"\bTEST\b",
    r"\btest\b",
]


def days_until_close(close_date) -> Optional[int]:
    """Parse close_date and return days until close."""
    if close_date is None:
        return None
    try:
        if isinstance(close_date, (int, float)):
            close_dt = datetime.utcfromtimestamp(close_date / 1000)
        else:
            close_dt = datetime.fromisoformat(str(close_date).replace("Z", "+00:00"))
        return (close_dt - datetime.utcnow()).days
    except (ValueError, TypeError):
        return None


class MarketFilter:
    def __init__(self, config: dict = None):
        config = config or {}
        self.min_prob = config.get("min_prob", 0.05)
        self.max_prob = config.get("max_prob", 0.95)
        self.min_traders = config.get("min_traders", 10)
        self.max_days_to_close = config.get("max_days_to_close", None)
        self.require_close_date = config.get("require_close_date", False)
        self.shadow_mode = config.get("shadow_mode", True)
        self.weights = config.get("weights", {
            "liquidity": 0.3,
            "volume": 0.3,
            "time_to_close": 0.2,
            "prob_distance": 0.2,
        })

    def score(self, market: Market) -> Optional[ScoredMarket]:
        """Score a market. Returns None if hard-filtered."""
        components = {}
        raw = market.raw_json or {}

        # Hard filter: probability range
        if market.probability < self.min_prob or market.probability > self.max_prob:
            return None

        # Hard filter: minimum traders
        trader_count = raw.get("uniqueBettorCount") or raw.get("uniqueBettors") or 0
        if trader_count < self.min_traders:
            return None

        # Hard filter: bad title patterns
        for pattern in BAD_TITLE_PATTERNS:
            if re.search(pattern, market.question):
                return None

        # Hard filter: close date requirements
        days = days_until_close(market.close_date)
        if self.require_close_date and days is None:
            return None
        if self.max_days_to_close is not None and days is not None and days > self.max_days_to_close:
            return None

        # Scoring components (0 to 1)
        components["liquidity"] = min(market.liquidity / 10000, 1.0) if market.liquidity else 0
        components["volume"] = min(market.volume / 50000, 1.0) if market.volume else 0

        # Time to close: prioritize 2-7 day markets, then 7-30
        if days is not None:
            if days < 2:
                components["time_to_close"] = 0.0
            elif days <= 7:
                components["time_to_close"] = 1.0
            elif days <= 30:
                components["time_to_close"] = 0.8
            else:
                components["time_to_close"] = 0.1
        else:
            components["time_to_close"] = 0.0

        # Probability distance from certainty (closer to 50% = more informational)
        components["prob_distance"] = 1.0 - 2 * abs(market.probability - 0.5)

        # Weighted score
        score = sum(
            self.weights.get(k, 0) * v for k, v in components.items()
        )

        return ScoredMarket(market=market, quality_score=score, components=components)

    def score_and_rank(self, markets: list[Market]) -> list[ScoredMarket]:
        """Score all markets, filter, and rank by quality."""
        scored = []
        filtered_out = 0
        for m in markets:
            result = self.score(m)
            if result:
                scored.append(result)
            else:
                filtered_out += 1

        ranked = sorted(scored, key=lambda s: s.quality_score, reverse=True)

        if self.shadow_mode:
            # In shadow mode, log the ranking but return ALL scored markets
            print(f"    [shadow] {len(markets)} total, {filtered_out} hard-filtered, "
                  f"{len(ranked)} scored")
            if ranked:
                top = ranked[0]
                bottom = ranked[-1]
                print(f"    [shadow] Top: {top.quality_score:.2f} - {top.market.question[:50]}")
                print(f"    [shadow] Bottom: {bottom.quality_score:.2f} - {bottom.market.question[:50]}")

        return ranked
