"""Lightweight web dashboard for the prediction bot.

Run with: python -m src.web
Opens at http://localhost:8050
"""

import json
import sqlite3
from datetime import datetime
from http.server import HTTPServer, SimpleHTTPRequestHandler
from pathlib import Path

from src.config import load_config

DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>Prediction Bot Dashboard</title>
<meta http-equiv="refresh" content="60">
<style>
  * { margin: 0; padding: 0; box-sizing: border-box; }
  body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif; background: #0f172a; color: #e2e8f0; padding: 20px; }
  h1 { color: #818cf8; margin-bottom: 8px; font-size: 24px; }
  h2 { color: #94a3b8; font-size: 14px; margin-bottom: 20px; font-weight: normal; }
  h3 { color: #818cf8; margin: 20px 0 12px; font-size: 16px; border-bottom: 1px solid #1e293b; padding-bottom: 6px; }
  .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap: 12px; margin-bottom: 24px; }
  .card { background: #1e293b; border-radius: 10px; padding: 16px; }
  .card .label { color: #64748b; font-size: 12px; text-transform: uppercase; letter-spacing: 1px; }
  .card .value { font-size: 28px; font-weight: bold; color: #f8fafc; margin-top: 4px; }
  .card .value.green { color: #4ade80; }
  .card .value.red { color: #f87171; }
  .card .value.yellow { color: #fbbf24; }
  .card .value.purple { color: #a78bfa; }
  table { width: 100%; border-collapse: collapse; background: #1e293b; border-radius: 10px; overflow: hidden; margin-bottom: 24px; }
  th { background: #334155; color: #94a3b8; font-size: 11px; text-transform: uppercase; letter-spacing: 1px; padding: 10px 12px; text-align: left; }
  td { padding: 10px 12px; border-top: 1px solid #334155; font-size: 13px; }
  tr:hover { background: #334155; }
  .badge { display: inline-block; padding: 2px 8px; border-radius: 4px; font-size: 11px; font-weight: bold; }
  .badge.yes { background: #065f46; color: #6ee7b7; }
  .badge.no { background: #7f1d1d; color: #fca5a5; }
  .badge.ensemble { background: #312e81; color: #a5b4fc; }
  .badge.research { background: #713f12; color: #fde68a; }
  .badge.arbitrage { background: #164e63; color: #67e8f9; }
  .badge.high { background: #065f46; color: #6ee7b7; }
  .badge.medium { background: #78350f; color: #fde68a; }
  .badge.low { background: #7f1d1d; color: #fca5a5; }
  .edge-bar { display: inline-block; height: 8px; background: #818cf8; border-radius: 4px; min-width: 4px; }
  .footer { color: #475569; font-size: 12px; margin-top: 20px; text-align: center; }
  .two-col { display: grid; grid-template-columns: 2fr 1fr; gap: 20px; }
  @media (max-width: 900px) { .two-col { grid-template-columns: 1fr; } }
</style>
</head>
<body>
<h1>Prediction Bot Dashboard</h1>
<h2>Auto-refreshes every 60s | Last updated: {last_updated}</h2>

<div class="grid">
  <div class="card">
    <div class="label">Balance</div>
    <div class="value purple">M{balance}</div>
  </div>
  <div class="card">
    <div class="label">Total Signals</div>
    <div class="value">{total_signals}</div>
  </div>
  <div class="card">
    <div class="label">Paper Trades</div>
    <div class="value">{paper_trades}</div>
  </div>
  <div class="card">
    <div class="label">Wagered</div>
    <div class="value yellow">M{total_wagered}</div>
  </div>
  <div class="card">
    <div class="label">Resolved</div>
    <div class="value">{total_resolved}</div>
  </div>
  <div class="card">
    <div class="label">Win Rate</div>
    <div class="value {win_rate_class}">{win_rate_display}</div>
  </div>
  <div class="card">
    <div class="label">Brier Score</div>
    <div class="value">{brier_display}</div>
  </div>
  <div class="card">
    <div class="label">Avg Edge</div>
    <div class="value purple">{avg_edge}</div>
  </div>
</div>

<div class="two-col">
<div>
<h3>Recent Signals</h3>
<table>
<tr><th>Time</th><th>Strategy</th><th>Question</th><th>Market</th><th>Ours</th><th>Edge</th><th>Side</th><th>Conf</th><th>Bet</th></tr>
{signals_rows}
</table>
</div>
<div>
<h3>Strategy Breakdown</h3>
<table>
<tr><th>Strategy</th><th>Signals</th><th>Avg Edge</th></tr>
{strategy_rows}
</table>

<h3>Pending Signals</h3>
<table>
<tr><th>Question</th><th>Edge</th><th>Side</th><th>Bet</th></tr>
{pending_rows}
</table>
</div>
</div>

<h3>Arbitrage Positions (Dual-Leg)</h3>
<div class="grid" style="grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); margin-bottom: 16px;">
  <div class="card">
    <div class="label">Active Arb</div>
    <div class="value">{arb_active}</div>
  </div>
  <div class="card">
    <div class="label">Combined P&L</div>
    <div class="value {arb_pnl_class}">{arb_combined_pnl}</div>
  </div>
  <div class="card">
    <div class="label">Arb Win Rate</div>
    <div class="value {arb_wr_class}">{arb_win_rate}</div>
  </div>
</div>

<div class="two-col">
<div>
<h3>Active Arbitrage</h3>
<table>
<tr><th>Question</th><th>Manifold</th><th>External</th><th>Platform</th><th>Spread</th><th>Age</th></tr>
{arb_active_rows}
</table>
</div>
<div>
<h3>Resolved Arbitrage</h3>
<table>
<tr><th>Question</th><th>Result</th><th>M P&L</th><th>Ext P&L</th><th>Combined</th></tr>
{arb_resolved_rows}
</table>
</div>
</div>

{calibration_section}

<div class="footer">Prediction Bot v2 | Ensemble + Superforecaster + Arbitrage | Paper Trading Mode</div>
</body>
</html>"""


def _reliability_svg(cal: dict) -> str:
    """Build an inline SVG reliability diagram from calibration data.

    Dark-theme, pure-Python, no external dependencies.
    Returns a complete <svg>...</svg> string.
    """
    if cal.get("total", 0) == 0:
        return (
            '<svg width="360" height="100" xmlns="http://www.w3.org/2000/svg">'
            '<rect width="360" height="100" fill="#1e293b" rx="8"/>'
            '<text x="180" y="55" text-anchor="middle" fill="#64748b" '
            'font-family="system-ui,sans-serif" font-size="14">'
            'No resolved markets yet'
            '</text>'
            '</svg>'
        )

    # Canvas dimensions
    W, H = 360, 320
    PAD_LEFT, PAD_RIGHT = 48, 20
    PAD_TOP, PAD_BOTTOM = 20, 48
    PLOT_W = W - PAD_LEFT - PAD_RIGHT   # 292
    PLOT_H = H - PAD_TOP - PAD_BOTTOM   # 252

    def px(val):
        """Map [0,1] predicted probability to SVG x coordinate."""
        return PAD_LEFT + val * PLOT_W

    def py(val):
        """Map [0,1] actual rate to SVG y coordinate (inverted — 0 at bottom)."""
        return PAD_TOP + (1.0 - val) * PLOT_H

    parts = []
    parts.append(
        f'<svg width="{W}" height="{H}" xmlns="http://www.w3.org/2000/svg" '
        f'style="border-radius:8px;">'
    )

    # Background
    parts.append(f'<rect width="{W}" height="{H}" fill="#1e293b" rx="8"/>')

    # Grid lines (5 horizontal + 5 vertical at 0.2 intervals)
    for i in range(1, 5):
        v = i * 0.2
        # Horizontal
        x1, x2 = px(0), px(1)
        y = py(v)
        parts.append(
            f'<line x1="{x1:.1f}" y1="{y:.1f}" x2="{x2:.1f}" y2="{y:.1f}" '
            f'stroke="#334155" stroke-width="1"/>'
        )
        # Vertical
        x = px(v)
        y1, y2 = py(0), py(1)
        parts.append(
            f'<line x1="{x:.1f}" y1="{y1:.1f}" x2="{x:.1f}" y2="{y2:.1f}" '
            f'stroke="#334155" stroke-width="1"/>'
        )

    # Axes
    # x-axis
    parts.append(
        f'<line x1="{px(0):.1f}" y1="{py(0):.1f}" x2="{px(1):.1f}" y2="{py(0):.1f}" '
        f'stroke="#475569" stroke-width="1.5"/>'
    )
    # y-axis
    parts.append(
        f'<line x1="{px(0):.1f}" y1="{py(0):.1f}" x2="{px(0):.1f}" y2="{py(1):.1f}" '
        f'stroke="#475569" stroke-width="1.5"/>'
    )

    # Ideal calibration diagonal (y = x) — NOT a fitted curve
    parts.append(
        f'<line x1="{px(0):.1f}" y1="{py(0):.1f}" x2="{px(1):.1f}" y2="{py(1):.1f}" '
        f'stroke="#475569" stroke-width="1" stroke-dasharray="4,4"/>'
    )
    # Label the diagonal
    lx, ly = px(0.78), py(0.72)
    parts.append(
        f'<text x="{lx:.1f}" y="{ly:.1f}" fill="#475569" '
        f'font-family="system-ui,sans-serif" font-size="10" '
        f'transform="rotate(-44,{lx:.1f},{ly:.1f})">perfect calibration</text>'
    )

    # Axis tick labels
    for v in [0.0, 0.2, 0.4, 0.6, 0.8, 1.0]:
        label = f"{int(v * 100)}%"
        # x-axis labels
        parts.append(
            f'<text x="{px(v):.1f}" y="{py(0) + 16:.1f}" text-anchor="middle" '
            f'fill="#64748b" font-family="system-ui,sans-serif" font-size="10">'
            f'{label}</text>'
        )
        # y-axis labels
        parts.append(
            f'<text x="{px(0) - 6:.1f}" y="{py(v) + 4:.1f}" text-anchor="end" '
            f'fill="#64748b" font-family="system-ui,sans-serif" font-size="10">'
            f'{label}</text>'
        )

    # Axis titles
    cx = PAD_LEFT + PLOT_W / 2
    parts.append(
        f'<text x="{cx:.1f}" y="{H - 4}" text-anchor="middle" '
        f'fill="#94a3b8" font-family="system-ui,sans-serif" font-size="11">'
        f'Predicted probability</text>'
    )
    # Rotated y-axis title
    cy = PAD_TOP + PLOT_H / 2
    parts.append(
        f'<text x="11" y="{cy:.1f}" text-anchor="middle" '
        f'fill="#94a3b8" font-family="system-ui,sans-serif" font-size="11" '
        f'transform="rotate(-90,11,{cy:.1f})">Actual rate</text>'
    )

    # Data points — one dot per reliability entry
    for entry in cal.get("reliability", []):
        cx_pt = px(entry["midpoint"])
        cy_pt = py(entry["actual"])
        r = 3 + min(entry["count"], 8)
        pred_pct = f"{entry['midpoint'] * 100:.0f}%"
        actual_pct = f"{entry['actual'] * 100:.1f}%"
        tip = f"Predicted: {pred_pct} | Actual: {actual_pct} | n={entry['count']}"
        parts.append(
            f'<circle cx="{cx_pt:.1f}" cy="{cy_pt:.1f}" r="{r}" '
            f'fill="#818cf8" fill-opacity="0.85" stroke="#a5b4fc" stroke-width="1">'
            f'<title>{tip}</title>'
            f'</circle>'
        )

    parts.append('</svg>')
    return "".join(parts)


def query_dashboard_data(db_path: str) -> dict:
    """Query all data needed for the dashboard."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    data = {}

    # Overview stats
    data["total_signals"] = conn.execute("SELECT COUNT(*) FROM signals").fetchone()[0]
    data["paper_trades"] = conn.execute("SELECT COUNT(*) FROM trades WHERE is_paper = 1").fetchone()[0]
    data["total_wagered"] = conn.execute("SELECT COALESCE(SUM(amount), 0) FROM trades").fetchone()[0]
    data["total_resolved"] = conn.execute("SELECT COUNT(*) FROM resolutions").fetchone()[0]

    # Win rate
    resolved = conn.execute("""
        SELECT r.resolution, s.recommended_side, s.estimated_prob
        FROM resolutions r
        JOIN signals s ON r.manifold_market_id = s.manifold_market_id
        WHERE s.acted_on = 1 AND r.resolution IN ('YES', 'NO')
    """).fetchall()

    if resolved:
        wins = sum(1 for r in resolved if r["resolution"] == r["recommended_side"])
        data["win_rate"] = wins / len(resolved)
        brier_scores = [(r["estimated_prob"] - (1.0 if r["resolution"] == "YES" else 0.0)) ** 2
                        for r in resolved]
        data["brier"] = sum(brier_scores) / len(brier_scores)
    else:
        data["win_rate"] = None
        data["brier"] = None

    # Avg edge
    avg_edge_row = conn.execute("SELECT AVG(edge) FROM signals").fetchone()
    data["avg_edge"] = avg_edge_row[0] if avg_edge_row[0] else 0

    # Recent signals (last 20) - join with markets to get question text
    data["signals"] = [dict(r) for r in conn.execute("""
        SELECT s.strategy, s.manifold_market_id, s.manifold_prob, s.estimated_prob,
               s.edge, s.recommended_side, s.recommended_amount, s.confidence,
               s.acted_on, s.created_at,
               COALESCE(s.question_text, m.question, s.manifold_market_id) as question
        FROM signals s
        LEFT JOIN markets m ON s.manifold_market_id = m.id AND m.platform = 'manifold'
        ORDER BY s.created_at DESC LIMIT 20
    """).fetchall()]

    # Strategy breakdown
    data["by_strategy"] = [dict(r) for r in conn.execute("""
        SELECT strategy, COUNT(*) as count, AVG(edge) as avg_edge
        FROM signals GROUP BY strategy
    """).fetchall()]

    # Pending signals
    data["pending"] = [dict(r) for r in conn.execute("""
        SELECT manifold_market_id, edge, recommended_side, recommended_amount, created_at,
               question_text
        FROM signals WHERE acted_on = 0 AND recommended_amount > 0
        ORDER BY edge DESC LIMIT 10
    """).fetchall()]

    # Get market questions for pending signals (prefer question_text; fall back to markets table)
    for p in data["pending"]:
        if p.get("question_text"):
            p["question"] = p["question_text"][:50]
        else:
            row = conn.execute(
                "SELECT question FROM markets WHERE id = ? AND platform = 'manifold'",
                (p["manifold_market_id"],)
            ).fetchone()
            p["question"] = row["question"][:50] if row else p["manifold_market_id"][:20]

    conn.close()
    return data


def query_arb_data(db_path: str) -> dict:
    """Query arbitrage dual-leg data for the dashboard."""
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    data = {"active_legs": [], "resolved_legs": [], "stats": {}}

    try:
        # Active arb legs
        data["active_legs"] = [dict(r) for r in conn.execute("""
            SELECT al.*, t.manifold_market_id, t.entry_prob as manifold_entry,
                   t.amount as manifold_amount, t.side as manifold_side,
                   COALESCE(m.question, t.manifold_market_id) as question,
                   al.created_at as leg_created
            FROM arb_legs al
            JOIN trades t ON al.trade_id = t.id
            LEFT JOIN markets m ON t.manifold_market_id = m.id AND m.platform = 'manifold'
            WHERE al.resolution IS NULL
            ORDER BY al.created_at DESC
        """).fetchall()]

        # Resolved arb legs with P&L
        data["resolved_legs"] = [dict(r) for r in conn.execute("""
            SELECT al.*, t.manifold_market_id, t.entry_prob as manifold_entry,
                   t.amount as manifold_amount, t.side as manifold_side,
                   COALESCE(m.question, t.manifold_market_id) as question,
                   r.resolution as market_resolution
            FROM arb_legs al
            JOIN trades t ON al.trade_id = t.id
            LEFT JOIN markets m ON t.manifold_market_id = m.id AND m.platform = 'manifold'
            LEFT JOIN resolutions r ON t.manifold_market_id = r.manifold_market_id
            WHERE al.resolution IS NOT NULL
            ORDER BY al.resolved_at DESC LIMIT 10
        """).fetchall()]

        # Stats
        from src.db import get_arb_performance
        data["stats"] = get_arb_performance(db_path)
    except sqlite3.OperationalError:
        # Tables don't exist yet
        data["stats"] = {"active": 0, "total_resolved": 0, "combined_pnl": 0, "arb_win_rate": None}

    conn.close()
    return data


def render_dashboard(db_path: str, balance: float = 1000) -> str:
    """Render the dashboard HTML."""
    data = query_dashboard_data(db_path)

    from src.resolver import get_calibration_data
    cal = get_calibration_data(db_path)

    # Format signal rows
    signal_rows = []
    for s in data["signals"]:
        time_str = s["created_at"][5:16].replace("T", " ") if s["created_at"] else ""
        edge_width = min(int(s["edge"] * 500), 150)
        signal_rows.append(
            f'<tr>'
            f'<td>{time_str}</td>'
            f'<td><span class="badge {s["strategy"]}">{s["strategy"]}</span></td>'
            f'<td title="{s.get("question", "")}">{s.get("question", s["manifold_market_id"])[:45]}</td>'
            f'<td>{s["manifold_prob"]:.0%}</td>'
            f'<td>{s["estimated_prob"]:.0%}</td>'
            f'<td><span class="edge-bar" style="width:{edge_width}px"></span> {s["edge"]:.1%}</td>'
            f'<td><span class="badge {s["recommended_side"].lower()}">{s["recommended_side"]}</span></td>'
            f'<td><span class="badge {(s["confidence"] or "medium").lower()}">{s["confidence"] or "?"}</span></td>'
            f'<td>M{s["recommended_amount"]:.0f}</td>'
            f'</tr>'
        )

    # Strategy rows
    strategy_rows = []
    for s in data["by_strategy"]:
        strategy_rows.append(
            f'<tr><td><span class="badge {s["strategy"]}">{s["strategy"]}</span></td>'
            f'<td>{s["count"]}</td><td>{s["avg_edge"]:.1%}</td></tr>'
        )

    # Pending rows
    pending_rows = []
    for p in data["pending"]:
        pending_rows.append(
            f'<tr><td>{p["question"]}</td>'
            f'<td>{p["edge"]:.1%}</td>'
            f'<td><span class="badge {p["recommended_side"].lower()}">{p["recommended_side"]}</span></td>'
            f'<td>M{p["recommended_amount"]:.0f}</td></tr>'
        )
    if not pending_rows:
        pending_rows.append('<tr><td colspan="4" style="color:#475569">No pending signals</td></tr>')

    # Win rate display
    if data["win_rate"] is not None:
        win_rate_display = f'{data["win_rate"]:.0%}'
        win_rate_class = "green" if data["win_rate"] > 0.5 else "red"
    else:
        win_rate_display = "—"
        win_rate_class = ""

    brier_display = f'{data["brier"]:.4f}' if data["brier"] is not None else "—"

    # Arbitrage data
    arb = query_arb_data(db_path)
    arb_stats = arb["stats"]

    arb_active_rows = []
    for a in arb["active_legs"]:
        spread = abs(a["manifold_entry"] - a["entry_price"])
        current_spread = abs(a["manifold_entry"] - (a["current_price"] or a["entry_price"]))
        age_str = a.get("leg_created", "")[:10] if a.get("leg_created") else ""
        arb_active_rows.append(
            f'<tr>'
            f'<td title="{a.get("question", "")}">{a.get("question", "")[:35]}</td>'
            f'<td>{a["manifold_entry"]:.0%}</td>'
            f'<td>{a["entry_price"]:.0%}</td>'
            f'<td><span class="badge {a["external_platform"]}">{a["external_platform"]}</span></td>'
            f'<td>{current_spread:.1%}</td>'
            f'<td>{age_str}</td>'
            f'</tr>'
        )
    if not arb_active_rows:
        arb_active_rows.append('<tr><td colspan="6" style="color:#475569">No active arb positions</td></tr>')

    arb_resolved_rows = []
    for a in arb["resolved_legs"]:
        ext_pnl = a.get("pnl") or 0
        # Estimate Manifold P&L
        m_res = a.get("market_resolution")
        if m_res and m_res == a["manifold_side"]:
            m_pnl = a["manifold_amount"] * (1 - a["manifold_entry"]) / max(a["manifold_entry"], 0.01)
        elif m_res:
            m_pnl = -a["manifold_amount"]
        else:
            m_pnl = 0
        combined = m_pnl + ext_pnl
        pnl_class = "green" if combined > 0 else "red" if combined < 0 else ""
        arb_resolved_rows.append(
            f'<tr>'
            f'<td title="{a.get("question", "")}">{a.get("question", "")[:35]}</td>'
            f'<td>{a.get("resolution", "?")}</td>'
            f'<td class="{pnl_class}">{m_pnl:+.0f}</td>'
            f'<td class="{pnl_class}">{ext_pnl:+.0f}</td>'
            f'<td class="{pnl_class}"><b>{combined:+.0f}</b></td>'
            f'</tr>'
        )
    if not arb_resolved_rows:
        arb_resolved_rows.append('<tr><td colspan="5" style="color:#475569">No resolved arb trades yet</td></tr>')

    arb_combined_pnl = f'{arb_stats.get("combined_pnl", 0):+.0f}'
    arb_pnl_class = "green" if arb_stats.get("combined_pnl", 0) > 0 else "red" if arb_stats.get("combined_pnl", 0) < 0 else ""
    arb_wr = arb_stats.get("arb_win_rate")
    arb_win_rate = f'{arb_wr:.0%}' if arb_wr is not None else "—"
    arb_wr_class = "green" if arb_wr and arb_wr > 0.5 else "red" if arb_wr and arb_wr <= 0.5 else ""

    # --- Workstream C: calibration section ---
    cal_brier_str = f'{cal["brier"]:.4f}' if cal.get("brier") is not None else "&#8212;"
    cal_ll_str = f'{cal["log_loss"]:.4f}' if cal.get("log_loss") is not None else "&#8212;"
    n_markets = cal.get("distinct_markets", 0)
    n_signals = cal.get("total", 0)
    svg_str = _reliability_svg(cal)
    calibration_section = (
        '<h3>Calibration &amp; Reliability</h3>'
        '<div class="grid" style="grid-template-columns: repeat(auto-fit, minmax(180px, 1fr)); margin-bottom: 16px;">'
        '<div class="card">'
        '<div class="label">Brier Score</div>'
        f'<div class="value">{cal_brier_str}</div>'
        '<div style="color:#64748b;font-size:11px;margin-top:4px;">0.25 = coin flip, lower = better</div>'
        '</div>'
        '<div class="card">'
        '<div class="label">Log-loss</div>'
        f'<div class="value">{cal_ll_str}</div>'
        '<div style="color:#64748b;font-size:11px;margin-top:4px;">0.693 = coin flip, lower = better</div>'
        '</div>'
        '</div>'
        f'{svg_str}'
        '<p style="color:#94a3b8;font-size:13px;margin-top:10px;margin-bottom:24px;">'
        f'<strong>Across {n_signals} signals on {n_markets} resolved markets &#8212; insufficient for statistical reliability; advisory only.</strong>'
        '</p>'
    )
    # --- end Workstream C ---

    replacements = {
        "{last_updated}": datetime.now().strftime("%H:%M:%S"),
        "{balance}": f"{balance:,.0f}",
        "{total_signals}": str(data["total_signals"]),
        "{paper_trades}": str(data["paper_trades"]),
        "{total_wagered}": f"{data['total_wagered']:,.0f}",
        "{total_resolved}": str(data["total_resolved"]),
        "{win_rate_display}": win_rate_display,
        "{win_rate_class}": win_rate_class,
        "{brier_display}": brier_display,
        "{avg_edge}": f'{data["avg_edge"]:.1%}',
        "{signals_rows}": "\n".join(signal_rows),
        "{strategy_rows}": "\n".join(strategy_rows) or '<tr><td colspan="3">No data</td></tr>',
        "{pending_rows}": "\n".join(pending_rows),
        "{arb_active}": str(arb_stats.get("active", 0)),
        "{arb_combined_pnl}": arb_combined_pnl,
        "{arb_pnl_class}": arb_pnl_class,
        "{arb_win_rate}": arb_win_rate,
        "{arb_wr_class}": arb_wr_class,
        "{arb_active_rows}": "\n".join(arb_active_rows),
        "{arb_resolved_rows}": "\n".join(arb_resolved_rows),
        "{calibration_section}": calibration_section,
    }
    html = DASHBOARD_HTML
    for key, val in replacements.items():
        html = html.replace(key, val)
    return html


class DashboardHandler(SimpleHTTPRequestHandler):
    db_path = None
    balance = 1000

    def do_GET(self):
        if self.path == "/" or self.path == "/index.html":
            html = render_dashboard(self.db_path, self.balance)
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(html.encode())
        elif self.path == "/api/data":
            data = query_dashboard_data(self.db_path)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(data, default=str).encode())
        else:
            self.send_error(404)

    def log_message(self, format, *args):
        pass  # Suppress request logs


def run_server(port: int = 8050):
    config = load_config()
    DashboardHandler.db_path = config["general"]["db_path"]

    try:
        from src.clients.manifold import ManifoldClient
        mc = ManifoldClient(api_key=config["manifold"].get("api_key", ""))
        DashboardHandler.balance = mc.get_balance()
    except Exception:
        DashboardHandler.balance = 1000

    server = HTTPServer(("localhost", port), DashboardHandler)
    print(f"Dashboard running at http://localhost:{port}")
    print("Press Ctrl+C to stop")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nDashboard stopped.")
        server.server_close()


if __name__ == "__main__":
    run_server()
