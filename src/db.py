import json
import sqlite3
from contextlib import contextmanager
from pathlib import Path

from src.models import Market, Signal

SCHEMA = """
CREATE TABLE IF NOT EXISTS markets (
    id TEXT NOT NULL,
    platform TEXT NOT NULL,
    question TEXT NOT NULL,
    slug TEXT,
    probability REAL,
    volume REAL,
    liquidity REAL,
    close_date TEXT,
    category TEXT,
    fetched_at TEXT NOT NULL,
    raw_json TEXT,
    PRIMARY KEY (id, platform)
);

CREATE TABLE IF NOT EXISTS matches (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    manifold_market_id TEXT NOT NULL,
    external_market_id TEXT NOT NULL,
    external_platform TEXT NOT NULL,
    match_method TEXT NOT NULL,
    match_confidence REAL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS signals (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy TEXT NOT NULL,
    manifold_market_id TEXT NOT NULL,
    manifold_prob REAL NOT NULL,
    estimated_prob REAL NOT NULL,
    edge REAL NOT NULL,
    confidence TEXT,
    reasoning TEXT,
    recommended_side TEXT,
    recommended_amount REAL,
    acted_on INTEGER DEFAULT 0,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trades (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_id INTEGER NOT NULL,
    manifold_market_id TEXT NOT NULL,
    side TEXT NOT NULL,
    amount REAL NOT NULL,
    entry_prob REAL NOT NULL,
    shares_received REAL,
    is_paper INTEGER DEFAULT 1,
    manifold_bet_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS resolutions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    manifold_market_id TEXT NOT NULL,
    resolution TEXT NOT NULL,
    resolved_at TEXT NOT NULL,
    our_estimated_prob REAL,
    final_prob REAL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS daily_stats (
    date TEXT PRIMARY KEY,
    signals_generated INTEGER DEFAULT 0,
    trades_placed INTEGER DEFAULT 0,
    paper_trades INTEGER DEFAULT 0,
    total_wagered REAL DEFAULT 0,
    realized_pnl REAL DEFAULT 0,
    unrealized_pnl REAL DEFAULT 0,
    balance REAL DEFAULT 0,
    brier_score REAL
);

CREATE TABLE IF NOT EXISTS signal_details (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_id INTEGER NOT NULL,
    agent_role TEXT NOT NULL,
    model_used TEXT,
    temperature REAL,
    raw_estimate REAL,
    reasoning TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS market_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    market_id TEXT NOT NULL,
    platform TEXT NOT NULL,
    probability REAL,
    volume REAL,
    snapshot_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS arb_legs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id INTEGER NOT NULL,
    signal_id INTEGER NOT NULL,
    external_market_id TEXT NOT NULL,
    external_platform TEXT NOT NULL,
    side TEXT NOT NULL,
    entry_price REAL NOT NULL,
    simulated_amount REAL NOT NULL,
    current_price REAL,
    price_updated_at TEXT,
    resolution TEXT,
    resolved_at TEXT,
    pnl REAL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS arb_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trade_id INTEGER NOT NULL,
    manifold_price REAL NOT NULL,
    external_price REAL NOT NULL,
    spread REAL NOT NULL,
    snapshot_at TEXT NOT NULL
);
"""

# Migrations for existing databases (safe to re-run)
MIGRATIONS = [
    "ALTER TABLE signals ADD COLUMN raw_estimated_prob REAL",
    "ALTER TABLE signals ADD COLUMN calibrated_prob REAL",
    "ALTER TABLE signals ADD COLUMN aggregation_method TEXT",
    "ALTER TABLE signals ADD COLUMN agent_count INTEGER",
    "ALTER TABLE signals ADD COLUMN ensemble_spread REAL",
    "ALTER TABLE markets ADD COLUMN quality_score REAL",
    "ALTER TABLE signals ADD COLUMN arb_match_data TEXT",
    "ALTER TABLE signals ADD COLUMN confidence_score REAL",
    "ALTER TABLE signals ADD COLUMN question_text TEXT",
]


def init_db(db_path: str) -> None:
    Path(db_path).parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as conn:
        conn.executescript(SCHEMA)
        conn.execute("PRAGMA journal_mode=WAL")
        # Run migrations (idempotent)
        for sql in MIGRATIONS:
            try:
                conn.execute(sql)
            except sqlite3.OperationalError:
                pass  # Column already exists


