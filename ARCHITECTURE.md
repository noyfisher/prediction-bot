# Architecture: Prediction Bot — Three Small Independent Changes

Scope is exactly the three trimmed workstreams below. No embeddings, no Platt
fit, no trade-sizing changes, no schema changes beyond the one column in B.
This is the source of truth for the build phase.

## Stack commitment
- Language: Python 3.13 (`.venv` present; runtime is 3.13, stray `.pyc` are 3.11 — ignore them).
- DB: SQLite (`bot.db`, WAL mode) — unchanged engine.
- Dashboard: stdlib `http.server` + string-templated HTML in `src/web.py` — unchanged stack.
- HTTP: `requests` (existing `ManifoldClient`) — reused, not added to.
- **New dependencies: NONE.** Everything below is pure stdlib (`re`, `math`, `sqlite3`, `difflib`, `argparse`). The reliability diagram is hand-built inline SVG — no matplotlib, no numpy. If any build agent reaches for a new package, STOP and escalate; the venv has only `requests`, `pyyaml`, `anthropic` and must stay that way.

## Ground-truth facts the build relies on
- `bot.db`: ~138K `markets` rows, 904 `signals`, 27 `resolutions` / 24 distinct resolved markets with `resolution IN ('YES','NO')`.
- `matches` table exists in SCHEMA but is **not persisted** — matching is computed live via `src/matcher.py`. The guardrail (A) therefore changes runtime behavior only; no `matches` data migration.
- `Signal` shape: `signal.market` is a `Market`; `signal.market.question` and `signal.market.id` are the fields used by `save_signal()`.
- Working tree on `main` is DIRTY. All work happens in **git worktrees**, never directly on `main`.

## File structure (touched files only)
```
prediction-bot/
  src/
    matcher.py            # A: date/entity hard gate inside find_matches loop
    strategies/arbitrage.py  # A: (no logic change expected; see note)
    db.py                 # B: MIGRATIONS append + save_signal() populate
    web.py                # B + C: dashboard SQL + calibration SVG section
    resolver.py           # C: log-loss + reliability-diagram data
  scripts/                # NEW dir for standalone runnable tools
    arb_match_diagnostic.py   # A: read-only diagnostic report
    backfill_question_text.py # B: one-time idempotent backfill
  ARCHITECTURE.md
```
No other files may be modified by build agents.

---

## Workstream A — Arbitrage precision guardrail + diagnostic

### A1. Date-disagreement hard gate — `src/matcher.py`

Reuse existing logic; do NOT add new date parsing. The building blocks already
exist: `normalize_dates()` (runs inside `normalize_question`), `extract_dates()`
(line 128, returns `YYYY-MM` / `YYYY-MM-DD` tokens), and `date_score()` (line
175, returns `1.0` match / `0.0` disagree / `None` when either side has no date).

New pure function (add near `date_score`, ~line 190):
```
def dates_conflict(q1_norm: str, q2_norm: str) -> bool:
    """True iff BOTH normalized questions contain date tokens AND none align.
    Reuses extract_dates() + date_score() prefix-match semantics."""
    d1 = extract_dates(q1_norm)
    d2 = extract_dates(q2_norm)
    if not d1 or not d2:
        return False                # one side dateless -> not a conflict, no veto
    return date_score(d1, d2) == 0.0
```

Hook point: inside `find_matches`, the inner per-pair loop (current lines
285–311). Immediately after computing `score, breakdown = adaptive_similarity(...)`
and resolving the inverse branch, add a hard veto BEFORE the `if score >
best_score` comparison:
```
if dates_conflict(m_norm, e_norm):
    continue   # hard gate: dated questions about different dates never match
```
This is a veto (skip the pair entirely), not a weight — it removes the pair from
contention regardless of title similarity. Place it so it also short-circuits the
inverse path (i.e. gate on the original normalized strings `m_norm`/`e_norm`,
which is where dates live; `detect_negation` does not strip dates).

Record the veto in `score_breakdown` ONLY when the pair would otherwise have been
the best match is unnecessary — keep it simple: `continue` is sufficient and
costs nothing observable downstream.

Do NOT touch `find_matches_grouped`'s cross-source consistency check — it already
prunes via `title_similarity` and is orthogonal.

### A2. arbitrage.py
No code change expected. The gate lives entirely in `matcher.py`; `arbitrage.py`
consumes whatever `MatchResult` list it is handed. Build agent confirms by
reading `arbitrage.py` and asserting no matching/date logic exists there (it does
not). Listed here only so the Critic knows it was considered, not skipped.

### A3. Diagnostic — `scripts/arb_match_diagnostic.py` (NEW, read-only)

