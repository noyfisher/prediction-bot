import math
from dataclasses import dataclass, field
from statistics import stdev

from src.matcher import MatchResult
from src.models import Market, Signal
from src.strategies.base import Strategy


@dataclass
class AggregatedMatch:
    manifold_market: Market
    sources: list[MatchResult]
    aggregated_prob: float
    num_sources: int
    total_external_volume: float
    total_external_liquidity: float
    confidence_score: float
    confidence_label: str


def aggregate_probabilities(sources: list[MatchResult]) -> tuple[float, float, float]:
    """Combine external probabilities using log-liquidity weighting.

    Returns (aggregated_prob, total_volume, total_liquidity).
    """
    if len(sources) == 1:
        s = sources[0]
        prob = (1 - s.external_market.probability) if s.is_inverse else s.external_market.probability
        return prob, s.external_market.volume, s.external_market.liquidity

    # Log-liquidity weighting with 15% floor
    raw_weights = []
    probs = []
    for s in sources:
        liq = max(s.external_market.liquidity, 1.0)
        raw_weights.append(math.log(liq))
        prob = (1 - s.external_market.probability) if s.is_inverse else s.external_market.probability
        probs.append(prob)

    total_raw = sum(raw_weights)
    if total_raw <= 0:
        # Fallback: equal weights
        weights = [1.0 / len(sources)] * len(sources)
    else:
        weights = [w / total_raw for w in raw_weights]

    # Enforce 15% floor per source
    min_weight = 0.15
    for i in range(len(weights)):
        if weights[i] < min_weight:
            weights[i] = min_weight
    # Re-normalize
    total_w = sum(weights)
    weights = [w / total_w for w in weights]

    aggregated = sum(p * w for p, w in zip(probs, weights))
    total_volume = sum(s.external_market.volume for s in sources)
    total_liquidity = sum(s.external_market.liquidity for s in sources)

    return aggregated, total_volume, total_liquidity


def compute_confidence(
    sources: list[MatchResult],
    edge: float,
    total_liquidity: float,
    liquidity_benchmark: float = 50000,
) -> tuple[float, str]:
    """Compute continuous confidence score with multiplicative match quality.

    Returns (score, label).
    """
    # Match quality: multiplicative (squared) — bad match tanks the whole score
    avg_match_conf = sum(s.confidence for s in sources) / len(sources)
    match_factor = avg_match_conf ** 2

    # Source count bonus (weight 0.30): 2+ sources is strong
    source_bonus = min(len(sources) / 2.0, 1.0) * 0.30

    # External liquidity (weight 0.30): log-scale normalization
    if total_liquidity > 0 and liquidity_benchmark > 0:
        liq_score = min(math.log10(max(total_liquidity, 1)) / math.log10(liquidity_benchmark), 1.0)
    else:
        liq_score = 0.0
    liquidity_component = liq_score * 0.30

    # Edge plausibility (weight 0.20): penalty onset at 20%
    if edge < 0.20:
        edge_plausibility = 1.0
    else:
        edge_plausibility = max(0.0, 1.0 - (edge - 0.20) / 0.15)
    edge_component = edge_plausibility * 0.20

    # Source agreement (weight 0.20): only when multiple sources
    if len(sources) > 1:
        probs = []
        for s in sources:
            p = (1 - s.external_market.probability) if s.is_inverse else s.external_market.probability
            probs.append(p)
        agreement = max(0.0, min(1.0, 1.0 - stdev(probs) * 4))
    else:
        agreement = 0.5  # Neutral for single source
    agreement_component = agreement * 0.20

    # Final: multiplicative match quality * sum of additive factors
    additive = source_bonus + liquidity_component + edge_component + agreement_component
    score = match_factor * additive
    score = max(0.0, min(1.0, score))

    if score >= 0.7:
        label = "high"
    elif score >= 0.4:
        label = "medium"
    else:
        label = "low"

    return score, label


