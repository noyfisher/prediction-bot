"""Backfill question_text for orphaned signals.

An orphaned signal is one where:
  - question_text IS NULL
  - no corresponding row in the markets table (manifold platform)

Run: python -m scripts.backfill_question_text [--db-path PATH] [--dry-run]

Idempotent: safe to re-run. Only UPDATEs rows where question_text IS NULL.
Never overwrites existing question_text values.
"""

import argparse
import sqlite3
import sys
from pathlib import Path

# Allow running as a module or directly from the project root.
sys.path.insert(0, str(Path(__file__).parent.parent))

from src.config import load_config
from src.clients.manifold import ManifoldClient


ORPHAN_QUERY = """
    SELECT DISTINCT manifold_market_id FROM signals s
    WHERE s.question_text IS NULL
      AND NOT EXISTS (
        SELECT 1 FROM markets m
        WHERE m.id = s.manifold_market_id AND m.platform = 'manifold')
"""


def run_backfill(db_path: str, api_key: str, dry_run: bool = False) -> None:
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row

    orphan_rows = conn.execute(ORPHAN_QUERY).fetchall()
    orphan_ids = [r["manifold_market_id"] for r in orphan_rows]

    total = len(orphan_ids)
    print(f"Orphaned signals to process: {total}")

    if total == 0:
        print("Nothing to backfill.")
        conn.close()
        return

    if dry_run:
        print("DRY RUN — no writes will be made.")
        print("Would attempt to fetch:", orphan_ids)
        conn.close()
        return

    client = ManifoldClient(api_key=api_key)

    attempted = 0
    updated = 0
    skipped_404 = 0

    for market_id in orphan_ids:
        attempted += 1
        market = client.get_market(market_id)

        if market is None:
            print(f"WARN {market_id}: not retrievable (resolved/deleted/404)")
            skipped_404 += 1
            continue

        question = market.question
        conn.execute(
            "UPDATE signals SET question_text = ? WHERE manifold_market_id = ? AND question_text IS NULL",
            (question, market_id),
        )
        conn.commit()
        updated += 1
        print(f"OK {market_id}: {question[:80]}")

    conn.close()
    print(
        f"\nSummary: attempted={attempted} updated={updated} skipped_404={skipped_404}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Backfill question_text for orphaned signals (idempotent)."
    )
    parser.add_argument(
        "--db-path",
        default=None,
        help="Path to bot.db (default: from config.yaml)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print what would be done without writing anything.",
    )
    args = parser.parse_args()

    config = load_config()
    db_path = args.db_path or config["general"]["db_path"]
    api_key = config["manifold"].get("api_key", "")

    run_backfill(db_path=db_path, api_key=api_key, dry_run=args.dry_run)


if __name__ == "__main__":
    main()