@contextmanager
def get_db(db_path: str):
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def save_markets(db_path: str, markets: list[Market], fetched_at: str) -> int:
    with get_db(db_path) as conn:
        count = 0
        for m in markets:
            conn.execute(
                """INSERT OR REPLACE INTO markets
                   (id, platform, question, slug, probability, volume, liquidity,
                    close_date, category, fetched_at, raw_json)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (m.id, m.platform, m.question, m.slug, m.probability,
                 m.volume, m.liquidity, m.close_date, m.category,
                 fetched_at, json.dumps(m.raw_json) if m.raw_json else None),
            )
            count += 1
    return count


def save_signal(db_path: str, signal: Signal) -> int:
    with get_db(db_path) as conn:
        cursor = conn.execute(
            """INSERT INTO signals
               (strategy, manifold_market_id, manifold_prob, estimated_prob,
                edge, confidence, reasoning, recommended_side, recommended_amount,
                created_at, arb_match_data, confidence_score, question_text)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (signal.strategy, signal.market.id, signal.market.probability,
             signal.estimated_prob, signal.edge, signal.confidence,
             signal.reasoning, signal.recommended_side, signal.recommended_amount,
             signal.created_at,
             json.dumps(signal.arb_match_data) if signal.arb_match_data else None,
             signal.confidence_score,
             signal.market.question),
        )
        return cursor.lastrowid