Standalone runnable: `python -m scripts.arb_match_diagnostic` (or
`python scripts/arb_match_diagnostic.py`). Read-only on `bot.db` — opens the DB,
never writes. Purpose: prove whether "~2 matches" is corpus-overlap vs fuzzy
precision.

Contract:
- Load all `manifold` markets and all external-platform markets from the
  `markets` table (reuse `Market` reconstruction; query `markets` grouped by
  `platform`). Cap external corpus is fine to load fully — read-only.
- Reuse `normalize_question` + `adaptive_similarity` from `matcher.py`. Do NOT
  reimplement scoring.
- Use the live threshold from `config.yaml` `arbitrage.match_threshold` (0.75).
- Output a plain-text report to stdout containing:
  1. **Coverage**: count of Manifold markets with ANY external candidate whose
     top `adaptive_similarity` score >= threshold; and the count with top score
     in `[0.60, threshold)` (near-miss band).
  2. **Distribution of top fuzzy scores** across all Manifold markets, as an
     ASCII histogram with fixed bins `[0.0,0.5,0.6,0.7,0.75,0.8,0.9,1.0]`
     (pure Python, no plotting lib).
  3. **Near-miss sample**: up to 25 pairs in `[0.60, threshold)`, each line
     `score | manifold question | external (platform) question`.
- Accept optional `--threshold` and `--limit` argparse flags. No new deps.

### A4. Deliverables (run by the build agent, pasted into the PR description)
- Before/after live match counts: run the existing matching path (via the
  diagnostic's coverage count, or a tiny live re-run) once with the gate disabled
  and once enabled; report both integers.
- A 15-pair eyeball sample with scores (15 surviving matches post-gate, with
  `confidence` from `MatchResult`). The diagnostic's near-miss + coverage output
  satisfies this; format as a table.

---

## Workstream B — Dashboard market names

### B1. Migration — `src/db.py`

Append ONE line to the `MIGRATIONS` list (currently lines 132–141), after the
last entry:
```
"ALTER TABLE signals ADD COLUMN question_text TEXT",
```
Idempotent by construction: `init_db` wraps every migration in
`try/except sqlite3.OperationalError: pass`. Re-running on a DB that already has
the column is a no-op. No `SCHEMA` change (SCHEMA is for fresh DBs; leave the
`CREATE TABLE signals` block alone to keep the historical record honest — the
migration covers both fresh and existing DBs since `init_db` runs migrations
unconditionally after `executescript`).

### B2. Populate at write time — `src/db.py` `save_signal()`

Modify `save_signal` (lines 185–200): add `question_text` to the column list and
bind `signal.market.question`:
```
INSERT INTO signals
  (strategy, manifold_market_id, manifold_prob, estimated_prob, edge,
   confidence, reasoning, recommended_side, recommended_amount, created_at,
   arb_match_data, confidence_score, question_text)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
```
Bind value: `signal.market.question` (the `Market.question` already carried on
the Signal). No new fetch — the question is in memory at write time.

### B3. Dashboard SQL — `src/web.py`

In `query_dashboard_data`, the recent-signals query (lines 191–199) currently
does `COALESCE(m.question, s.manifold_market_id)`. Change the `SELECT` to add
`s.question_text` and make the display column:
```
COALESCE(s.question_text, m.question, s.manifold_market_id) as question
```
Keep the `LEFT JOIN markets m` (it still serves the markets-table fallback for
old rows). Apply the same `COALESCE(s.question_text, ...)` to any other signal
display query in this file that resolves a question (the pending-signals path at
lines 208–220 looks up `markets` separately; update it to prefer
`question_text` from the signals row by selecting `question_text` in the pending
query and using it before the per-row markets lookup).

### B4. Backfill — `scripts/backfill_question_text.py` (NEW, one-time, idempotent)

Run: `python -m scripts.backfill_question_text`. Idempotent — safe to re-run.

Contract:
- Select ONLY orphaned signal market-ids: rows where `question_text IS NULL`
  AND `manifold_market_id NOT IN (SELECT id FROM markets WHERE platform='manifold')`.
  This is the "NULL question_text and no markets-table row" set — NOT all 138K
  markets, NOT all 904 signals.
  ```
  SELECT DISTINCT manifold_market_id FROM signals s
  WHERE s.question_text IS NULL
    AND NOT EXISTS (
      SELECT 1 FROM markets m
      WHERE m.id = s.manifold_market_id AND m.platform = 'manifold')
  ```
  (Signals that already have a markets-table row don't need a fetch — the
  dashboard `COALESCE` falls back to `m.question` for those. Only true orphans
  require a network call.)
- For each orphan id, call existing `ManifoldClient.get_market(id)` (config
  loaded via `src.config.load_config`, api_key from config like `web.run_server`
  does). On success, `UPDATE signals SET question_text = ? WHERE
  manifold_market_id = ? AND question_text IS NULL`.
- **Fail-and-log gracefully per market**: `get_market` already returns `None` on
  HTTPError (404 for resolved/deleted markets). On `None`, log
  `WARN <id>: not retrievable (resolved/deleted/404)` and continue — never abort
  the batch. Respect the client's built-in throttle (do not add a second
  rate-limiter).
