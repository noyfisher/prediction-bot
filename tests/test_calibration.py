"""Tests for Workstream C: calibration data + SVG reliability diagram.

Run with: python tests/test_calibration.py
or:        python -m pytest tests/test_calibration.py -v

Uses a READ-ONLY copy of bot.db placed at bot_test_copy.db.
get_calibration_data must not write anything back to the DB.
"""

import math
import re
import sqlite3
import sys
import tempfile
import shutil
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from src.resolver import get_calibration_data
from src.web import _reliability_svg

TEST_DB = str(Path(__file__).parent.parent / "bot_test_copy.db")


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _get_mtime(path: str) -> float:
    return Path(path).stat().st_mtime


# ---------------------------------------------------------------------------
# get_calibration_data — basic contract
# ---------------------------------------------------------------------------

def test_calibration_data_returns_expected_keys():
    """get_calibration_data must return a dict with the documented top-level keys."""
    cal = get_calibration_data(TEST_DB)
    required_keys = {
        "total", "distinct_markets", "brier", "log_loss",
        "reliability", "buckets", "overall", "by_strategy",
    }
    missing = required_keys - set(cal.keys())
    assert not missing, f"Missing keys in calibration dict: {missing}"


def test_calibration_data_with_resolved_markets():
    """With real bot.db data, total must be > 0 and brier/log_loss must be numeric."""
    cal = get_calibration_data(TEST_DB)
    assert cal["total"] > 0, "Expected resolved markets in test copy; got 0"
    assert isinstance(cal["brier"], float), f"brier should be float, got {type(cal['brier'])}"
    assert isinstance(cal["log_loss"], float), f"log_loss should be float, got {type(cal['log_loss'])}"


def test_brier_in_valid_range():
    """Brier score must be in [0, 1] (worst case is 1.0 for fully wrong predictions)."""
    cal = get_calibration_data(TEST_DB)
    if cal["brier"] is None:
        return  # no data — skip
    assert 0.0 <= cal["brier"] <= 1.0, f"Brier {cal['brier']} outside [0, 1]"


def test_log_loss_positive():
    """Log-loss is always non-negative for well-defined probabilities."""
    cal = get_calibration_data(TEST_DB)
    if cal["log_loss"] is None:
        return
    assert cal["log_loss"] >= 0.0, f"Log-loss {cal['log_loss']} is negative — impossible"


def test_log_loss_clipping_prevents_log_zero():
    """Log-loss must not be infinity/NaN even when estimated_prob is exactly 0 or 1.

    We test this by building a synthetic DB with extreme probabilities.
    """
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    db_path = tmp.name

    try:
        conn = sqlite3.connect(db_path)
        conn.executescript("""
            CREATE TABLE signals (
                id INTEGER PRIMARY KEY, strategy TEXT, manifold_market_id TEXT,
                manifold_prob REAL, estimated_prob REAL, edge REAL,
                confidence TEXT, reasoning TEXT, recommended_side TEXT,
                recommended_amount REAL, acted_on INTEGER DEFAULT 1,
                created_at TEXT
            );
            CREATE TABLE resolutions (
                id INTEGER PRIMARY KEY, manifold_market_id TEXT,
                resolution TEXT, resolved_at TEXT, our_estimated_prob REAL,
                final_prob REAL, created_at TEXT
            );
            CREATE TABLE markets (id TEXT, platform TEXT, question TEXT,
                slug TEXT, probability REAL, volume REAL, liquidity REAL,
                close_date TEXT, category TEXT, fetched_at TEXT, raw_json TEXT);
        """)
        # Insert extreme probabilities: 0.0 and 1.0 — clip should prevent log(0)
        conn.execute("""
            INSERT INTO signals VALUES
            (1,'test','mkt-a',0.0,0.0,0.1,'low','r','YES',10,1,'2025-01-01')
        """)
        conn.execute("""
            INSERT INTO signals VALUES
            (2,'test','mkt-b',1.0,1.0,0.1,'low','r','NO',10,1,'2025-01-01')
        """)
        conn.execute("""
            INSERT INTO resolutions VALUES
            (1,'mkt-a','YES','2025-06-01',0.0,1.0,'2025-06-01')
        """)
        conn.execute("""
            INSERT INTO resolutions VALUES
            (2,'mkt-b','NO','2025-06-01',1.0,0.0,'2025-06-01')
        """)
        conn.commit()
        conn.close()

        cal = get_calibration_data(db_path)
        ll = cal.get("log_loss")
        assert ll is not None, "log_loss should not be None with resolved data"
        assert math.isfinite(ll), f"log_loss is not finite ({ll}) — clipping may have failed"
        assert ll >= 0.0, f"log_loss is negative: {ll}"
    finally:
        Path(db_path).unlink(missing_ok=True)


