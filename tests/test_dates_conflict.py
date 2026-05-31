"""Unit tests for matcher.dates_conflict.

Run with: python -m pytest tests/test_dates_conflict.py -v
or:        python tests/test_dates_conflict.py

NOTE on date_score same-length comparison (FIXED in this run)
-------------------------------------------------------------
date_score() previously used min/max by key=len for prefix-match semantics.
When two date strings had the *same length* (e.g. "2025-12-31" vs "2026-12-31",
both 10 chars), Python's min/max with a len key returned the same element for
both 'shorter' and 'longer', making longer.startswith(shorter) trivially True —
so different-year same-length dates falsely "matched" (no veto).

This was fixed by replacing min/max-by-len with a length-stable
`sorted((d1, d2), key=len)`, which keeps both tokens distinct. For equal-length
tokens, `longer.startswith(shorter)` is now true only when they are actually
equal. The common real conflict ("by end of 2025" vs "by end of 2026", both
-> YYYY-MM-DD) is now correctly vetoed.

The tests below cover both the different-length cases (always worked) and the
same-length cases (now fixed).
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.matcher import dates_conflict, normalize_question


# ---------------------------------------------------------------------------
# Helper: normalize then test, matching the live call site in find_matches
# ---------------------------------------------------------------------------

def _conflict(q1: str, q2: str) -> bool:
    """Normalize both questions (as find_matches does) then call dates_conflict."""
    return dates_conflict(normalize_question(q1), normalize_question(q2))


# ---------------------------------------------------------------------------
# Cases that MUST return True (conflict => veto)
# These work because the two sides produce date tokens of DIFFERENT lengths,
# so the date_score prefix-match fires correctly.
# ---------------------------------------------------------------------------

def test_mixed_format_year_mismatch_month_vs_fulldate():
    """YYYY-MM vs YYYY-MM-DD with different years — triggers veto."""
    # "March 2025" -> "2025-03" (7 chars)
    # "March 31, 2026" -> "2026-03-31" (10 chars)
    assert _conflict(
        "Will Bitcoin hit $100k in March 2025?",
        "Will Bitcoin hit $100k by March 31, 2026?",
    ) is True


def test_mixed_format_month_vs_fulldate_different_year():
    """Month-year vs full-date with different years."""
    assert _conflict(
        "Will inflation fall in June 2025?",
        "Will inflation fall by January 31, 2026?",
    ) is True


def test_q1_year_vs_full_date_different_year():
    """Quarter (YYYY-MM-DD) vs month-year (YYYY-MM) with different years."""
    # "Q1 2025" -> "2025-03-31" (10 chars), "March 2026" -> "2026-03" (7 chars)
    assert _conflict(
        "Will GDP grow in Q1 2025?",
        "Will GDP grow in March 2026?",
    ) is True


# ---------------------------------------------------------------------------
# Same-length conflict cases — NOW CAUGHT after the date_score fix.
# These are genuine conflicts (same token length, different values) that the
# old min/max-by-len logic missed and the sorted() fix now vetoes correctly.
# ---------------------------------------------------------------------------

def test_same_length_date_mismatch_now_caught():
    """YYYY-MM-DD vs YYYY-MM-DD different years — now correctly vetoed.

    "by end of 2025" -> 2025-12-31, "by end of 2026" -> 2026-12-31.
    Both 10 chars; the sorted() fix keeps them distinct so the prefix match
    only fires on true equality. Different years => conflict => veto.
    """
    assert _conflict(
        "Will Bitcoin hit $100k by end of 2025?",
        "Will Bitcoin hit $100k by end of 2026?",
    ) is True


def test_same_length_month_mismatch_now_caught():
    """YYYY-MM vs YYYY-MM different months, same year — now correctly vetoed."""
    # Both produce YYYY-MM tokens (len 7): 2025-03 vs 2025-06
    assert _conflict(
        "Will inflation fall in March 2025?",
        "Will inflation fall in June 2025?",
    ) is True


# ---------------------------------------------------------------------------
# Cases that MUST return False (no conflict => no veto)
# ---------------------------------------------------------------------------

def test_same_year_no_conflict():
    """Both questions reference the same year — should NOT conflict."""
    assert _conflict(
        "Will Bitcoin hit $100k by end of 2026?",
        "Will Bitcoin hit $100k before 2026-12-31?",
    ) is False


def test_same_month_year_no_conflict():
    """YYYY-MM prefix match — 2026-03 vs 2026-03-31 should not conflict."""
    assert _conflict(
        "Will Trump win in March 2026?",
        "Will Trump win by March 31, 2026?",
    ) is False


def test_one_side_dateless_manifold():
    """Manifold question has no date, external does — must NOT veto."""
    assert _conflict(
        "Will Bitcoin hit $100k?",
        "Will Bitcoin hit $100k by March 31, 2026?",
    ) is False


def test_one_side_dateless_external():
    """External question has no date, Manifold does — must NOT veto."""
    assert _conflict(
        "Will GPT-6 be released by end of 2026?",
        "Will GPT-6 be released?",
    ) is False


def test_both_dateless_no_conflict():
    """Neither question has a date — must NOT veto."""
    assert _conflict(
        "Will the Fed raise interest rates?",
        "Will the Federal Reserve raise rates?",
    ) is False


def test_year_only_prefix_match():
    """'end of 2026' and 'by end of 2026' both normalize to 2026-12-31."""
    assert _conflict(
        "Will the AI bubble pop in 2026?",
        "Will the AI bubble pop by end of 2026?",
    ) is False


# ---------------------------------------------------------------------------
# Direct dates_conflict tests (pre-normalized strings)
# ---------------------------------------------------------------------------

def test_direct_conflict_true_mixed_length():
    """Direct call with different-length tokens that genuinely conflict."""
    # 2025-03 (7) vs 2026-03-31 (10) — different length, different year
    assert dates_conflict("bitcoin 2025-03", "bitcoin 2026-03-31") is True


def test_direct_conflict_false_same_date():
    """Direct call with same date token — no conflict."""
    assert dates_conflict("bitcoin 2026-12-31", "bitcoin 2026-12-31") is False


def test_direct_one_side_empty_dates():
    """Direct call where one side has no date tokens."""
    assert dates_conflict("bitcoin 2026-12-31", "bitcoin price target") is False
    assert dates_conflict("bitcoin price target", "bitcoin 2026-12-31") is False


def test_direct_both_no_dates():
    """Direct call where neither side has date tokens."""
    assert dates_conflict("will bitcoin hit target", "bitcoin price target") is False


def test_direct_prefix_match_no_conflict():
    """2026-03 is a prefix of 2026-03-31 — not a conflict."""
    assert dates_conflict("gdp 2026-03", "gdp 2026-03-31") is False


def test_direct_same_length_different_dates_now_caught():
    """Same-length tokens with different values — now caught after the fix."""
    # Both are len 10: 2025-12-31 vs 2026-12-31
    assert dates_conflict("bitcoin 2025-12-31", "bitcoin 2026-12-31") is True


# ---------------------------------------------------------------------------
# Additional edge cases (added by Tester)
# ---------------------------------------------------------------------------

def test_same_year_quarter_vs_month_different_month():
    """Q1 2026 (-> 2026-03-31) vs June 2025 (-> 2025-06): cross-year, different
    length tokens — should conflict and return True."""
    assert _conflict(
        "Will X happen in Q1 2026?",
        "Will X happen in June 2025?",
    ) is True


def test_same_year_both_quarters_now_caught():
    """Q1 2026 (-> 2026-03-31) vs Q2 2026 (-> 2026-06-30) — different quarters,
    same length tokens. After the fix these distinct dates correctly conflict."""
    assert _conflict(
        "Will X happen in Q1 2026?",
        "Will X happen in Q2 2026?",
    ) is True


def test_bare_year_vs_dated_not_a_conflict():
    """Bare '2026' in a question produces no date token (normalize_dates does
    not emit a YYYY-only token), so one side is effectively dateless — no veto."""
    assert _conflict(
        "Will GDP grow in 2026?",
        "Will GDP grow in Q1 2025?",
    ) is False


# ---------------------------------------------------------------------------
# Standalone runner
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    tests = [
        test_mixed_format_year_mismatch_month_vs_fulldate,
        test_mixed_format_month_vs_fulldate_different_year,
        test_q1_year_vs_full_date_different_year,
        test_same_length_date_mismatch_now_caught,
        test_same_length_month_mismatch_now_caught,
        test_same_year_no_conflict,
        test_same_month_year_no_conflict,
        test_one_side_dateless_manifold,
        test_one_side_dateless_external,
        test_both_dateless_no_conflict,
        test_year_only_prefix_match,
        test_direct_conflict_true_mixed_length,
        test_direct_conflict_false_same_date,
        test_direct_one_side_empty_dates,
        test_direct_both_no_dates,
        test_direct_prefix_match_no_conflict,
        test_direct_same_length_different_dates_now_caught,
        test_same_year_quarter_vs_month_different_month,
        test_same_year_both_quarters_now_caught,
        test_bare_year_vs_dated_not_a_conflict,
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