- Print a summary: attempted / updated / skipped-404. No new deps.

---

## Workstream C — Calibration: descriptive only

NO Platt fit. NO fitted curve. NO change to trade sizing, Kelly, or
`learner.py`. Descriptive metrics + a static reliability diagram with an n=24
disclaimer.

### C1. Log-loss + reliability data — `src/resolver.py`

Extend `get_calibration_data` (lines 73–193), which already computes Brier and
decile buckets. Reuse the existing decile bucket loop (lines 108–123) — do NOT
add a second binning pass.

Add two things to the returned dict:
1. **Log-loss** alongside Brier. After the Brier loop (line 105), compute with
   probability clipping:
   ```
   EPS = 1e-15
   def _clip(p): return min(1 - EPS, max(EPS, p))
   ll = []
   for r in resolved:
       outcome = 1.0 if r["resolution"] == "YES" else 0.0
       p = _clip(r["estimated_prob"])
       ll.append(-(outcome * math.log(p) + (1 - outcome) * math.log(1 - p)))
   log_loss = sum(ll) / len(ll)
   ```
   `import math` at top of file. Add `"log_loss": log_loss` to the top-level
   return dict and to `overall`.
2. **Reliability-diagram data** as an ordered list (decile midpoint, actual
   rate, count), derived from the existing `buckets` dict so it stays in sync:
   ```
   reliability = []
   for bucket_low in range(0, 100, 10):
       label = f"{bucket_low}-{bucket_low + 10}%"
       b = buckets.get(label)
       midpoint = (bucket_low + 5) / 100.0
       if b:
           reliability.append({"midpoint": midpoint,
                               "actual": b["actual_rate"],
                               "count": b["count"]})
   ```
   Add `"reliability": reliability` to the return dict. Empty deciles are
   omitted (only populated bins render as points).

Also update `format_calibration_report` (line 196) to print the log-loss line
next to Brier (one extra line, e.g. `Log-loss: {log_loss:.4f}`). No behavior
change elsewhere.

### C2. Dashboard reliability section — `src/web.py`

Add a new "Calibration" section to `DASHBOARD_HTML` and a renderer that draws an
**inline SVG** reliability diagram in pure Python. NO matplotlib.

- In `render_dashboard`, call `from src.resolver import get_calibration_data`
  and fetch `cal = get_calibration_data(db_path)`.
- Build an SVG string in a new helper `def _reliability_svg(cal: dict) -> str`:
  - Fixed canvas ~360x360, dark theme matching existing palette
    (bg `#1e293b`, axes/grid `#334155`, ideal line `#475569`, points `#818cf8`).
  - Diagonal `y=x` reference line (the only line; this is NOT a fitted curve —
    it is the perfect-calibration reference and must be labeled as such).
  - One dot per entry in `cal["reliability"]`: x = midpoint, y = actual rate,
    radius scaled by `count` (e.g. `3 + min(count, 8)`). Title/tooltip per dot
    with predicted/actual/count.
  - If `cal["total"] == 0`, render a placeholder "No resolved markets yet".
- Headline metrics in cards: Brier (`cal["brier"]`) and Log-loss
  (`cal["log_loss"]`), formatted `.4f`, "—" when None.
- **BOLD disclaimer** rendered prominently directly under the diagram, verbatim:
  > **n=24 resolved markets — insufficient for statistical reliability; advisory only.**

  Build the "24" from `cal["total"]` so it stays truthful if data grows
  (`f"n={cal['total']} resolved markets — insufficient for statistical
  reliability; advisory only."` wrapped in `<strong>`).
- Add a `{calibration_section}` placeholder to `DASHBOARD_HTML` and to the
  `replacements` dict in `render_dashboard`. ASCII fallback is acceptable only if
  SVG proves problematic; SVG is the committed choice.

The existing top-line `Brier Score` card (lines 84–87) stays; the new section is
additive. No fitted curve, no Platt, no sizing hook.

---

## Worktree / branch plan

Three worktrees off `main` (HEAD; `main` tree is dirty — create worktrees from
the committed `main` ref, do not carry uncommitted changes in):
```
git worktree add ../pb-A feature/arb-date-gate
git worktree add ../pb-B feature/dashboard-question-text
git worktree add ../pb-C feature/calibration-descriptive
```

