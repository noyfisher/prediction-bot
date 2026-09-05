import math
from dataclasses import dataclass
from typing import Optional

from src.models import Signal


@dataclass
class RiskCheck:
    allowed: bool
    reason: str
    bet_size: float = 0.0


def brier_tiered_kelly(brier: float, prediction_count: int,
                       min_predictions: int = 20) -> float:
    """Compute Kelly fraction based on Brier score tier.

    Graduated approach inspired by Polymarket bot:
    - Below min_predictions: 0% (paper trade only)
    - Brier > 0.25: 10% Kelly (barely better than chance)
    - Brier 0.20-0.25: 15% Kelly
    - Brier 0.15-0.20: 25% Kelly
    - Brier 0.12-0.15: 30% Kelly
    - Brier < 0.12: 40% Kelly (competitive tier, cap)
    """
    if prediction_count < min_predictions:
        return 0.0

    if brier > 0.25:
        return 0.10
    elif brier > 0.20:
        return 0.15
    elif brier > 0.15:
        return 0.25
    elif brier > 0.12:
        return 0.30
    else:
        return 0.40


def kelly_bet_size(estimated_prob: float, market_prob: float,
                   bankroll: float, kelly_fraction: float = 0.25) -> float:
    """Compute fractional Kelly bet size for a binary prediction market.

    If estimated_prob > market_prob, we buy YES at market_prob.
    If estimated_prob < market_prob, we buy NO at (1 - market_prob).
    """
    if estimated_prob > market_prob:
        # Buying YES
        p = estimated_prob
        price = market_prob
    else:
        # Buying NO
        p = 1 - estimated_prob
        price = 1 - market_prob

    if price <= 0 or price >= 1:
        return 0.0

    # Odds: payout per unit risked
    b = (1.0 / price) - 1.0
    if b <= 0:
        return 0.0

    q = 1.0 - p
    kelly = (b * p - q) / b

    if kelly <= 0:
        return 0.0

    return bankroll * kelly * kelly_fraction


def check_risk(signal: Signal, config: dict,
               open_positions: int, daily_wagered: float,
               bankroll: float,
               category_positions: dict = None,
               calibration_data: dict = None) -> RiskCheck:
    """Run all pre-trade risk checks. Returns first failure or success with bet size."""
    risk = config.get("risk", {})

    # Check minimum edge
    strategy = signal.strategy
    min_edge_key = f"min_edge_{strategy}" if strategy != "research" else "min_edge"
    strategy_config = config.get(strategy, config.get("research", {}))
    min_edge = strategy_config.get("min_edge", risk.get("min_edge_research", 0.05))
    if signal.edge < min_edge:
        return RiskCheck(False, f"Edge {signal.edge:.1%} below minimum {min_edge:.1%}")

    # Check market volume
    min_volume = risk.get("min_market_volume", 1000)
    if signal.market.volume < min_volume:
        return RiskCheck(False, f"Volume {signal.market.volume:.0f} below minimum {min_volume}")

    # Check market liquidity
    min_liquidity = risk.get("min_market_liquidity", 500)
    if signal.market.liquidity < min_liquidity:
        return RiskCheck(False, f"Liquidity {signal.market.liquidity:.0f} below minimum {min_liquidity}")

    # Check days to close
    min_days = risk.get("min_days_to_close", 2)
    if signal.market.close_date:
        from datetime import datetime
        try:
            # Handle both ISO format and epoch milliseconds
            close = signal.market.close_date
            if isinstance(close, (int, float)):
                close_dt = datetime.utcfromtimestamp(close / 1000)
            else:
                close_dt = datetime.fromisoformat(str(close).replace("Z", "+00:00"))
            days_left = (close_dt - datetime.utcnow()).days
            if days_left < min_days:
                return RiskCheck(False, f"Market closes in {days_left} days (min: {min_days})")
            max_days = risk.get("max_days_to_close")
            if max_days and days_left > max_days:
                return RiskCheck(False, f"Market closes in {days_left} days (max: {max_days})")
        except (ValueError, TypeError):
            pass  # Can't parse date, skip this check

    # Check max open positions
    max_positions = risk.get("max_open_positions", 20)
    if open_positions >= max_positions:
        return RiskCheck(False, f"Already at {open_positions} open positions (max: {max_positions})")

    # Check daily loss limit
    max_daily = risk.get("max_daily_loss", 500)
    if daily_wagered >= max_daily:
        return RiskCheck(False, f"Daily wagered {daily_wagered:.0f} exceeds limit {max_daily}")

    # Category concentration check
    if category_positions and signal.market.category:
        cat = signal.market.category
        max_per_cat = risk.get("max_per_category", 5)
        category_limits = risk.get("category_limits", {})
        cat_limit = category_limits.get(cat, max_per_cat)
        current_in_cat = category_positions.get(cat, 0)
        if current_in_cat >= cat_limit:
            return RiskCheck(False,
                             f"Category '{cat}' at {current_in_cat} positions (max: {cat_limit})")

    # Compute bet size
    use_brier_tiered = risk.get("brier_tiered_kelly", False)
    if use_brier_tiered and calibration_data and calibration_data.get("total", 0) > 0:
        min_preds = risk.get("min_predictions_for_trading", 20)
        kelly_frac = brier_tiered_kelly(
            calibration_data["brier"],
            calibration_data["total"],
            min_preds,
        )
        if kelly_frac == 0.0:
            return RiskCheck(False,
                             f"Only {calibration_data['total']} resolved predictions "
                             f"(need {min_preds}). Paper-trade only.")
    elif use_brier_tiered and (not calibration_data or calibration_data.get("total", 0) == 0):
        return RiskCheck(False, "No calibration data yet. Paper-trade only.")
    else:
        kelly_frac = risk.get("kelly_fraction", 0.25)

    # Confidence modulation: scale Kelly by continuous confidence score
    if signal.confidence_score is not None:
        kelly_frac *= signal.confidence_score

    # Correlation penalty: reduce Kelly for additional positions in same category
    if category_positions and signal.market.category:
        current_in_cat = category_positions.get(signal.market.category, 0)
        if current_in_cat >= 2:
            kelly_frac *= 0.8 ** (current_in_cat - 1)

    # Floor to prevent multiplicative factors from crushing bet size to zero
    if kelly_frac > 0:
        kelly_frac = max(kelly_frac, 0.08)

    bet_size = kelly_bet_size(
        signal.estimated_prob, signal.market.probability,
        bankroll, kelly_frac,
    )

    # Clamp to limits
    max_bet = risk.get("max_bet_size", 100)
    min_bet = risk.get("min_bet_size", 10)
    bet_size = min(bet_size, max_bet)

    if bet_size < min_bet:
        return RiskCheck(False, f"Kelly bet size {bet_size:.1f} below minimum {min_bet}")

    return RiskCheck(True, "All checks passed", bet_size)
