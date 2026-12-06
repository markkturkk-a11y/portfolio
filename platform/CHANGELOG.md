# Changelog

All notable changes to this project are documented here. Format: [Keep a Changelog](https://keepachangelog.com/en/1.1.0/).
(Translated from Russian for the public copy. Later changes, May to July 2026, were not logged here; see the
folder README for them.)

## [Unreleased]

## [0.1.0] — 2026-05-05

First release of the research platform. The live runtime is still in development.

### Added
- `BaseFXStrategy`: base class for FX strategies with position sizing as a % of equity, a kill switch, helpers `buy_with_sl_tp` / `sell_with_sl_tp` (pips) and `buy_with_sl_tp_price` / `sell_with_sl_tp_price` (absolute prices)
- `BaseMLPredictor` + `DebugArtifacts`: an extensible interface for ML predictors that automatically saves features/output/seed/sha256/framework_versions
- `algoplat ml-replay <prediction_id>`: offline replay of any saved ML signal
- **Warmup auto** (`data.warmup_bars: auto`): a strategy declares `warmup_bars_required()`, and the runner automatically extends the data window before `data.start` so that indicators warm up transparently
- Chunked tick feed for backtests over long periods (>180 days): without it, 51 months of EUR/USD take 22 GB of RAM; with it, 1.4 GB
- `algoplat data install/ingest/check/manifest/upload`: the data pipeline Dukascopy → S3 → Nautilus catalog
- Idempotent S3 install + soft-degradation warmup (if data is missing, it does not crash but falls back to the classic warmup)
- Walk-forward analysis (`algoplat wfa`) and Optuna optimisation (`algoplat optimize`)
- Russian-language Plotly HTML dashboard (`reports/<run_id>/dashboard.html`): equity curve / drawdown / trade markers / range selector / summary in the header
- Russian-language Markdown report (`reports/<run_id>/report.md`)
- Metrics carried over from the early engine (`algotrading_ml`, published as `research/early-engine`): trade_stats (PF, win_rate, expectancy, win/loss streaks), drawdown_stats (max + avg %), forecast_accuracy (MAE/RMSE/directional/band coverage)
- Sharpe / Sortino are computed from daily P&L (not tick-level snapshots)
- Postgres schema via SQLAlchemy 2.0 + Alembic migrations (ready for the live runtime)
- Demo strategies: `examples/strategies/rsi_reversal.py` (with an ML hook) and a production-tuned example strategy (not included in the public copy)
- 56 unit tests

### Changed
- Removed QuantStats: its chart started in 1970 because of tick-level returns without timestamps. Replaced with a custom Plotly dashboard modelled on the early engine (`algotrading_ml`, published as `research/early-engine`)

### Not yet (sprints 4-5)
- Live runtime: MT5 adapter, FastAPI control plane, Runner Manager
- Telegram bot with a kill switch (admin whitelist by Telegram user_id) and hashtags for navigation
