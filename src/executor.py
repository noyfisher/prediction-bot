from datetime import datetime
from typing import Optional

from src.clients.manifold import ManifoldClient
from src.db import save_trade, save_arb_leg
from src.models import Signal, TradeResult


class Executor:
    def __init__(self, client: ManifoldClient, db_path: str,
                 paper_only: bool = True, arb_config: dict = None):
        self.client = client
        self.db_path = db_path
        self.paper_only = paper_only
        self.arb_config = arb_config or {}

    def _save_arb_legs(self, trade_id: int, signal_id: int,
                       signal: Signal, bet_size: float) -> None:
        """Save simulated external legs for an arbitrage trade."""
        if not signal.arb_match_data:
            return
        if not self.arb_config.get("simulate_external_leg", True):
            return

        opposite_side = "NO" if signal.recommended_side == "YES" else "YES"
        amount_ratio = self.arb_config.get("external_amount_ratio", 1.0)

        for match in signal.arb_match_data:
            save_arb_leg(
                self.db_path,
                trade_id=trade_id,
                signal_id=signal_id,
                external_market_id=match["external_market_id"],
                external_platform=match["external_platform"],
                side=opposite_side,
                entry_price=match["external_price"],
                simulated_amount=bet_size * amount_ratio,
            )

    def execute(self, signal: Signal, signal_id: int,
                bet_size: float) -> TradeResult:
        """Execute a trade (or paper trade) for a signal."""
        # Re-check current market price
        current_market = self.client.get_market(signal.market.id)
        if current_market is None:
            return TradeResult(signal_id=signal_id, success=False,
                               error="Market not found or no longer available")

        # Check if edge still exists
        current_edge = abs(signal.estimated_prob - current_market.probability)
        if current_edge < signal.edge * 0.5:
            return TradeResult(signal_id=signal_id, success=False,
                               error=f"Edge shrunk from {signal.edge:.1%} to {current_edge:.1%}")

        if self.paper_only:
            # Paper trade — just log it
            trade_id = save_trade(
                self.db_path,
                signal_id=signal_id,
                market_id=signal.market.id,
                side=signal.recommended_side,
                amount=bet_size,
                entry_prob=current_market.probability,
                is_paper=True,
            )
            # Save simulated external legs for arbitrage signals
            if signal.arb_match_data:
                self._save_arb_legs(trade_id, signal_id, signal, bet_size)

            return TradeResult(signal_id=signal_id, success=True,
                               trade_id=trade_id,
                               bet_id=f"paper-{trade_id}")

        # Live trade
        try:
            result = self.client.place_bet(
                market_id=signal.market.id,
                amount=bet_size,
                outcome=signal.recommended_side,
            )
            bet_id = result.get("betId") or result.get("id")
            shares = result.get("shares") or result.get("amount")

            trade_id = save_trade(
                self.db_path,
                signal_id=signal_id,
                market_id=signal.market.id,
                side=signal.recommended_side,
                amount=bet_size,
                entry_prob=current_market.probability,
                shares=shares,
                is_paper=False,
                bet_id=bet_id,
            )
            if signal.arb_match_data:
                self._save_arb_legs(trade_id, signal_id, signal, bet_size)

            return TradeResult(signal_id=signal_id, success=True,
                               trade_id=trade_id,
                               bet_id=bet_id, shares=shares)
        except Exception as e:
            # Log as paper trade on failure
            trade_id = save_trade(
                self.db_path,
                signal_id=signal_id,
                market_id=signal.market.id,
                side=signal.recommended_side,
                amount=bet_size,
                entry_prob=current_market.probability,
                is_paper=True,
            )
            return TradeResult(signal_id=signal_id, success=False,
                               trade_id=trade_id,
                               error=str(e))