def test_reliability_list_structure():
    """reliability must be a list of dicts with midpoint, actual, count keys."""
    cal = get_calibration_data(TEST_DB)
    assert isinstance(cal["reliability"], list), "reliability must be a list"
    for entry in cal["reliability"]:
        assert "midpoint" in entry, f"reliability entry missing 'midpoint': {entry}"
        assert "actual" in entry, f"reliability entry missing 'actual': {entry}"
        assert "count" in entry, f"reliability entry missing 'count': {entry}"
        assert 0.0 <= entry["midpoint"] <= 1.0, f"midpoint out of range: {entry['midpoint']}"
        assert 0.0 <= entry["actual"] <= 1.0, f"actual rate out of range: {entry['actual']}"
        assert entry["count"] >= 1, f"count must be >= 1: {entry['count']}"


def test_reliability_midpoints_are_decile_centers():
    """Decile midpoints must be in {0.05, 0.15, ..., 0.95} — multiples of 0.1 + 0.05."""
    cal = get_calibration_data(TEST_DB)
    valid_midpoints = {round(i * 0.1 + 0.05, 2) for i in range(10)}
    for entry in cal["reliability"]:
        mp = round(entry["midpoint"], 2)
        assert mp in valid_midpoints, f"Unexpected midpoint {mp}; valid set: {sorted(valid_midpoints)}"


def test_empty_db_returns_zero_total():
    """get_calibration_data on a DB with no resolutions must return total=0 and safe defaults.

    BUG FOUND: the early-return branch (lines 97-106 of resolver.py) is missing
    the 'brier' key that the normal return path includes. The early-return dict
    contains log_loss and reliability (added by Workstream C) but omits brier.
    This test documents the bug and will fail until resolver.py is fixed.
    """
    tmp = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp.close()
    db_path = tmp.name
    try:
        conn = sqlite3.connect(db_path)
        conn.executescript("""
            CREATE TABLE signals (
                id INTEGER PRIMARY KEY, strategy TEXT, manifold_market_id TEXT,
                manifold_prob REAL, estimated_prob REAL, edge REAL,
                confidence TEXT, reasoning TEXT, recommended_side TEXT,
                recommended_amount REAL, acted_on INTEGER DEFAULT 1,
                created_at TEXT
            );
            CREATE TABLE resolutions (
                id INTEGER PRIMARY KEY, manifold_market_id TEXT, resolution TEXT,
                resolved_at TEXT, our_estimated_prob REAL, final_prob REAL, created_at TEXT
            );
            CREATE TABLE markets (id TEXT, platform TEXT, question TEXT, slug TEXT,
                probability REAL, volume REAL, liquidity REAL, close_date TEXT,
                category TEXT, fetched_at TEXT, raw_json TEXT);
        """)
        conn.close()

        cal = get_calibration_data(db_path)
        assert cal["total"] == 0, f"Expected total=0 on empty DB, got {cal['total']}"
        # BUG: 'brier' is missing from the empty-return path. This assertion
        # documents the expected contract; it will FAIL until the bug is fixed.
        assert "brier" in cal, (
            "BUG: 'brier' key missing from get_calibration_data() return when total==0. "
            "The early-return branch at resolver.py:97-106 omits 'brier'. "
            "Fix: add '\"brier\": None' to that dict."
        )
        assert cal["brier"] is None or cal["brier"] == 0, "brier should be None or 0 with no data"
        assert cal["log_loss"] is None or math.isfinite(cal.get("log_loss", 0)), \
            "log_loss should be None or finite with no data"
        assert cal["reliability"] == [], f"reliability should be [] on empty DB, got {cal['reliability']}"
    finally:
        Path(db_path).unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# get_calibration_data — read-only (no writes to DB)
# ---------------------------------------------------------------------------

def test_calibration_data_does_not_write_to_db():
    """get_calibration_data must be read-only: DB mtime must not change."""
    import time
    tmp_path = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp_path.close()
    shutil.copyfile(TEST_DB, tmp_path.name)

    try:
        mtime_before = _get_mtime(tmp_path.name)
        time.sleep(0.05)  # ensure OS mtime would differ on any write
        get_calibration_data(tmp_path.name)
        mtime_after = _get_mtime(tmp_path.name)
        assert mtime_after == mtime_before, (
            f"DB mtime changed after get_calibration_data: "
            f"{mtime_before} -> {mtime_after}. Function must be read-only."
        )
    finally:
        Path(tmp_path.name).unlink(missing_ok=True)


# ---------------------------------------------------------------------------
# _reliability_svg — well-formed SVG
# ---------------------------------------------------------------------------

def test_svg_single_root_element():
    """SVG output must have exactly one <svg> root and one closing </svg>."""
    cal = get_calibration_data(TEST_DB)
    svg = _reliability_svg(cal)
    assert svg.count("<svg") == 1, f"Expected 1 <svg, got {svg.count('<svg')}"
    assert svg.count("</svg>") == 1, f"Expected 1 </svg>, got {svg.count('</svg>')}"