- **A** touches `src/matcher.py` + `scripts/arb_match_diagnostic.py`. Fully independent.
- **B** touches `src/db.py`, `src/web.py`, `scripts/backfill_question_text.py`.
- **C** touches `src/resolver.py`, `src/web.py`.

### web.py conflict between B and C — resolution: disjoint regions + merge order
B and C both edit `src/web.py`, but in **non-overlapping regions**:
- B edits ONLY the two SQL `SELECT` strings inside `query_dashboard_data`
  (recent-signals query ~lines 191–199 and pending query ~lines 208–220).
- C edits ONLY (a) the `DASHBOARD_HTML` template string to add a
  `{calibration_section}`, (b) a new `_reliability_svg` helper, and (c) the
  `replacements` dict + `get_calibration_data` call in `render_dashboard`.

These do not touch the same lines. To make it conflict-free regardless:
**merge B first, then rebase C onto post-B `main` before merging.** C's additions
are append/insert-style (new helper function, new template block, new dict key),
so a rebase resolves cleanly. If git still flags a hunk, it will be in the
`replacements` dict literal — resolve by keeping both keys. Build agents must NOT
reorder or reformat untouched code in `web.py` (keeps diffs minimal and the
rebase trivial).

Recommended merge order: **A → B → C** (A is fully independent; C rebases on B).

## Migration safety note for bot.db
- The single new column (`signals.question_text`) is added via the existing
  idempotent `MIGRATIONS` mechanism: `ALTER TABLE ... ADD COLUMN` with a
  `try/except OperationalError: pass` wrapper. `ADD COLUMN` on SQLite is an
  O(1) metadata-only operation — it does NOT rewrite the 904-row table and does
  NOT touch the 138K `markets` rows.
- WAL mode is preserved (`init_db` sets it; we don't change journal mode).
- **Back up `bot.db` before first run in any worktree** (`cp bot.db bot.db.bak`).
  Each worktree should run against its own copy or a backup, since the diagnostic
  (A) and backfill (B) both open the live DB. The backfill is the only writer;
  it writes only `UPDATE signals SET question_text` on orphan rows and is
  idempotent. The diagnostic (A) and all of C are read-only.

## Implementation order
1. **A1 date gate** in `src/matcher.py` (`dates_conflict` + veto in `find_matches`) — *matcher/strategy build agent*.
2. **A3 diagnostic** `scripts/arb_match_diagnostic.py` + produce before/after counts and 15-pair sample — *matcher/strategy build agent*.
3. **B1+B2 migration & write-path** in `src/db.py` — *db build agent*.
4. **B3 dashboard SQL** in `src/web.py` (COALESCE precedence) — *web build agent*.
5. **B4 backfill** `scripts/backfill_question_text.py` (orphans only, graceful 404) — *db/client build agent*.
6. **C1 metrics** log-loss + reliability data in `src/resolver.py` — *calibration build agent*.
7. **C2 SVG section** in `src/web.py`, rebased onto post-B web.py — *web build agent*.

Merge: A → B → C (rebase C onto B).

## Risks I'm pricing in
- **web.py double-edit (B+C).** Mitigation: disjoint regions documented above + merge order B-before-C + no incidental reformatting. Critic should diff for stray whitespace changes.
- **Date gate over-vetoes legitimate matches** (e.g. "by end of 2026" vs "in 2026" where only one normalizes to a token). Mitigation: gate only fires when BOTH sides have date tokens AND they disagree (`date_score == 0.0`); single-sided dates never veto. Build agent must report the before/after count so an unexpectedly large drop is visible immediately.
- **Backfill hits hundreds of 404s** (resolved/deleted Manifold markets among orphaned signal ids). Mitigation: per-market `try`/`None`-check, log-and-continue, summary counts; never aborts. Reuses `get_market`'s existing `None`-on-HTTPError contract.
- **Accidental new dependency.** Mitigation: explicit NONE policy; reliability diagram is hand-built SVG. Any `pip install` is an escalation, not a decision a build agent makes.
- **SVG renders poorly with n=24 sparse deciles.** Mitigation: dot size encodes count, empty deciles omitted, and the bold n-disclaimer makes the small-sample caveat unmissable. ASCII is the documented fallback.
- **Dirty main tree contaminating worktrees.** Mitigation: create worktrees from the committed `main` ref; do not stash/carry uncommitted changes. Back up `bot.db` first.

## Note for build agents
This is a non-visual / internal-tooling project (a bot dashboard styled in an
existing dark theme). No `design.md` is warranted — the only UI change (C2)
must match the existing `#0f172a`/`#1e293b`/`#818cf8` palette already defined in
`DASHBOARD_HTML`. Do not introduce a new visual language.
