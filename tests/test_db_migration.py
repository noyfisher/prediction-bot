"""Tests for Workstream B: DB migration idempotency and backfill dry-run.

Run with: python tests/test_db_migration.py
or:        python -m pytest tests/test_db_migration.py -v

Uses a COPY of bot.db placed at bot_test_copy.db — never touches the real bot.db.
"""

import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.db import init_db, MIGRATIONS

# Path to the pre-copied test database (copied in before running tests)
TEST_DB = str(Path(__file__).parent.parent / "bot_test_copy.db")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_column_names(db_path: str, table: str) -> list:
    conn = sqlite3.connect(db_path)
    try:
        rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
        return [r[1] for r in rows]
    finally:
        conn.close()


def _make_scratch_db() -> str:
    """Create a fresh, empty DB in a temp file and return its path."""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    return tmp.name


def _copy_test_db() -> str:
    """Copy the canonical test copy to a fresh temp file."""
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    shutil.copyfile(TEST_DB, tmp.name)
    return tmp.name


# ---------------------------------------------------------------------------
# Migration tests
# ---------------------------------------------------------------------------

def test_question_text_column_in_migrations():
    """The MIGRATIONS list must contain the question_text ALTER statement."""
    question_text_migrations = [
        m for m in MIGRATIONS if "question_text" in m and "signals" in m
    ]
    assert len(question_text_migrations) >= 1, (
        "MIGRATIONS must include 'ALTER TABLE signals ADD COLUMN question_text TEXT'"
    )


def test_migration_adds_question_text_to_fresh_db():
    """Running init_db on a fresh DB produces the question_text column."""
    path = _make_scratch_db()
    try:
        init_db(path)
        cols = _get_column_names(path, "signals")
        assert "question_text" in cols, (
            f"question_text not found in signals columns after init_db: {cols}"
        )
    finally:
        Path(path).unlink(missing_ok=True)


def test_migration_is_idempotent_on_existing_db():
    """Running init_db twice on the same DB must not raise and must be a no-op.

    Column count should not increase on the second run.
    """
    path = _make_scratch_db()
    try:
        init_db(path)
        cols_first = _get_column_names(path, "signals")

        init_db(path)  # second run — must not raise
        cols_second = _get_column_names(path, "signals")

        assert cols_first == cols_second, (
            f"Column set changed on second init_db run: {cols_first} vs {cols_second}"
        )
    finally:
        Path(path).unlink(missing_ok=True)


def test_migration_idempotent_against_test_copy():
    """Running init_db against the test copy (already has prior columns) is a no-op.

    Verifies that OperationalError for pre-existing columns is swallowed correctly.
    """
    path = _copy_test_db()
    try:
        cols_before = _get_column_names(path, "signals")
        init_db(path)  # must not raise
        cols_after = _get_column_names(path, "signals")

        # No columns should vanish; question_text must appear
        assert "question_text" in cols_after, (
            f"question_text missing after migration on test copy: {cols_after}"
        )
        for col in cols_before:
            assert col in cols_after, (
                f"Column '{col}' disappeared after re-running init_db"
            )
    finally:
        Path(path).unlink(missing_ok=True)


def test_question_text_column_nullable():
    """question_text must be nullable (TEXT with no NOT NULL constraint)."""
    path = _make_scratch_db()
    try:
        init_db(path)
        conn = sqlite3.connect(path)
        info = {r[1]: r for r in conn.execute("PRAGMA table_info(signals)").fetchall()}
        conn.close()
        assert "question_text" in info, "question_text column not found"
        # PRAGMA notnull is column index 3 in table_info
        not_null = info["question_text"][3]
        assert not_null == 0, (
            "question_text should be nullable (NOT NULL=0), got NOT NULL=1"
        )
    finally:
        Path(path).unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Backfill dry-run target selection
# ---------------------------------------------------------------------------

ORPHAN_QUERY = """
    SELECT DISTINCT manifold_market_id FROM signals s
    WHERE s.question_text IS NULL
      AND NOT EXISTS (
        SELECT 1 FROM markets m
        WHERE m.id = s.manifold_market_id AND m.platform = 'manifold')
"""


