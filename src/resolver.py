"""Resolution tracker — checks if markets we bet on have resolved and records outcomes."""

import math
from datetime import datetime

from src.clients.manifold import ManifoldClient
from src.db import get_db, get_open_arb_legs, resolve_arb_leg, update_arb_leg_price, save_arb_snapshot


def check_resolutions(client: ManifoldClient, db_path: str) -> dict:
    """Check all traded markets for resolutions. Returns summary."""
    summary = {"checked": 0, "newly_resolved": 0, "results": []}

    with get_db(db_path) as conn:
        # Get all markets we have trades on that aren't yet in resolutions table
        unresolved = conn.execute("""
            SELECT DISTINCT t.manifold_market_id, s.estimated_prob, s.recommended_side, s.strategy
            FROM trades t
            JOIN signals s ON t.signal_id = s.id
            WHERE t.manifold_market_id NOT IN (SELECT manifold_market_id FROM resolutions)
        """).fetchall()

    summary["checked"] = len(unresolved)

    for row in unresolved:
        market_id = row["manifold_market_id"]
        market = client.get_market(market_id)
        if market is None:
            continue

        raw = market.raw_json or {}
        is_resolved = raw.get("isResolved", False)

        if not is_resolved:
            continue

        resolution = raw.get("resolution", "").upper()
        if resolution not in ("YES", "NO"):
            resolution = "N/A"

        resolved_at = raw.get("resolutionTime", datetime.utcnow().isoformat())
        if isinstance(resolved_at, (int, float)):
            resolved_at = datetime.utcfromtimestamp(resolved_at / 1000).isoformat()

        final_prob = raw.get("resolutionProbability") or market.probability

        with get_db(db_path) as conn:
            conn.execute(
                """INSERT INTO resolutions
                   (manifold_market_id, resolution, resolved_at, our_estimated_prob, final_prob, created_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (market_id, resolution, resolved_at, row["estimated_prob"],
                 final_prob, datetime.utcnow().isoformat()),
            )

        # Determine if we were right
        our_side = row["recommended_side"]
        won = (resolution == our_side)

        summary["newly_resolved"] += 1
        summary["results"].append({
            "market_id": market_id,
            "question": market.question[:60],
            "resolution": resolution,
            "our_side": our_side,
            "our_prob": row["estimated_prob"],
            "strategy": row["strategy"],
            "won": won,
        })

    return summary


def get_calibration_data(db_path: str) -> dict:
    """Compute calibration stats from resolved markets for feedback loop.

    Returns buckets of predicted probability vs actual outcome rate,
    plus overall accuracy stats.
    """
    with get_db(db_path) as conn:
        resolved = conn.execute("""
            SELECT r.resolution, s.estimated_prob, s.recommended_side,
                   s.strategy, s.edge, s.confidence,
                   COALESCE(m.category, 'unknown') as category
            FROM resolutions r
            JOIN signals s ON r.manifold_market_id = s.manifold_market_id
            LEFT JOIN markets m ON r.manifold_market_id = m.id AND m.platform = 'manifold'
            WHERE s.acted_on = 1 AND r.resolution IN ('YES', 'NO')
        """).fetchall()
        distinct_markets = conn.execute("""
            SELECT COUNT(DISTINCT r.manifold_market_id)
            FROM resolutions r
            JOIN signals s ON r.manifold_market_id = s.manifold_market_id
            WHERE s.acted_on = 1 AND r.resolution IN ('YES', 'NO')
        """).fetchone()[0]

    if not resolved:
        return {
            "total": 0,
            "distinct_markets": 0,
            "buckets": {},
            "overall": {},
            "by_strategy": {},
            "brier": None,
            "log_loss": None,
            "reliability": [],
        }

    # Overall stats
    total = len(resolved)
    wins = sum(1 for r in resolved if
               (r["resolution"] == "YES" and r["recommended_side"] == "YES") or
               (r["resolution"] == "NO" and r["recommended_side"] == "NO"))
    win_rate = wins / total

    # Brier score
    brier_scores = []
    for r in resolved:
        outcome = 1.0 if r["resolution"] == "YES" else 0.0
        brier_scores.append((r["estimated_prob"] - outcome) ** 2)
    brier = sum(brier_scores) / len(brier_scores)

    # Log-loss (clipped to avoid log(0))
    EPS = 1e-15

    def _clip(p):
        return min(1 - EPS, max(EPS, p))

    ll = []
    for r in resolved:
        outcome = 1.0 if r["resolution"] == "YES" else 0.0
        p = _clip(r["estimated_prob"])
        ll.append(-(outcome * math.log(p) + (1 - outcome) * math.log(1 - p)))
    log_loss = sum(ll) / len(ll)

    # Calibration buckets (deciles)
    buckets = {}
    for r in resolved:
        prob = r["estimated_prob"]
        bucket = int(prob * 10) * 10  # 0, 10, 20, ..., 90
        bucket = min(bucket, 90)
        bucket_label = f"{bucket}-{bucket + 10}%"

        if bucket_label not in buckets:
            buckets[bucket_label] = {"count": 0, "yes_count": 0}
        buckets[bucket_label]["count"] += 1
        if r["resolution"] == "YES":
            buckets[bucket_label]["yes_count"] += 1

    for label, data in buckets.items():
        data["actual_rate"] = data["yes_count"] / data["count"]

    # Reliability-diagram data: (decile midpoint, actual rate, count)
    # Derived from the existing buckets dict — no second binning pass.
    # Empty deciles are omitted; only populated bins produce entries.
    reliability = []
    for bucket_low in range(0, 100, 10):
        label = f"{bucket_low}-{bucket_low + 10}%"
        b = buckets.get(label)
        midpoint = (bucket_low + 5) / 100.0
        if b:
            reliability.append({
                "midpoint": midpoint,
                "actual": b["actual_rate"],
                "count": b["count"],
            })

    # By strategy
    by_strategy = {}
    for r in resolved:
        strat = r["strategy"]
        if strat not in by_strategy:
            by_strategy[strat] = {"total": 0, "wins": 0, "brier_scores": [], "edges": []}
        by_strategy[strat]["total"] += 1
        by_strategy[strat]["edges"].append(r["edge"])
        outcome = 1.0 if r["resolution"] == "YES" else 0.0
        by_strategy[strat]["brier_scores"].append((r["estimated_prob"] - outcome) ** 2)
        if (r["resolution"] == r["recommended_side"]):
            by_strategy[strat]["wins"] += 1

    for strat, data in by_strategy.items():
        data["win_rate"] = data["wins"] / data["total"]
        data["avg_brier"] = sum(data["brier_scores"]) / len(data["brier_scores"])
        data["avg_edge"] = sum(data["edges"]) / len(data["edges"])

    # By edge size
    by_edge = {"low": {"total": 0, "wins": 0}, "medium": {"total": 0, "wins": 0}, "high": {"total": 0, "wins": 0}}
    for r in resolved:
        if r["edge"] < 0.07:
            bucket = "low"
        elif r["edge"] < 0.12:
            bucket = "medium"
        else:
            bucket = "high"
        by_edge[bucket]["total"] += 1
        if r["resolution"] == r["recommended_side"]:
            by_edge[bucket]["wins"] += 1

    for bucket, data in by_edge.items():
        data["win_rate"] = data["wins"] / data["total"] if data["total"] > 0 else 0

    # By category (domain-specific calibration — Le 2026 shows 14.6% of variance)
    by_category = {}
    for r in resolved:
        cat = r["category"] or "unknown"
        if cat not in by_category:
            by_category[cat] = {"total": 0, "wins": 0, "brier_scores": [],
                                "signed_errors": []}
        by_category[cat]["total"] += 1
        outcome = 1.0 if r["resolution"] == "YES" else 0.0
        by_category[cat]["brier_scores"].append((r["estimated_prob"] - outcome) ** 2)
        # Signed error: positive = underconfident, negative = overconfident
        by_category[cat]["signed_errors"].append(outcome - r["estimated_prob"])
        if r["resolution"] == r["recommended_side"]:
            by_category[cat]["wins"] += 1

    for cat, data in by_category.items():
        data["win_rate"] = data["wins"] / data["total"]
        data["avg_brier"] = sum(data["brier_scores"]) / len(data["brier_scores"])
        data["mean_signed_error"] = sum(data["signed_errors"]) / len(data["signed_errors"])
        if data["mean_signed_error"] > 0.05:
            data["bias"] = "underconfident"
        elif data["mean_signed_error"] < -0.05:
            data["bias"] = "overconfident"
        else:
            data["bias"] = "calibrated"

    return {
        "total": total,
        "distinct_markets": distinct_markets,
        "win_rate": win_rate,
        "brier": brier,
        "log_loss": log_loss,
        "reliability": reliability,
        "buckets": buckets,
        "overall": {"total": total, "wins": wins, "win_rate": win_rate, "brier": brier,
                    "log_loss": log_loss},
        "by_strategy": by_strategy,
        "by_edge": by_edge,
        "by_category": by_category,
    }


def format_calibration_report(cal: dict) -> str:
    """Format calibration data as a readable report."""
    if cal["total"] == 0:
        return "No resolved markets yet. Need more data to generate calibration report."

    lines = [
        "# Calibration & Learning Report",
        "",
        f"## Overall ({cal['total']} resolved markets)",
        f"  Win rate: {cal['win_rate']:.0%} ({cal['overall']['wins']}/{cal['total']})",
        f"  Brier score: {cal['brier']:.4f} (0.25 = coin flip, lower = better)",
        f"  Log-loss: {cal['log_loss']:.4f} (0.693 = coin flip, lower = better)",
        "",
    ]

    # Strategy comparison
    if cal["by_strategy"]:
        lines.append("## Strategy Performance")
        for strat, data in cal["by_strategy"].items():
            lines.append(f"  **{strat}**: {data['win_rate']:.0%} win rate, "
                         f"Brier {data['avg_brier']:.4f}, "
                         f"avg edge {data['avg_edge']:.1%} "
                         f"({data['total']} markets)")
        lines.append("")

    # Edge size performance
    if cal["by_edge"]:
        lines.append("## Performance by Edge Size")
        labels = {"low": "<7%", "medium": "7-12%", "high": ">12%"}
        for bucket, data in cal["by_edge"].items():
            if data["total"] > 0:
                lines.append(f"  Edge {labels[bucket]}: {data['win_rate']:.0%} "
                             f"({data['wins']}/{data['total']})")
        lines.append("")

    # Category performance
    if cal.get("by_category"):
        lines.append("## Performance by Category")
        for cat, data in sorted(cal["by_category"].items(), key=lambda x: -x[1]["total"]):
            if data["total"] >= 3:
                bias_label = f" ({data['bias']})" if data.get("bias") != "calibrated" else ""
                lines.append(f"  **{cat}**: {data['win_rate']:.0%} win rate, "
                             f"Brier {data['avg_brier']:.4f}{bias_label} "
                             f"({data['total']} markets)")
        lines.append("")

    # Calibration curve
    if cal["buckets"]:
        lines.append("## Calibration Curve (predicted vs actual)")
        lines.append(f"  {'Predicted':>12} {'Actual':>10} {'Count':>7}")
        lines.append("  " + "-" * 32)
        for label in sorted(cal["buckets"].keys()):
            data = cal["buckets"][label]
            lines.append(f"  {label:>12} {data['actual_rate']:>9.0%} {data['count']:>7}")

    return "\n".join(lines)


def check_external_resolutions(poly_client, kalshi_client, db_path: str,
                               predictit_client=None, metaculus_client=None) -> dict:
    """Check all open arb legs for external market resolutions."""
    summary = {"checked": 0, "resolved": 0, "total_pnl": 0.0}
    open_legs = get_open_arb_legs(db_path)
    summary["checked"] = len(open_legs)

    for leg in open_legs:
        platform = leg["external_platform"]
        market_id = leg["external_market_id"]

        # Fetch external market
        if platform == "polymarket":
            market = poly_client.get_market(market_id)
        elif platform == "kalshi":
            market = kalshi_client.get_market(market_id)
        elif platform == "predictit" and predictit_client:
            market = predictit_client.get_market(market_id)
        elif platform == "metaculus" and metaculus_client:
            market = metaculus_client.get_market(market_id)
        else:
            continue

        if market is None:
            continue

        raw = market.raw_json or {}

        # Check resolution status
        resolution = None
        if platform == "polymarket":
            if not raw.get("active", True) and raw.get("closed", False):
                # Polymarket resolved — determine YES/NO from final price
                if market.probability >= 0.95:
                    resolution = "YES"
                elif market.probability <= 0.05:
                    resolution = "NO"
        elif platform == "kalshi":
            status = raw.get("status", "")
            if status in ("settled", "finalized"):
                result = raw.get("result", "").lower()
                if result in ("yes", "no"):
                    resolution = result.upper()
        elif platform == "predictit":
            contract = raw.get("_contract", {})
            c_status = contract.get("status", "") if contract else raw.get("status", "")
            if c_status in ("Closed",):
                if market.probability >= 0.95:
                    resolution = "YES"
                elif market.probability <= 0.05:
                    resolution = "NO"
        elif platform == "metaculus":
            q_resolution = raw.get("resolution")
            if q_resolution is not None:
                if q_resolution == 1.0 or q_resolution is True:
                    resolution = "YES"
                elif q_resolution == 0.0 or q_resolution is False:
                    resolution = "NO"

        if resolution:
            # Compute P&L for the simulated external leg
            our_side = leg["side"]
            won = (resolution == our_side)
            if won:
                pnl = leg["simulated_amount"] * (1 - leg["entry_price"]) / max(leg["entry_price"], 0.01)
            else:
                pnl = -leg["simulated_amount"]

            resolve_arb_leg(db_path, leg["id"], resolution, pnl)
            summary["resolved"] += 1
            summary["total_pnl"] += pnl
        else:
            # Update current price
            update_arb_leg_price(db_path, leg["id"], market.probability)

    return summary


def update_arb_convergence(poly_client, kalshi_client, manifold_client, db_path: str,
                           predictit_client=None, metaculus_client=None) -> int:
    """Update convergence snapshots for all open arb positions."""
    open_legs = get_open_arb_legs(db_path)
    updated = 0

    for leg in open_legs:
        # Fetch current Manifold price
        manifold_market = manifold_client.get_market(leg["manifold_market_id"])
        if manifold_market is None:
            continue

        # Fetch current external price
        platform = leg["external_platform"]
        if platform == "polymarket":
            ext_market = poly_client.get_market(leg["external_market_id"])
        elif platform == "kalshi":
            ext_market = kalshi_client.get_market(leg["external_market_id"])
        elif platform == "predictit" and predictit_client:
            ext_market = predictit_client.get_market(leg["external_market_id"])
        elif platform == "metaculus" and metaculus_client:
            ext_market = metaculus_client.get_market(leg["external_market_id"])
        else:
            continue

        if ext_market is None:
            continue

        save_arb_snapshot(
            db_path,
            trade_id=leg["trade_id"],
            manifold_price=manifold_market.probability,
            external_price=ext_market.probability,
        )
        update_arb_leg_price(db_path, leg["id"], ext_market.probability)
        updated += 1

    return updated
