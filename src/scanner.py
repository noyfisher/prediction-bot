from datetime import datetime, date

import os

from src.clients.kalshi import KalshiClient
from src.clients.manifold import ManifoldClient
from src.clients.metaculus import MetaculusClient
from src.clients.polymarket import PolymarketClient
from src.clients.predictit import PredictItClient
from src.config import load_config
from src.db import (
    init_db, save_markets, save_signal, get_open_positions_count,
    get_daily_wagered, get_category_positions, save_market_snapshots,
)
from src.market_filter import MarketFilter
from src.matcher import find_matches_grouped
from src.models import Signal
from src.resolver import check_resolutions, get_calibration_data, check_external_resolutions, update_arb_convergence
from src.risk import check_risk
from src.strategies.arbitrage import ArbitrageStrategy
from src.strategies.ensemble import EnsembleEvaluator
from src.strategies.research import ResearchStrategy


def run_scan(config: dict = None) -> dict:
    """Run a full scan across all strategies. Returns a summary dict."""
    if config is None:
        config = load_config()

    db_path = config["general"]["db_path"]
    init_db(db_path)
    now = datetime.utcnow().isoformat()

    summary = {
        "timestamp": now,
        "markets_fetched": {},
        "matches_found": 0,
        "signals": [],
        "errors": [],
    }

    # --- Check resolutions first (learning loop) ---
    print("Checking for resolved markets...")
    try:
        mc_resolver = ManifoldClient(
            api_key=config["manifold"].get("api_key", ""),
            base_url=config["manifold"]["base_url"],
            rate_limit=config["manifold"]["rate_limit"],
        )
        res_summary = check_resolutions(mc_resolver, db_path)
        if res_summary["newly_resolved"] > 0:
            print(f"  {res_summary['newly_resolved']} markets newly resolved!")
            for r in res_summary["results"]:
                status = "WIN" if r["won"] else "LOSS"
                print(f"    [{status}] {r['question']} — resolved {r['resolution']}, "
                      f"we said {r['our_side']}")
            summary["resolutions"] = res_summary
        else:
            print(f"  Checked {res_summary['checked']} markets, none resolved yet")
    except Exception as e:
        print(f"  Resolution check error: {e}")

    # --- Check external arbitrage legs ---
    try:
        pc_resolver = PolymarketClient(
            base_url=config["polymarket"]["base_url"],
            rate_limit=config["polymarket"]["rate_limit"],
        )
        kc_resolver = KalshiClient(
            base_url=config["kalshi"]["base_url"],
            rate_limit=config["kalshi"]["rate_limit"],
        )
        pic_resolver = PredictItClient(
            base_url=config.get("predictit", {}).get("base_url", "https://www.predictit.org/api"),
            rate_limit=config.get("predictit", {}).get("rate_limit", 10),
        )
        mtc_resolver = MetaculusClient(
            api_token=os.environ.get("METACULUS_API_TOKEN", ""),
            base_url=config.get("metaculus", {}).get("base_url", "https://www.metaculus.com/api2"),
        )
        ext_summary = check_external_resolutions(
            pc_resolver, kc_resolver, db_path,
            predictit_client=pic_resolver, metaculus_client=mtc_resolver,
        )
        if ext_summary["resolved"] > 0:
            print(f"  {ext_summary['resolved']} arb legs resolved, "
                  f"P&L: {ext_summary['total_pnl']:+.0f}")
        summary["external_resolutions"] = ext_summary
        updated = update_arb_convergence(
            pc_resolver, kc_resolver, mc_resolver, db_path,
            predictit_client=pic_resolver, metaculus_client=mtc_resolver,
        )
        if updated > 0:
            print(f"  Updated convergence for {updated} arb positions")
    except Exception as e:
        summary["errors"].append(f"External arb check: {e}")

    # --- Load calibration data for feedback loop ---
    calibration = get_calibration_data(db_path)
    if calibration["total"] > 0:
        print(f"  Calibration data: {calibration['total']} resolved, "
              f"win rate {calibration['win_rate']:.0%}, "
              f"Brier {calibration['brier']:.4f}")
    summary["calibration"] = calibration

    # --- Fetch markets from all platforms ---
    print("\nFetching markets...")

    mc = ManifoldClient(
        api_key=config["manifold"].get("api_key", ""),
        base_url=config["manifold"]["base_url"],
        rate_limit=config["manifold"]["rate_limit"],
    )
    try:
        fetch_strategies = config["manifold"].get(
            "fetch_strategies", [{"sort": "liquidity", "limit": 1000}]
        )
        seen = {}
        for strategy in fetch_strategies:
            try:
                batch = mc.search_markets(
                    sort=strategy["sort"], limit=strategy.get("limit", 500)
                )
                for m in batch:
                    if m.id not in seen:
                        seen[m.id] = m
                print(f"  Manifold ({strategy['sort']}): {len(batch)} fetched, "
                      f"{len(seen)} unique total")
            except Exception as e:
                print(f"  Manifold ({strategy['sort']}) error: {e}")
                summary["errors"].append(f"Manifold {strategy['sort']} fetch: {e}")
        manifold_markets = list(seen.values())
        save_markets(db_path, manifold_markets, now)
        summary["markets_fetched"]["manifold"] = len(manifold_markets)
        print(f"  Manifold total: {len(manifold_markets)} unique markets")
    except Exception as e:
        summary["errors"].append(f"Manifold fetch error: {e}")
        manifold_markets = []
        print(f"  Manifold error: {e}")

    pc = PolymarketClient(
        base_url=config["polymarket"]["base_url"],
        rate_limit=config["polymarket"]["rate_limit"],
    )
    try:
        poly_markets = pc.get_active_markets(limit=config["polymarket"].get("max_markets", 1000))
        save_markets(db_path, poly_markets, now)
        summary["markets_fetched"]["polymarket"] = len(poly_markets)
        print(f"  Polymarket: {len(poly_markets)} markets")
    except Exception as e:
        summary["errors"].append(f"Polymarket fetch error: {e}")
        poly_markets = []
        print(f"  Polymarket error: {e}")

    kc = KalshiClient(
        base_url=config["kalshi"]["base_url"],
        rate_limit=config["kalshi"]["rate_limit"],
    )
    try:
        kalshi_markets = kc.get_active_markets(limit=config["kalshi"].get("max_markets", 1000))
        save_markets(db_path, kalshi_markets, now)
        summary["markets_fetched"]["kalshi"] = len(kalshi_markets)
        print(f"  Kalshi: {len(kalshi_markets)} markets")
    except Exception as e:
        summary["errors"].append(f"Kalshi fetch error: {e}")
        kalshi_markets = []
        print(f"  Kalshi error: {e}")

    # PredictIt (no auth required)
    pi_config = config.get("predictit", {})
    pic = PredictItClient(
        base_url=pi_config.get("base_url", "https://www.predictit.org/api"),
        rate_limit=pi_config.get("rate_limit", 10),
    )
    try:
        predictit_markets = pic.get_active_markets(limit=pi_config.get("max_markets", 500))
        save_markets(db_path, predictit_markets, now)
        summary["markets_fetched"]["predictit"] = len(predictit_markets)
        print(f"  PredictIt: {len(predictit_markets)} markets")
    except Exception as e:
        summary["errors"].append(f"PredictIt fetch error: {e}")
        predictit_markets = []
        print(f"  PredictIt error: {e}")

    # Metaculus (requires API token)
    metaculus_token = os.environ.get("METACULUS_API_TOKEN", "")
    mc_config = config.get("metaculus", {})
    mtc = MetaculusClient(
        api_token=metaculus_token,
        base_url=mc_config.get("base_url", "https://www.metaculus.com/api2"),
        rate_limit=mc_config.get("rate_limit", 20),
    )
    try:
        metaculus_markets = mtc.get_active_markets(limit=mc_config.get("max_markets", 200))
        if metaculus_markets:
            save_markets(db_path, metaculus_markets, now)
            summary["markets_fetched"]["metaculus"] = len(metaculus_markets)
            print(f"  Metaculus: {len(metaculus_markets)} markets")
        elif not metaculus_token:
            print("  Metaculus: skipped (no METACULUS_API_TOKEN)")
    except Exception as e:
        summary["errors"].append(f"Metaculus fetch error: {e}")
        metaculus_markets = []
        print(f"  Metaculus error: {e}")

    # --- Arbitrage strategy ---
    print("\nRunning arbitrage strategy...")
    arb_config = config.get("arbitrage", {})

    external_by_platform = {}
    if poly_markets:
        external_by_platform["polymarket"] = poly_markets
    if kalshi_markets:
        external_by_platform["kalshi"] = kalshi_markets
    if predictit_markets:
        external_by_platform["predictit"] = predictit_markets
    if metaculus_markets:
        external_by_platform["metaculus"] = metaculus_markets

    grouped_matches = find_matches_grouped(
        manifold_markets, external_by_platform,
        threshold=arb_config.get("match_threshold", 0.75),
        manual_overrides=config.get("matching", {}).get("manual_overrides"),
    )

    total_match_count = sum(len(v) for v in grouped_matches.values())
    summary["matches_found"] = len(grouped_matches)
    print(f"  Found {len(grouped_matches)} matched markets "
          f"({total_match_count} total cross-platform matches)")

    arb_strategy = ArbitrageStrategy(config=arb_config)
    arb_signals = arb_strategy.evaluate_grouped(grouped_matches)
    print(f"  Generated {len(arb_signals)} arbitrage signals")

    # --- Research / Ensemble strategy ---
    research_config = config.get("research", {})
    api_key = config.get("anthropic_api_key", "")
    use_ensemble = research_config.get("use_ensemble", False)

    if use_ensemble:
        print("\nRunning ensemble strategy (3 agents)...")
    else:
        print("\nRunning research strategy...")

    if api_key:
        matched_ids = set(grouped_matches.keys())
        unmatched = [m for m in manifold_markets if m.id not in matched_ids]
        max_research = research_config.get("max_markets_per_scan", 5)

        # Market quality filter (shadow mode by default)
        filter_config = config.get("market_filter", {})
        market_filter = MarketFilter(filter_config)
        try:
            ranked = market_filter.score_and_rank(unmatched)
            top_markets = [sm.market for sm in ranked[:max_research]]
        except Exception as e:
            print(f"  Filter error, using unranked: {e}")
            top_markets = unmatched[:max_research]

        research_signals = []
        temp_range = research_config.get("temperature_range", [0.0, 0.5])

        if use_ensemble:
            evaluator = EnsembleEvaluator(
                api_key=api_key,
                config=research_config,
                calibration_data=calibration,
            )
        else:
            evaluator = ResearchStrategy(
                api_key=api_key,
                model=research_config.get("model", "claude-sonnet-4-20250514"),
                min_edge=research_config.get("min_edge", 0.05),
                temperature=research_config.get("temperature", 0.0),
                calibration_data=calibration,
                num_calls=research_config.get("num_calls", 1),
                trim_count=research_config.get("trim_count", 0),
                temperature_range=tuple(temp_range),
            )

        for market in top_markets:
            label = "Ensemble" if use_ensemble else "Researching"
            print(f"  {label}: {market.question[:60]}...")
            try:
                signal = evaluator.evaluate(market)
            except Exception as e:
                print(f"    Error: {e}")
                if use_ensemble:
                    # Fallback to single-agent
                    print(f"    Falling back to single agent...")
                    fallback = ResearchStrategy(
                        api_key=api_key,
                        model=research_config.get("model", "claude-sonnet-4-20250514"),
                        min_edge=research_config.get("min_edge", 0.05),
                        calibration_data=calibration,
                        num_calls=research_config.get("num_calls", 1),
                        trim_count=research_config.get("trim_count", 0),
                        temperature_range=tuple(temp_range),
                    )
                    signal = fallback.evaluate(market)
                else:
                    signal = None

            if signal:
                research_signals.append(signal)
                print(f"    -> Signal! Edge={signal.edge:.1%}, Side={signal.recommended_side}, "
                      f"Confidence={signal.confidence}")
            else:
                print(f"    -> No edge found")
    else:
        research_signals = []
        summary["errors"].append("ANTHROPIC_API_KEY not set, skipping research strategy")
        print("  Skipped (no API key)")

    # --- Risk checks and sizing ---
    # Save market snapshots for trend analysis
    try:
        all_fetched = manifold_markets + poly_markets + kalshi_markets
        save_market_snapshots(db_path, all_fetched, now)
    except Exception as e:
        print(f"  Snapshot save error: {e}")

    print("\nRunning risk checks...")
    all_signals = arb_signals + research_signals
    open_positions = get_open_positions_count(db_path)
    daily_wagered = get_daily_wagered(db_path, date.today().isoformat())
    category_positions = get_category_positions(db_path)

    try:
        bankroll = mc.get_balance() if config["manifold"].get("api_key") else 1000
    except Exception:
        bankroll = 1000

    # Log prediction gate status
    min_preds = config.get("risk", {}).get("min_predictions_for_trading", 20)
    if config.get("risk", {}).get("brier_tiered_kelly", False):
        cal_total = calibration.get("total", 0) if calibration else 0
        if cal_total < min_preds:
            print(f"  NOTE: Only {cal_total} resolved predictions "
                  f"(need {min_preds}). All trades will be paper-only.")
        elif calibration:
            tier_kelly = None
            from src.risk import brier_tiered_kelly
            tier_kelly = brier_tiered_kelly(calibration["brier"], cal_total, min_preds)
            print(f"  Brier-tiered Kelly: {tier_kelly:.0%} "
                  f"(Brier={calibration['brier']:.3f}, n={cal_total})")

    for signal in all_signals:
        risk_result = check_risk(signal, config, open_positions, daily_wagered, bankroll,
                                 category_positions=category_positions,
                                 calibration_data=calibration)
        if risk_result.allowed:
            signal.recommended_amount = risk_result.bet_size
        signal_id = save_signal(db_path, signal)

        summary["signals"].append({
            "id": signal_id,
            "strategy": signal.strategy,
            "question": signal.market.question[:80],
            "manifold_prob": signal.market.probability,
            "estimated_prob": signal.estimated_prob,
            "edge": signal.edge,
            "side": signal.recommended_side,
            "bet_size": signal.recommended_amount,
            "risk_ok": risk_result.allowed,
            "risk_reason": risk_result.reason,
            "confidence": signal.confidence,
        })

    print(f"\nScan complete: {len(summary['signals'])} total signals")
    return summary


