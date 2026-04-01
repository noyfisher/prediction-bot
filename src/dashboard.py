from src.db import get_db, get_arb_performance
from src.learner import suggest_adjustments, format_suggestions
from src.resolver import get_calibration_data, format_calibration_report


def get_portfolio_summary(db_path: str) -> str:
    """Generate a portfolio and performance summary."""
    with get_db(db_path) as conn:
        # Recent signals
        signals = conn.execute(
            """SELECT strategy, manifold_market_id, manifold_prob, estimated_prob,
                      edge, recommended_side, recommended_amount, confidence, acted_on, created_at
               FROM signals ORDER BY created_at DESC LIMIT 20"""
        ).fetchall()

        # Recent trades
        trades = conn.execute(
            """SELECT t.*, s.strategy, s.recommended_side, s.estimated_prob
               FROM trades t
               JOIN signals s ON t.signal_id = s.id
               ORDER BY t.created_at DESC LIMIT 20"""
        ).fetchall()

        # Stats
        total_signals = conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
        total_trades = conn.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
        paper_trades = conn.execute("SELECT COUNT(*) FROM trades WHERE is_paper = 1").fetchone()[0]
        live_trades = total_trades - paper_trades
        total_wagered = conn.execute("SELECT COALESCE(SUM(amount), 0) FROM trades").fetchone()[0]

        # Strategy breakdown
        by_strategy = conn.execute(
            """SELECT strategy, COUNT(*) as count, AVG(edge) as avg_edge
               FROM signals GROUP BY strategy"""
        ).fetchall()

        # Resolutions and win rate
        resolved = conn.execute(
            """SELECT r.resolution, s.recommended_side, s.estimated_prob
               FROM resolutions r
               JOIN signals s ON r.manifold_market_id = s.manifold_market_id
               WHERE s.acted_on = 1"""
        ).fetchall()

    lines = ["# Portfolio Status", ""]

    # Overview
    lines.append("## Overview")
    lines.append(f"  Total signals generated: {total_signals}")
    lines.append(f"  Total trades: {total_trades} (paper: {paper_trades}, live: {live_trades})")
    lines.append(f"  Total wagered: M{total_wagered:,.0f}")

    # Strategy breakdown
    if by_strategy:
        lines.append("\n## Strategy Breakdown")
        for row in by_strategy:
            lines.append(f"  {row['strategy']}: {row['count']} signals, avg edge {row['avg_edge']:.1%}")

    # Recent signals
    if signals:
        lines.append("\n## Recent Signals (last 20)")
        lines.append(f"{'Strategy':<10} {'Edge':>6} {'Side':>4} {'Conf':>6} {'Acted':>5} {'Time':<20}")
        lines.append("-" * 55)
        for s in signals:
            acted = "Yes" if s["acted_on"] else "No"
            lines.append(
                f"{s['strategy']:<10} {s['edge']:>5.1%} {s['recommended_side']:>4} "
                f"{(s['confidence'] or '?'):>6} {acted:>5} {s['created_at'][:19]}"
            )

    # Win rate (if any resolved)
    if resolved:
        wins = sum(1 for r in resolved if
                   (r["resolution"] == "YES" and r["recommended_side"] == "YES") or
                   (r["resolution"] == "NO" and r["recommended_side"] == "NO"))
        total_resolved = len(resolved)
        win_rate = wins / total_resolved if total_resolved > 0 else 0
        lines.append(f"\n## Performance (resolved markets)")
        lines.append(f"  Win rate: {win_rate:.0%} ({wins}/{total_resolved})")

        # Brier score
        brier_scores = []
        for r in resolved:
            outcome = 1.0 if r["resolution"] == "YES" else 0.0
            brier_scores.append((r["estimated_prob"] - outcome) ** 2)
        avg_brier = sum(brier_scores) / len(brier_scores)
        lines.append(f"  Brier score: {avg_brier:.4f} (lower is better, 0.25 = coin flip)")
    else:
        lines.append("\n## Performance")
        lines.append("  No resolved markets yet. Keep running scans to build track record.")

    # Arbitrage dual-leg stats
    try:
        arb = get_arb_performance(db_path)
        lines.append("\n## Arbitrage (Dual-Leg)")
        lines.append(f"  Active positions: {arb['active']}")
        if arb["total_resolved"] > 0:
            lines.append(f"  Resolved: {arb['total_resolved']}")
            lines.append(f"  Manifold P&L: {arb['manifold_pnl']:+.0f}")
            lines.append(f"  External P&L (simulated): {arb['external_pnl']:+.0f}")
            lines.append(f"  Combined P&L: {arb['combined_pnl']:+.0f}")
            if arb["arb_win_rate"] is not None:
                lines.append(f"  Arb win rate: {arb['arb_win_rate']:.0%}")
        else:
            lines.append("  No resolved arb trades yet.")
    except Exception:
        pass  # Tables may not exist yet

    return "\n".join(lines)


def get_full_report(db_path: str, config: dict = None) -> str:
    """Generate complete report including calibration and learning suggestions."""
    sections = [get_portfolio_summary(db_path)]

    # Calibration report
    cal = get_calibration_data(db_path)
    if cal["total"] > 0:
        sections.append(format_calibration_report(cal))

    # Learning suggestions
    if config and cal["total"] >= 5:
        suggestions = suggest_adjustments(db_path, config)
        sections.append(format_suggestions(suggestions))

    return "\n\n---\n\n".join(sections)