def test_backfill_orphan_query_only_targets_null_question_text():
    """ORPHAN_QUERY must only return rows where question_text IS NULL.

    After migration the test copy may have signals with NULL question_text;
    the backfill must never touch rows that already have a value.
    """
    path = _copy_test_db()
    try:
        init_db(path)  # ensure question_text column exists
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row

        # Find orphan candidate IDs via the ORPHAN_QUERY
        orphan_ids = [r["manifold_market_id"] for r in conn.execute(ORPHAN_QUERY).fetchall()]

        if orphan_ids:
            # Verify all orphans have NULL question_text
            placeholders = ",".join("?" for _ in orphan_ids)
            non_null = conn.execute(
                f"SELECT COUNT(*) FROM signals WHERE manifold_market_id IN ({placeholders})"
                f" AND question_text IS NOT NULL",
                orphan_ids,
            ).fetchone()[0]
            assert non_null == 0, (
                f"ORPHAN_QUERY returned {non_null} row(s) where question_text is NOT NULL — "
                "backfill would overwrite existing data"
            )

        conn.close()
    finally:
        Path(path).unlink(missing_ok=True)


def test_backfill_orphan_query_excludes_signals_with_market_row():
    """ORPHAN_QUERY must exclude signals whose market_id appears in markets table.

    Signals with a markets-table row don't need a network call — the dashboard
    COALESCE falls back to m.question for those rows.
    """
    path = _copy_test_db()
    try:
        init_db(path)
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row

        orphan_ids = set(
            r["manifold_market_id"] for r in conn.execute(ORPHAN_QUERY).fetchall()
        )

        # None of the orphan IDs should exist in the markets table as manifold
        for mid in orphan_ids:
            row = conn.execute(
                "SELECT 1 FROM markets WHERE id = ? AND platform = 'manifold'",
                (mid,),
            ).fetchone()
            assert row is None, (
                f"Orphan ID '{mid}' found in markets table — should have been excluded by ORPHAN_QUERY"
            )

        conn.close()
    finally:
        Path(path).unlink(missing_ok=True)


def test_backfill_idempotent_update_clause():
    """The UPDATE in the backfill only touches rows where question_text IS NULL.

    Simulate: set question_text on one signal, then verify an UPDATE with
    'AND question_text IS NULL' does NOT overwrite it.
    """
    path = _copy_test_db()
    try:
        init_db(path)
        conn = sqlite3.connect(path)
        conn.row_factory = sqlite3.Row

        # Pick any signal
        row = conn.execute("SELECT id, manifold_market_id FROM signals LIMIT 1").fetchone()
        if row is None:
            conn.close()
            return  # No signals to test with

        sig_id = row["id"]
        market_id = row["manifold_market_id"]
        sentinel = "TEST_QUESTION_TEXT_DO_NOT_OVERWRITE"

        # Manually set question_text
        conn.execute("UPDATE signals SET question_text = ? WHERE id = ?", (sentinel, sig_id))
        conn.commit()

        # Simulate the backfill UPDATE (idempotent clause)
        conn.execute(
            "UPDATE signals SET question_text = ? WHERE manifold_market_id = ? AND question_text IS NULL",
            ("NEW_VALUE", market_id),
        )
        conn.commit()

        # Verify sentinel was NOT overwritten
        val = conn.execute(
            "SELECT question_text FROM signals WHERE id = ?", (sig_id,)
        ).fetchone()["question_text"]
        assert val == sentinel, (
            f"Backfill overwrote existing question_text: expected '{sentinel}', got '{val}'"
        )

        conn.close()
    finally:
        Path(path).unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# Standalone runner
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    tests = [
        test_question_text_column_in_migrations,
        test_migration_adds_question_text_to_fresh_db,
        test_migration_is_idempotent_on_existing_db,
        test_migration_idempotent_against_test_copy,
        test_question_text_column_nullable,
        test_backfill_orphan_query_only_targets_null_question_text,
        test_backfill_orphan_query_excludes_signals_with_market_row,
        test_backfill_idempotent_update_clause,
    ]

    passed = 0
    failed = 0
    for t in tests:
        try:
            t()
            print(f"  PASS  {t.__name__}")
            passed += 1
        except AssertionError as e:
            print(f"  FAIL  {t.__name__}: {e}")
            failed += 1
        except Exception as e:
            print(f"  ERROR {t.__name__}: {type(e).__name__}: {e}")
            failed += 1

    print(f"\n{passed} passed, {failed} failed")
    sys.exit(0 if failed == 0 else 1)
