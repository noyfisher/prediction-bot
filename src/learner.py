"""Learner module — adjusts bot parameters based on historical performance."""

from src.resolver import get_calibration_data


def suggest_adjustments(db_path: str, current_config: dict) -> dict:
    """Analyze performance and suggest config adjustments.

    Returns a dict of suggested changes with reasons.
    """
    cal = get_calibration_data(db_path)
    suggestions = {}

    if cal["total"] < 10:
        return {"message": f"Only {cal['total']} resolved markets. Need at least 10 for meaningful adjustments."}

    # 1. Edge threshold adjustment
    by_edge = cal.get("by_edge", {})
    current_research_edge = current_config.get("research", {}).get("min_edge", 0.05)
    current_arb_edge = current_config.get("arbitrage", {}).get("min_edge", 0.07)

    # If low-edge trades are losing, suggest raising threshold
    low = by_edge.get("low", {})
    if low.get("total", 0) >= 5 and low.get("win_rate", 0.5) < 0.45:
        suggestions["research_min_edge"] = {
            "current": current_research_edge,
            "suggested": 0.08,
            "reason": f"Low-edge trades (<7%) have {low['win_rate']:.0%} win rate. "
                      f"Raising minimum edge to filter out noise.",
        }

    # If high-edge trades are profitable, could lower threshold slightly
    high = by_edge.get("high", {})
    if high.get("total", 0) >= 5 and high.get("win_rate", 0) > 0.65:
        medium = by_edge.get("medium", {})
        if medium.get("total", 0) >= 5 and medium.get("win_rate", 0) > 0.55:
            suggestions["edge_note"] = {
                "reason": f"Medium and high edge trades are profitable "
                          f"(medium: {medium['win_rate']:.0%}, high: {high['win_rate']:.0%}). "
                          f"Current thresholds are working well.",
            }

    # 2. Kelly fraction adjustment
    current_kelly = current_config.get("risk", {}).get("kelly_fraction", 0.25)
    if cal["brier"] < 0.20 and cal["win_rate"] > 0.55 and cal["total"] >= 20:
        suggestions["kelly_fraction"] = {
            "current": current_kelly,
            "suggested": min(current_kelly + 0.05, 0.5),
            "reason": f"Strong calibration (Brier {cal['brier']:.3f}, "
                      f"win rate {cal['win_rate']:.0%}). "
                      f"Can increase Kelly fraction slightly for more aggressive sizing.",
        }
    elif cal["brier"] > 0.30 and cal["total"] >= 15:
        suggestions["kelly_fraction"] = {
            "current": current_kelly,
            "suggested": max(current_kelly - 0.05, 0.10),
            "reason": f"Poor calibration (Brier {cal['brier']:.3f}). "
                      f"Reducing Kelly fraction to limit losses while we improve.",
        }

    # 3. Strategy allocation
    by_strategy = cal.get("by_strategy", {})
    if len(by_strategy) >= 2:
        strat_perfs = {s: d["win_rate"] for s, d in by_strategy.items() if d["total"] >= 5}
        if strat_perfs:
            best = max(strat_perfs, key=strat_perfs.get)
            worst = min(strat_perfs, key=strat_perfs.get)
            if strat_perfs[best] - strat_perfs[worst] > 0.15:
                suggestions["strategy_allocation"] = {
                    "best_strategy": best,
                    "best_win_rate": strat_perfs[best],
                    "worst_strategy": worst,
                    "worst_win_rate": strat_perfs[worst],
                    "reason": f"{best} strategy ({strat_perfs[best]:.0%} win rate) is "
                              f"significantly outperforming {worst} ({strat_perfs[worst]:.0%}). "
                              f"Consider allocating more markets to {best}.",
                }

    # 4. Overconfidence/underconfidence adjustment
    buckets = cal.get("buckets", {})
    overconfident_count = 0
    underconfident_count = 0
    for label, data in buckets.items():
        if data["count"] >= 3:
            low = int(label.split("-")[0])
            expected = (low + 5) / 100.0
            actual = data["actual_rate"]
            if actual < expected - 0.10:
                overconfident_count += 1
            elif actual > expected + 0.10:
                underconfident_count += 1

    if overconfident_count > underconfident_count and overconfident_count >= 2:
        suggestions["calibration_bias"] = {
            "bias": "overconfident",
            "reason": f"Model is overconfident in {overconfident_count} probability buckets. "
                      f"The system prompt will be adjusted to push estimates toward 50%.",
        }
    elif underconfident_count > overconfident_count and underconfident_count >= 2:
        suggestions["calibration_bias"] = {
            "bias": "underconfident",
            "reason": f"Model is underconfident in {underconfident_count} probability buckets. "
                      f"The system prompt will encourage more decisive estimates.",
        }

    # 5. Domain-specific calibration analysis
    by_category = cal.get("by_category", {})
    biased_cats = []
    for cat, data in by_category.items():
        if data["total"] >= 5 and data.get("bias") and data["bias"] != "calibrated":
            biased_cats.append(
                f"{cat}: {data['bias']} by {abs(data.get('mean_signed_error', 0)):.0%} "
                f"(Brier {data['avg_brier']:.3f}, n={data['total']})"
            )
    if biased_cats:
        suggestions["domain_calibration"] = {
            "reason": f"Domain-specific biases detected (auto-injected into prompts): "
                      + "; ".join(biased_cats),
        }

    return suggestions


def format_suggestions(suggestions: dict) -> str:
    """Format adjustment suggestions as readable text."""
    if "message" in suggestions:
        return suggestions["message"]

    if not suggestions:
        return "No adjustments suggested. Current parameters are performing well."

    lines = ["# Learning Suggestions", ""]
    for key, data in suggestions.items():
        if isinstance(data, dict) and "reason" in data:
            lines.append(f"## {key.replace('_', ' ').title()}")
            if "current" in data and "suggested" in data:
                lines.append(f"  Current: {data['current']}")
                lines.append(f"  Suggested: {data['suggested']}")
            lines.append(f"  Reason: {data['reason']}")
            lines.append("")

    return "\n".join(lines)