def save_trade(db_path: str, signal_id: int, market_id: str, side: str,
               amount: float, entry_prob: float, shares: float = None,
               is_paper: bool = True, bet_id: str = None) -> int:
    from datetime import datetime
    with get_db(db_path) as conn:
        cursor = conn.execute(
            """INSERT INTO trades
               (signal_id, manifold_market_id, side, amount, entry_prob,
                shares_received, is_paper, manifold_bet_id, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (signal_id, market_id, side, amount, entry_prob,
             shares, 1 if is_paper else 0, bet_id,
             datetime.utcnow().isoformat()),
        )
        # Mark signal as acted on
        conn.execute(
            "UPDATE signals SET acted_on = 1 WHERE id = ?", (signal_id,)
        )
        return cursor.lastrowid


def get_pending_signals(db_path: str) -> list[dict]:
    with get_db(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM signals WHERE acted_on = 0 ORDER BY edge DESC"
        ).fetchall()
        result = []
        for row in rows:
            d = dict(row)
            if d.get("arb_match_data"):
                d["arb_match_data"] = json.loads(d["arb_match_data"])
            result.append(d)
        return result


def get_open_positions_count(db_path: str) -> int:
    with get_db(db_path) as conn:
        row = conn.execute(
            """SELECT COUNT(DISTINCT manifold_market_id)
               FROM trades
               WHERE manifold_market_id NOT IN
                     (SELECT manifold_market_id FROM resolutions)"""
        ).fetchone()
        return row[0]


def get_daily_wagered(db_path: str, date: str) -> float:
    with get_db(db_path) as conn:
        row = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM trades WHERE created_at LIKE ?",
            (f"{date}%",),
        ).fetchone()
        return row[0]


def get_category_positions(db_path: str) -> dict:
    """Count open positions by market category."""
    with get_db(db_path) as conn:
        rows = conn.execute("""
            SELECT m.category, COUNT(DISTINCT t.manifold_market_id) as cnt
            FROM trades t
            JOIN markets m ON t.manifold_market_id = m.id AND m.platform = 'manifold'
            WHERE t.manifold_market_id NOT IN (SELECT manifold_market_id FROM resolutions)
            AND m.category IS NOT NULL
            GROUP BY m.category
        """).fetchall()
        return {row["category"]: row["cnt"] for row in rows}


def save_market_snapshots(db_path: str, markets: list, snapshot_at: str) -> int:
    """Save probability snapshots for trend analysis."""
    with get_db(db_path) as conn:
        count = 0
        for m in markets:
            conn.execute(
                """INSERT INTO market_snapshots
                   (market_id, platform, probability, volume, snapshot_at)
                   VALUES (?, ?, ?, ?, ?)""",
                (m.id, m.platform, m.probability, m.volume, snapshot_at),
            )
            count += 1
    return count


def save_signal_details(db_path: str, signal_id: int, agent_role: str,
                        model_used: str, temperature: float,
                        raw_estimate: float, reasoning: str) -> int:
    """Save per-agent ensemble details."""
    from datetime import datetime
    with get_db(db_path) as conn:
        cursor = conn.execute(
            """INSERT INTO signal_details
               (signal_id, agent_role, model_used, temperature, raw_estimate,
                reasoning, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?)""",
            (signal_id, agent_role, model_used, temperature, raw_estimate,
             reasoning, datetime.utcnow().isoformat()),
        )
        return cursor.lastrowid


# --- Arbitrage dual-leg helpers ---


def save_arb_leg(db_path: str, trade_id: int, signal_id: int,
                 external_market_id: str, external_platform: str,
                 side: str, entry_price: float, simulated_amount: float) -> int:
    """Save a simulated external leg of an arbitrage trade."""
    from datetime import datetime
    with get_db(db_path) as conn:
        cursor = conn.execute(
            """INSERT INTO arb_legs
               (trade_id, signal_id, external_market_id, external_platform,
                side, entry_price, simulated_amount, created_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (trade_id, signal_id, external_market_id, external_platform,
             side, entry_price, simulated_amount,
             datetime.utcnow().isoformat()),
        )
        return cursor.lastrowid


def get_open_arb_legs(db_path: str) -> list[dict]:
    """Get all unresolved arb legs joined with trade/signal/market data."""
    with get_db(db_path) as conn:
        rows = conn.execute("""
            SELECT al.*, t.manifold_market_id, t.side as manifold_side,
                   t.amount as manifold_amount, t.entry_prob as manifold_entry_prob,
                   s.estimated_prob, s.edge as signal_edge,
                   COALESCE(m.question, t.manifold_market_id) as question
            FROM arb_legs al
            JOIN trades t ON al.trade_id = t.id
            JOIN signals s ON al.signal_id = s.id
            LEFT JOIN markets m ON t.manifold_market_id = m.id AND m.platform = 'manifold'
            WHERE al.resolution IS NULL
        """).fetchall()
        return [dict(r) for r in rows]


def update_arb_leg_price(db_path: str, leg_id: int, current_price: float) -> None:
    """Update the current external price for an arb leg."""
    from datetime import datetime
    with get_db(db_path) as conn:
        conn.execute(
            "UPDATE arb_legs SET current_price = ?, price_updated_at = ? WHERE id = ?",
            (current_price, datetime.utcnow().isoformat(), leg_id),
        )


def resolve_arb_leg(db_path: str, leg_id: int, resolution: str, pnl: float) -> None:
    """Mark an arb leg as resolved with computed P&L."""
    from datetime import datetime
    with get_db(db_path) as conn:
        conn.execute(
            "UPDATE arb_legs SET resolution = ?, resolved_at = ?, pnl = ? WHERE id = ?",
            (resolution, datetime.utcnow().isoformat(), pnl, leg_id),
        )


def save_arb_snapshot(db_path: str, trade_id: int,
                      manifold_price: float, external_price: float) -> int:
    """Record a convergence snapshot for an arb position."""
    from datetime import datetime
    with get_db(db_path) as conn:
        cursor = conn.execute(
            """INSERT INTO arb_snapshots
               (trade_id, manifold_price, external_price, spread, snapshot_at)
               VALUES (?, ?, ?, ?, ?)""",
            (trade_id, manifold_price, external_price,
             abs(manifold_price - external_price),
             datetime.utcnow().isoformat()),
        )
        return cursor.lastrowid


def get_arb_performance(db_path: str) -> dict:
    """Query arbitrage dual-leg performance stats."""
    with get_db(db_path) as conn:
        # Active positions
        active = conn.execute(
            "SELECT COUNT(*) FROM arb_legs WHERE resolution IS NULL"
        ).fetchone()[0]

        # Resolved legs with P&L
        resolved = conn.execute("""
            SELECT al.*, t.manifold_market_id, t.side as manifold_side,
                   t.amount as manifold_amount, t.entry_prob as manifold_entry_prob
            FROM arb_legs al
            JOIN trades t ON al.trade_id = t.id
            WHERE al.resolution IS NOT NULL
        """).fetchall()

        total_external_pnl = 0.0
        total_manifold_pnl = 0.0
        arb_wins = 0

        for r in resolved:
            ext_pnl = r["pnl"] or 0.0
            total_external_pnl += ext_pnl

            # Compute Manifold leg P&L from resolutions table
            res_row = conn.execute(
                "SELECT resolution FROM resolutions WHERE manifold_market_id = ?",
                (r["manifold_market_id"],)
            ).fetchone()
            if res_row:
                manifold_won = (res_row["resolution"] == r["manifold_side"])
                if manifold_won:
                    m_pnl = r["manifold_amount"] * (1 - r["manifold_entry_prob"]) / r["manifold_entry_prob"]
                else:
                    m_pnl = -r["manifold_amount"]
                total_manifold_pnl += m_pnl
                combined = m_pnl + ext_pnl
                if combined > 0:
                    arb_wins += 1

        total_resolved = len(resolved)
        combined_pnl = total_manifold_pnl + total_external_pnl

        return {
            "active": active,
            "total_resolved": total_resolved,
            "manifold_pnl": total_manifold_pnl,
            "external_pnl": total_external_pnl,
            "combined_pnl": combined_pnl,
            "arb_win_rate": arb_wins / total_resolved if total_resolved > 0 else None,
        }
