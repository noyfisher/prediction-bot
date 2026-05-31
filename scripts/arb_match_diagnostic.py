"""Arbitrage matching diagnostic — read-only report on bot.db.

Purpose: determine whether the ~2-match scarcity is due to corpus-overlap
(genuinely different questions across platforms) or fuzzy-precision issues.

Usage:
    python scripts/arb_match_diagnostic.py
    python -m scripts.arb_match_diagnostic
    python scripts/arb_match_diagnostic.py --threshold 0.70 --limit 50
"""

import argparse
import sqlite3
import sys
from pathlib import Path

# Make src importable when running as a script
PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from src.matcher import adaptive_similarity, normalize_question
from src.models import Market


def _load_markets(db_path: str) -> tuple[list[Market], dict[str, list[Market]]]:
    """Load Manifold markets and external markets from bot.db. Read-only."""
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    cursor = conn.cursor()

    cursor.execute(
        "SELECT id, platform, question, probability, volume, liquidity, "
        "close_date, slug, category FROM markets WHERE platform = 'manifold'"
    )
    manifold_rows = cursor.fetchall()

    cursor.execute(
        "SELECT id, platform, question, probability, volume, liquidity, "
        "close_date, slug, category FROM markets WHERE platform != 'manifold'"
    )
    external_rows = cursor.fetchall()
    conn.close()

    def _to_market(row) -> Market:
        return Market(
            id=row["id"],
            platform=row["platform"],
            question=row["question"] or "",
            probability=row["probability"] or 0.0,
            volume=row["volume"] or 0.0,
            liquidity=row["liquidity"] or 0.0,
            close_date=row["close_date"],
            slug=row["slug"],
            category=row["category"],
        )

    manifold_markets = [_to_market(r) for r in manifold_rows]

    external_by_platform: dict[str, list[Market]] = {}
    for row in external_rows:
        platform = row["platform"]
        if platform not in external_by_platform:
            external_by_platform[platform] = []
        external_by_platform[platform].append(_to_market(row))

    return manifold_markets, external_by_platform


def _ascii_histogram(values: list[float], bins: list[float]) -> str:
    """Build an ASCII histogram for values using the given bin edges."""
    # bins = [0.0, 0.5, 0.6, 0.7, 0.75, 0.8, 0.9, 1.0]
    counts = [0] * (len(bins) - 1)
    for v in values:
        placed = False
        for i in range(len(bins) - 1):
            if bins[i] <= v < bins[i + 1]:
                counts[i] += 1
                placed = True
                break
        if not placed and v >= bins[-1]:
            counts[-1] += 1

    total = len(values)
    max_count = max(counts) if counts else 1
    bar_width = 40

    lines = []
    for i in range(len(counts)):
        label = f"[{bins[i]:.2f}, {bins[i+1]:.2f})"
        bar_len = int(bar_width * counts[i] / max_count) if max_count > 0 else 0
        bar = "#" * bar_len
        pct = 100.0 * counts[i] / total if total > 0 else 0.0
        lines.append(f"  {label}  {bar:<{bar_width}}  {counts[i]:5d}  ({pct:5.1f}%)")

    return "\n".join(lines)