def test_svg_starts_and_ends_correctly():
    """SVG string must start with <svg and end with </svg>."""
    cal = get_calibration_data(TEST_DB)
    svg = _reliability_svg(cal).strip()
    assert svg.startswith("<svg"), f"SVG does not start with <svg: {svg[:50]!r}"
    assert svg.endswith("</svg>"), f"SVG does not end with </svg>: {svg[-20:]!r}"


def test_svg_no_unresolved_placeholders():
    """No {placeholder} tokens should remain in the SVG output."""
    cal = get_calibration_data(TEST_DB)
    svg = _reliability_svg(cal)
    placeholders = re.findall(r"\{[a-z_][a-z_0-9]*\}", svg)
    assert not placeholders, f"Unresolved placeholders in SVG: {placeholders}"


def test_svg_empty_case_is_well_formed():
    """When total=0, the SVG fallback must also be a single valid <svg> element."""
    svg = _reliability_svg({"total": 0, "reliability": []}).strip()
    assert svg.startswith("<svg"), "Empty-case SVG must start with <svg"
    assert svg.endswith("</svg>"), "Empty-case SVG must end with </svg>"
    assert svg.count("<svg") == 1
    assert svg.count("</svg>") == 1
    assert "No resolved markets yet" in svg


def test_svg_contains_data_points():
    """With resolved data, the SVG must contain at least one <circle element."""
    cal = get_calibration_data(TEST_DB)
    if not cal["reliability"]:
        return  # no data points to check
    svg = _reliability_svg(cal)
    circles = svg.count("<circle")
    expected = len(cal["reliability"])
    assert circles == expected, (
        f"Expected {expected} <circle> elements (one per reliability entry), got {circles}"
    )


def test_svg_dot_radius_scales_with_count():
    """Circle radii must equal 3 + min(count, 8) per the spec."""
    # Build a synthetic cal dict with known counts
    cal = {
        "total": 10,
        "reliability": [
            {"midpoint": 0.25, "actual": 0.20, "count": 1},   # r = 3+1 = 4
            {"midpoint": 0.75, "actual": 0.80, "count": 10},  # r = 3+8 = 11 (capped)
        ],
    }
    svg = _reliability_svg(cal)
    # Extract all r="..." values from circles
    radii = [int(m) for m in re.findall(r'<circle[^>]+r="(\d+)"', svg)]
    assert 4 in radii, f"Expected radius 4 for count=1, got radii: {radii}"
    assert 11 in radii, f"Expected radius 11 (capped) for count=10, got radii: {radii}"


def test_svg_contains_xmlns_attribute():
    """SVG must carry the xmlns attribute so it is valid standalone SVG."""
    cal = get_calibration_data(TEST_DB)
    svg = _reliability_svg(cal)
    assert 'xmlns="http://www.w3.org/2000/svg"' in svg, (
        "SVG missing xmlns attribute — not valid standalone SVG"
    )


# ---------------------------------------------------------------------------
# Full render_dashboard — calibration section integration
# ---------------------------------------------------------------------------

def test_render_dashboard_no_unresolved_placeholders():
    """render_dashboard must substitute all {placeholder} tokens."""
    from src.web import render_dashboard
    html = render_dashboard(TEST_DB)
    # Look only for lowercase identifier-style placeholders (template keys)
    placeholders = re.findall(r"\{[a-z_][a-z_0-9]*\}", html)
    assert not placeholders, f"Unresolved placeholders in rendered HTML: {placeholders}"


def test_render_dashboard_calibration_section_present():
    """The rendered HTML must include the calibration section with Brier + Log-loss cards."""
    from src.web import render_dashboard
    html = render_dashboard(TEST_DB)
    assert "Calibration" in html, "Calibration section missing from dashboard HTML"
    assert "Log-loss" in html, "Log-loss card missing from calibration section"
    assert "resolved markets" in html, "n-disclaimer missing from calibration section"


# ---------------------------------------------------------------------------
# Standalone runner
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    tests = [
        test_calibration_data_returns_expected_keys,
        test_calibration_data_with_resolved_markets,
        test_brier_in_valid_range,
        test_log_loss_positive,
        test_log_loss_clipping_prevents_log_zero,
        test_reliability_list_structure,
        test_reliability_midpoints_are_decile_centers,
        test_empty_db_returns_zero_total,
        test_calibration_data_does_not_write_to_db,
        test_svg_single_root_element,
        test_svg_starts_and_ends_correctly,
        test_svg_no_unresolved_placeholders,
        test_svg_empty_case_is_well_formed,
        test_svg_contains_data_points,
        test_svg_dot_radius_scales_with_count,
        test_svg_contains_xmlns_attribute,
        test_render_dashboard_no_unresolved_placeholders,
        test_render_dashboard_calibration_section_present,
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