def format_summary(summary: dict) -> str:
    """Format scan summary as a readable table."""
    lines = [
        f"# Scan Results — {summary['timestamp'][:19]}",
        "",
        "## Markets Fetched",
    ]
    for platform, count in summary["markets_fetched"].items():
        lines.append(f"  - {platform}: {count}")
    lines.append(f"  - Cross-platform matches: {summary['matches_found']}")

    if summary["errors"]:
        lines.append("\n## Errors")
        for err in summary["errors"]:
            lines.append(f"  - {err}")

    if summary["signals"]:
        lines.append("\n## Opportunities")
        lines.append(f"{'Strategy':<10} {'Question':<50} {'Market':>7} {'Ours':>7} {'Edge':>6} {'Side':>4} {'Bet':>6} {'Risk':>12}")
        lines.append("-" * 110)
        for s in sorted(summary["signals"], key=lambda x: x["edge"], reverse=True):
            risk_status = "OK" if s["risk_ok"] else s["risk_reason"][:12]
            lines.append(
                f"{s['strategy']:<10} {s['question'][:50]:<50} "
                f"{s['manifold_prob']:>6.0%} {s['estimated_prob']:>6.0%} "
                f"{s['edge']:>5.1%} {s['side']:>4} "
                f"M{s['bet_size']:>5.0f} {risk_status:>12}"
            )
    else:
        lines.append("\n## No opportunities found this scan.")

    return "\n".join(lines)


if __name__ == "__main__":
    config = load_config()
    summary = run_scan(config)
    print("\n" + format_summary(summary))
