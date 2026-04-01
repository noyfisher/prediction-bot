from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


@dataclass
class Market:
    id: str
    platform: str  # 'manifold' | 'polymarket' | 'kalshi'
    question: str
    probability: float  # 0.0 to 1.0
    volume: float
    liquidity: float
    close_date: Optional[str] = None
    slug: Optional[str] = None
    category: Optional[str] = None
    raw_json: Optional[dict] = None


@dataclass
class Signal:
    strategy: str  # 'research' | 'arbitrage' | 'ensemble'
    market: Market
    estimated_prob: float
    edge: float
    recommended_side: str  # 'YES' | 'NO'
    recommended_amount: float
    confidence: Optional[str] = None  # 'low' | 'medium' | 'high'
    reasoning: Optional[str] = None
    created_at: str = field(default_factory=lambda: datetime.utcnow().isoformat())
    # v2 fields (ensemble + calibration)
    raw_estimated_prob: Optional[float] = None
    calibrated_prob: Optional[float] = None
    aggregation_method: Optional[str] = None
    agent_count: Optional[int] = None
    ensemble_spread: Optional[float] = None
    confidence_score: Optional[float] = None  # Continuous 0-1 confidence (arbitrage)
    arb_match_data: Optional[list[dict]] = None  # External market data for arbitrage legs


@dataclass
class TradeResult:
    signal_id: int
    success: bool
    trade_id: Optional[int] = None  # DB row ID of the trade
    bet_id: Optional[str] = None
    shares: Optional[float] = None
    error: Optional[str] = None
