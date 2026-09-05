# Prediction Bot

An AI-powered prediction market trading bot that uses a multi-agent ensemble of Claude models to find mispriced markets on [Manifold Markets](https://manifold.markets). It also pulls read-only data from Polymarket and Kalshi for cross-platform arbitrage detection.

Built from scratch as a learning and experimentation project. Currently operates in **paper-trading mode** (play money only).

## How It Works

```
Every 4 hours:

  Fetch 483 markets (Manifold + Polymarket + Kalshi)
    |
  Market Quality Filter (score & rank)
    |
  Cross-Platform Arbitrage Check
    |
  3-Agent Ensemble Analysis (top 5 markets)
    |--- Superforecaster: 5-step structured reasoning
    |--- Devil's Advocate: argues the market is correctly priced
    |--- Base Rate Analyst: pure statistical reference classes
    |
  Geometric Mean of Odds Aggregation
    |
  Risk Management (Kelly criterion, category limits)
    |
  Paper Trade & Log Results
    |
  Check Resolved Markets --> Feed accuracy back into prompts
```

## Quick Start

### Prerequisites

- Python 3.10+ (developed on 3.14)
- A [Manifold Markets](https://manifold.markets) account (free, play money)
- An [Anthropic API key](https://console.anthropic.com/settings/keys)

### Setup

```bash
git clone <repo-url> && cd prediction-bot
pip install -r requirements.txt
```

Provide the two API keys. Recommended: keep them in the macOS Keychain (never in a dotfile or the
shell environment) and run the bot through a helper that hands them to that one process:

```bash
security add-generic-password -a "$USER" -s MANIFOLD_API_KEY -w    # prompts for the value
security add-generic-password -a "$USER" -s ANTHROPIC_API_KEY -w
```

Add to `~/.zshrc`:

```zsh
secret()   { security find-generic-password -a "$USER" -s "$1" -w; }
withkeys() { ANTHROPIC_API_KEY=$(secret ANTHROPIC_API_KEY) MANIFOLD_API_KEY=$(secret MANIFOLD_API_KEY) "$@"; }
```

then prefix every command below with `withkeys`, e.g. `withkeys python -m src.scanner`.

Alternative: a gitignored `.env` in the project root (`chmod 600`) with `MANIFOLD_API_KEY=...` and
`ANTHROPIC_API_KEY=...`; `src/config.py` loads it with python-dotenv. Get the Manifold key from
manifold.markets → profile → Account Settings, the Anthropic key from console.anthropic.com.

### Run a Scan

```bash
python -m src.scanner
```

### Launch the Dashboard

```bash
python -m src.web
# Opens at http://localhost:8050
```

## Claude Code Skills

When working in this project directory with Claude Code, these skills are available:

| Skill | Description |
|-------|-------------|
| `/predict-scan` | Run a full market scan and show opportunities |
| `/predict-research <query>` | Deep-research a specific market |
| `/predict-trade` | Review and execute pending signals |
| `/predict-status` | Portfolio, performance metrics, calibration data |
| `/predict-learn` | Calibration analysis and parameter adjustment suggestions |

## Project Structure

```
prediction-bot/
├── src/
│   ├── clients/              # API clients
│   │   ├── manifold.py       #   Manifold Markets (read + trade)
│   │   ├── polymarket.py     #   Polymarket (read-only)
│   │   └── kalshi.py         #   Kalshi (read-only)
│   ├── strategies/           # Prediction strategies
│   │   ├── ensemble.py       #   3-agent ensemble evaluator
│   │   ├── research.py       #   Single-agent superforecaster
│   │   └── arbitrage.py      #   Cross-platform price comparison
│   ├── market_filter.py      # Market quality scoring & ranking
│   ├── risk.py               # Kelly criterion & position management
│   ├── calibrator.py         # Platt scaling calibration (future)
│   ├── scanner.py            # Orchestrator - runs the full pipeline
│   ├── executor.py           # Trade execution (paper & live)
│   ├── resolver.py           # Resolution tracking & calibration data
│   ├── learner.py            # Parameter adjustment suggestions
│   ├── dashboard.py          # CLI performance reports
│   ├── web.py                # Web dashboard (localhost:8050)
│   ├── db.py                 # SQLite schema & queries
│   ├── models.py             # Data models (Market, Signal, etc.)
│   └── config.py             # Configuration loader
├── config.yaml               # All tunable parameters
├── bot.db                    # SQLite database (created at runtime)
└── requirements.txt          # Python dependencies
```

## Configuration

All parameters are in `config.yaml`. Key settings:

| Setting | Default | Description |
|---------|---------|-------------|
| `general.paper_trade_only` | `true` | Safety switch. Set `false` to enable live trading. |
| `research.use_ensemble` | `true` | Use 3-agent ensemble. Set `false` for single-agent (cheaper). |
| `research.max_markets_per_scan` | `5` | Markets analyzed per scan |
| `risk.kelly_fraction` | `0.25` | Quarter-Kelly sizing (conservative) |
| `risk.max_bet_size` | `100` | Maximum mana per trade |
| `risk.max_daily_loss` | `500` | Circuit breaker: stop trading if exceeded |
| `risk.max_per_category` | `5` | Maximum positions per market category |
| `market_filter.shadow_mode` | `true` | Log filter scores without actually filtering |

## The Learning Loop

The bot improves over time through a feedback cycle:

1. **Predict** -- Ensemble generates probability estimates
2. **Track** -- All signals and trades are logged to SQLite
3. **Resolve** -- When markets close, outcomes are recorded
4. **Calibrate** -- Past accuracy (Brier scores, calibration curves) is computed
5. **Feedback** -- Calibration data is injected into future prompts, telling Claude where it has been overconfident or underconfident

After 50+ resolved markets, the `learner.py` module will suggest adjustments to edge thresholds, Kelly fraction, and strategy allocation based on measured performance.

## Cost

With ensemble enabled (default): ~$15/month in Anthropic API costs (60 Sonnet calls/day at 4 scans/day).

With single-agent mode: ~$5/month.

## Key Design Decisions

- **Geometric mean of odds** for ensemble aggregation, not simple averaging. This is the academically recommended method for agents sharing the same knowledge base.
- **Market price stays in the prompt**. Research shows informed estimation beats blind estimation. The prompt explicitly debiases against anchoring.
- **No heuristic calibration**. Raw LLM estimates are used directly until enough resolution data exists for proper Platt scaling. Premature correction destroys real edge.
- **Paper trading by default**. Must be explicitly switched to live trading.
- **Category-aware risk**. Prevents over-concentration in correlated markets.

## Data Sources

| Platform | Usage | Auth Required |
|----------|-------|---------------|
| Manifold Markets | Trading + data | API key (free) |
| Polymarket | Read-only price data | None |
| Kalshi | Read-only price data | None |

## License

MIT