class ArbitrageStrategy(Strategy):
    def __init__(self, config: dict = None, min_edge: float = 0.07):
        if config is None:
            config = {}
        self.min_edge = config.get("min_edge", min_edge)
        self.max_plausible_edge = config.get("max_plausible_edge", 0.35)
        self.min_external_liquidity = config.get("min_external_liquidity", 5000)
        self.min_confidence_score = config.get("min_confidence_score", 0.45)
        self.liquidity_benchmark = config.get("liquidity_benchmark", 50000)

    def _aggregate(self, sources: list[MatchResult]) -> AggregatedMatch | None:
        """Aggregate multiple sources into a single AggregatedMatch."""
        if not sources:
            return None

        manifold = sources[0].manifold_market
        agg_prob, total_vol, total_liq = aggregate_probabilities(sources)
        edge = abs(agg_prob - manifold.probability)

        conf_score, conf_label = compute_confidence(
            sources, edge, total_liq, self.liquidity_benchmark,
        )

        return AggregatedMatch(
            manifold_market=manifold,
            sources=sources,
            aggregated_prob=agg_prob,
            num_sources=len(sources),
            total_external_volume=total_vol,
            total_external_liquidity=total_liq,
            confidence_score=conf_score,
            confidence_label=conf_label,
        )

    def _evaluate_aggregated(self, agg: AggregatedMatch) -> Signal | None:
        """Evaluate an AggregatedMatch for arbitrage opportunity."""
        manifold_prob = agg.manifold_market.probability
        edge = abs(agg.aggregated_prob - manifold_prob)

        # --- Edge quality filters ---

        # Minimum edge
        if edge < self.min_edge:
            return None

        # Minimum external liquidity
        if agg.total_external_liquidity < self.min_external_liquidity:
            return None

        # Dynamic max plausible edge (stricter for low-confidence matches)
        avg_match_conf = sum(s.confidence for s in agg.sources) / len(agg.sources)
        dynamic_max_edge = 0.20 + 0.15 * avg_match_conf
        max_edge = min(self.max_plausible_edge, dynamic_max_edge)
        if edge > max_edge:
            return None

        # Minimum confidence
        if agg.confidence_score < self.min_confidence_score:
            return None

        # Never auto-trade inverse matches
        has_inverse = any(s.is_inverse for s in agg.sources)
        if has_inverse:
            return None

        # --- Generate signal ---
        if agg.aggregated_prob > manifold_prob:
            side = "YES"
        else:
            side = "NO"

        # Build reasoning with source details
        source_parts = []
        for s in agg.sources:
            inv_tag = " [INVERSE]" if s.is_inverse else ""
            source_parts.append(
                f"{s.external_market.platform}={s.external_market.probability:.1%}"
                f"(liq=${s.external_market.liquidity:,.0f}){inv_tag}"
            )
        sources_str = ", ".join(source_parts)

        reasoning = (
            f"Cross-platform arbitrage ({agg.num_sources} source{'s' if agg.num_sources > 1 else ''}): "
            f"Manifold={manifold_prob:.1%}, {sources_str}, "
            f"aggregated={agg.aggregated_prob:.1%}, edge={edge:.1%}. "
            f"Confidence: {agg.confidence_score:.2f} ({agg.confidence_label})"
        )

        signal = Signal(
            strategy="arbitrage",
            market=agg.manifold_market,
            estimated_prob=agg.aggregated_prob,
            edge=edge,
            recommended_side=side,
            recommended_amount=0,  # Set by risk module
            confidence=agg.confidence_label,
            confidence_score=agg.confidence_score,
            reasoning=reasoning,
        )

        # Attach external market data for dual-leg paper trading
        signal.arb_match_data = [{
            "external_market_id": s.external_market.id,
            "external_platform": s.external_market.platform,
            "external_price": (1 - s.external_market.probability) if s.is_inverse else s.external_market.probability,
            "external_liquidity": s.external_market.liquidity,
        } for s in agg.sources]

        return signal

    def evaluate_grouped(self, grouped_matches: dict[str, list[MatchResult]]) -> list[Signal]:
        """Evaluate grouped matches with multi-source aggregation.

        Emits exactly one Signal per Manifold market (critical invariant).
        """
        signals = []
        for manifold_id, sources in grouped_matches.items():
            agg = self._aggregate(sources)
            if agg is None:
                continue
            signal = self._evaluate_aggregated(agg)
            if signal:
                signals.append(signal)
        return sorted(signals, key=lambda s: s.edge, reverse=True)

    # --- Backwards compatibility ---

    def evaluate(self, match: MatchResult, **kwargs) -> Signal | None:
        """Evaluate a single cross-platform match for arbitrage opportunity."""
        agg = self._aggregate([match])
        if agg is None:
            return None
        return self._evaluate_aggregated(agg)

    def evaluate_multi(self, matches: list[MatchResult]) -> list[Signal]:
        """Evaluate all matches and return signals for those with edge."""
        # Group by manifold market to maintain one-signal-per-market invariant
        grouped: dict[str, list[MatchResult]] = {}
        for match in matches:
            mid = match.manifold_market.id
            if mid not in grouped:
                grouped[mid] = []
            grouped[mid].append(match)
        return self.evaluate_grouped(grouped)