def run_diagnostic(db_path: str, threshold: float = 0.75, limit: int = 25) -> None:
    """Run the diagnostic and print a plain-text report to stdout."""
    print("=" * 70)
    print("ARBITRAGE MATCH DIAGNOSTIC")
    print(f"DB: {db_path}")
    print(f"Threshold: {threshold}  |  Near-miss band: [0.60, {threshold})")
    print("=" * 70)

    print("\nLoading markets from DB...", flush=True)
    manifold_markets, external_by_platform = _load_markets(db_path)

    manifold_count = len(manifold_markets)
    external_counts = {p: len(ms) for p, ms in external_by_platform.items()}
    external_total = sum(external_counts.values())

    print(f"Manifold markets: {manifold_count}")
    print(f"External markets: {external_total}  " +
          "  ".join(f"[{p}={n}]" for p, n in sorted(external_counts.items())))

    # Flatten external into one list for cross-platform scoring
    all_external: list[Market] = []
    for ms in external_by_platform.values():
        all_external.extend(ms)

    # Pre-normalize (expensive; do once)
    print(f"\nNormalizing {manifold_count} Manifold questions...", flush=True)
    m_norms = [(m, normalize_question(m.question)) for m in manifold_markets]

    print(f"Normalizing {external_total} external questions...", flush=True)
    e_norms = [(m, normalize_question(m.question)) for m in all_external]

    # For each Manifold market, find the max score across all external markets
    print(f"\nScoring all Manifold x external pairs ({manifold_count} x {external_total})...",
          flush=True)

    above_threshold = 0
    near_miss_count = 0  # [0.60, threshold)
    top_scores: list[float] = []
    near_miss_pairs: list[tuple[float, Market, Market]] = []

    NEAR_MISS_LOW = 0.60

    for m_market, m_norm in m_norms:
        if not m_norm.strip():
            top_scores.append(0.0)
            continue

        best_score = 0.0
        best_external: Market | None = None

        for e_market, e_norm in e_norms:
            if not e_norm.strip():
                continue
            score, _ = adaptive_similarity(m_norm, e_norm)
            if score > best_score:
                best_score = score
                best_external = e_market

        top_scores.append(best_score)

        if best_score >= threshold:
            above_threshold += 1
        elif best_score >= NEAR_MISS_LOW:
            near_miss_count += 1
            if best_external is not None and len(near_miss_pairs) < limit:
                near_miss_pairs.append((best_score, m_market, best_external))

    # Sort near-miss pairs descending by score
    near_miss_pairs.sort(key=lambda x: x[0], reverse=True)

    # Report
    print("\n" + "=" * 70)
    print("COVERAGE")
    print("=" * 70)
    print(f"Manifold markets with ANY external candidate >= threshold ({threshold}): "
          f"{above_threshold} / {manifold_count}  "
          f"({100.0 * above_threshold / manifold_count:.1f}%)")
    print(f"Manifold markets with top score in near-miss band "
          f"[{NEAR_MISS_LOW}, {threshold}): "
          f"{near_miss_count} / {manifold_count}  "
          f"({100.0 * near_miss_count / manifold_count:.1f}%)")
    below_near = manifold_count - above_threshold - near_miss_count
    print(f"Manifold markets with top score < {NEAR_MISS_LOW} (no candidate): "
          f"{below_near} / {manifold_count}  "
          f"({100.0 * below_near / manifold_count:.1f}%)")

    print("\n" + "=" * 70)
    print("SCORE DISTRIBUTION (top adaptive_similarity score per Manifold market)")
    print("=" * 70)
    bins = [0.0, 0.5, 0.6, 0.7, 0.75, 0.8, 0.9, 1.0]
    print(_ascii_histogram(top_scores, bins))

    print("\n" + "=" * 70)
    print(f"NEAR-MISS PAIRS (score in [{NEAR_MISS_LOW}, {threshold}) — up to {limit})")
    print("=" * 70)
    if not near_miss_pairs:
        print("  (none found)")
    else:
        for score, m_market, e_market in near_miss_pairs:
            m_q = m_market.question[:80].replace("\n", " ")
            e_q = e_market.question[:80].replace("\n", " ")
            print(f"  {score:.4f} | manifold: {m_q}")
            print(f"         | {e_market.platform:12s}: {e_q}")
            print()

    print("=" * 70)
    print("DIAGNOSTIC CONCLUSION")
    print("=" * 70)
    overlap_pct = 100.0 * above_threshold / manifold_count
    near_miss_pct = 100.0 * near_miss_count / manifold_count
    below_pct = 100.0 * below_near / manifold_count

    if overlap_pct < 5.0 and near_miss_pct < 10.0:
        verdict = (
            "CORPUS-OVERLAP: The vast majority of Manifold questions have no "
            "fuzzy-similar counterpart across external platforms. This is genuine "
            "topic mismatch — the question corpora are largely disjoint. "
            "Embeddings would not significantly improve recall because the "
            "underlying topics differ, not just the wording."
        )
    elif near_miss_pct >= 10.0:
        verdict = (
            f"PRECISION ISSUE: {near_miss_pct:.1f}% of Manifold markets sit in "
            f"the near-miss band [{NEAR_MISS_LOW}, {threshold}). This suggests "
            "fuzzy-string matching is systematically undershooting on genuinely "
            "equivalent questions with different phrasing. Embeddings could "
            "improve recall here."
        )
    else:
        verdict = (
            f"MIXED: {overlap_pct:.1f}% match, {near_miss_pct:.1f}% near-miss, "
            f"{below_pct:.1f}% below {NEAR_MISS_LOW}. "
            "Some precision loss exists but corpus-overlap is the dominant factor."
        )

    print(verdict)
    print()


def main():
    parser = argparse.ArgumentParser(
        description="Read-only diagnostic for arbitrage matching coverage."
    )
    parser.add_argument(
        "--db", default=None,
        help="Path to bot.db (default: auto-discovered from config.yaml)",
    )
    parser.add_argument(
        "--threshold", type=float, default=None,
        help="Match threshold (default: from config.yaml arbitrage.match_threshold)",
    )
    parser.add_argument(
        "--limit", type=int, default=25,
        help="Max near-miss pairs to display (default: 25)",
    )
    args = parser.parse_args()

    # Load config to get defaults
    try:
        from src.config import load_config
        config = load_config()
        default_db = config["general"]["db_path"]
        default_threshold = config["arbitrage"]["match_threshold"]
    except Exception as exc:
        print(f"WARNING: could not load config.yaml ({exc}); using hardcoded defaults",
              file=sys.stderr)
        default_db = str(PROJECT_ROOT / "bot.db")
        default_threshold = 0.75

    db_path = args.db if args.db else default_db
    threshold = args.threshold if args.threshold is not None else default_threshold

    if not Path(db_path).exists():
        print(f"ERROR: DB not found at {db_path}", file=sys.stderr)
        sys.exit(1)

    run_diagnostic(db_path, threshold=threshold, limit=args.limit)


if __name__ == "__main__":
    main()
