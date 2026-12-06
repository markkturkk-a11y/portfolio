# Early engine, February to March 2026: my first backtesting setup

The code of my first backtesting setup: forecasts from the Chronos-2 time-series model on EUR/USD weekly, daily
and hourly prices, a strategy class, a backtrader engine and an experiment registry. Its one recorded run,
exp_001, is the first row of the [research archive](../archive). It is published as the "before" picture
next to the [platform](../../platform) that replaced it. 15 tests.

[Back to the trading branch](../../README.md)

## In short

- **What it did.** A config names a model, a strategy and backtest settings. `scripts/run_experiment.py` loads the
  price files, runs the backtest, and records the config, its hash, the git commit, a manifest of the data files and
  every metric in `experiments/registry.json`, plus a Markdown report per experiment.
- **Its one result.** exp_001 (9 March 2026), the baseline: 24 trades, 25% won, profit factor 0.51, a loss of
  $2,208 on $10,000, maximum drawdown 27.1%, Sharpe ratio −0.96
  ([results](experiments/exp_001/results.json), [report](experiments/reports/exp_001.md)).
- **What was wrong with the engine,** shown in code and pinned by a test added for this copy:
  - the reported Sharpe ratio is backtrader's default, computed from **calendar-year returns**. Over a two- or
    three-year backtest it rests on two or three numbers;
  - the commission, `0.00007` of the traded amount, is **0.7 basis points per side**, and no spread or slippage is
    modelled.
- Those two defaults are the "engine defaults" findings listed in the [archive](../archive#what-it-shows). They are
  why the next setup computes the Sharpe ratio from daily P&L and why I later checked every engine's defaults.

## Contents

1. [How it works](#how-it-works)
2. [The engine's defaults, in code](#the-engines-defaults-in-code)
3. [How to run](#how-to-run)
4. [Tests](#tests)
5. [Limitations](#limitations)
6. [What is withheld](#what-is-withheld)
7. [What changed for this public copy](#what-changed-for-this-public-copy)
8. [Timeline](#timeline)

## How it works

```
src/algotrading/
  data/         CSV loader, ATR feature
  models/       BasePredictor and Forecast (median and 10th/90th percentiles); ChronosPredictor (amazon/chronos-2)
  strategy/     BaseStrategy and Signal (buy / sell / hold, stop, target, size)
  backtest/     backtrader adapter (engine.py) and extra metrics (metrics.py)
  evaluation/   forecast accuracy over rolling windows: MAE, RMSE, direction, band coverage
  experiment/   registry, runner, Markdown reports, summary table
  viz/          Plotly charts
configs/        experiment configs (default.yaml)
experiments/    registry.json, exp_001/, reports/
scripts/        run_experiment.py, show_summary.py
```

The strategy is decoupled from the engine: it receives a dictionary with the current bar, equity, ATR and the
higher-timeframe data, and returns a `Signal`. `backtest/engine.py` wraps it in a backtrader strategy, places a
bracket order (entry, stop, target) for each signal, and waits a set number of bars between trades.

The registry was built for repeated experiments. Before a run, the runner hashes the config and refuses a config
that was already tested; it links each experiment to the most recent finished one with the same model and strategy,
records the git commit, and writes the data files' names, row counts and a combined SHA-256 hash to
`data_manifest.json`. Its README describes the intended loop: an AI coding agent reads the registry, proposes the
next variation, runs it and writes a conclusion. Nothing in the loop corrected for the number of variations tried.

## The engine's defaults, in code

`backtest/engine.py`:

```python
cerebro.broker.setcommission(commission=commission, leverage=leverage)   # commission=0.00007 by default
cerebro.addanalyzer(bt.analyzers.SharpeRatio, _name="sharpe", riskfreerate=0.0)
```

- backtrader's `SharpeRatio` analyzer defaults to `timeframe=TimeFrame.Years` with no annualisation, so the value
  stored as `sharpe` is the mean of calendar-year returns divided by their standard deviation.
  `TestSharpeDefinition` in [`tests/test_smoke.py`](tests/test_smoke.py) reproduces the engine's figure exactly
  from the year-end equity of a synthetic backtest spanning 2023 to 2025: three yearly returns.
- With backtrader's default percentage commission, `0.00007` is 0.007% of the traded amount, which is 0.7 basis
  points per side. The engine sets nothing else: no spread and no slippage.

## How to run

```bash
pip install -r research/early-engine/requirements-test.txt
python -m pytest research/early-engine/tests -q      # 15 passed
```

Running an experiment needs the Chronos model (`pip install torch chronos-forecasting`), price files in `data/`
with the columns `Date, Open, High, Low, Close, Volume`, and a strategy registered in
`src/algotrading/experiment/runner.py`, because the original one is withheld.

## Tests

On 6 December 2026, on macOS with Python 3.12:

| Where | Result |
|---|---|
| this public copy, with torch 2.15.0 and chronos-forecasting 3.0.0 installed | 15 passed |
| this public copy, without torch or chronos-forecasting (as in CI) | 15 passed |
| the private repository's last commit, with its own price files | 13 passed, 1 failed |

The failure in the private copy is `test_generate_summary_empty`: the test was written before exp_001 was run and
expects an empty registry. The tests cover the CSV loader and ATR, the `Forecast` class, signals, a full backtest
with a stand-in model, the extra metrics, the registry (experiment numbering, entries, config hashing), the summary
table, and, new in this copy, the Sharpe definition.

## Limitations

- **One experiment.** Experiments 2 to 122 of the research archive (April 2026) were run after this repository's
  last commit and are not in it.
- **The registry's `data_hash` field is always empty.** `create_entry` sets it to `None`; the hash is written only
  to `data_manifest.json`.
- **The strategy is missing,** so the code runs end to end only with a strategy you supply; the tests use a
  test-only one.

## What is withheld

- **The strategy** (`strategy/multi_tf.py`) and its parameters, which were removed from `configs/default.yaml`,
  `experiments/registry.json`, `experiments/exp_001/config.yaml` and the parameter section of the exp_001 report.
  The archive lists it as "multi-timeframe Chronos variant".
- **The price files** (EUR/USD hourly, daily and weekly bars exported from a trading terminal). Their names stay in
  the configs and the manifest.
- **The earlier flat scripts** from 6 March 2026 (`engine.py`, `strategy.py`, `statistics.py`, `main.py`), which this
  package replaced and which contain the strategy and a local path; **a February branch** that combined Chronos-2
  with ICT-style chart-pattern rules; the AI agent's instruction file; an older README that held a strategy prompt; and
  the dependency lock file.

## What changed for this public copy

Copied from the private repository's last commit (9 March 2026), without its git history.

- `experiment/runner.py`: the import of the withheld strategy removed and its registry entry replaced by an empty
  registry with a comment.
- Strategy parameters replaced by a "withheld" note in the four files listed above. The stored config hash
  (`8c13dc1f3b77`) is that of the original config.
- `tests/test_smoke.py`: the tests that read the price files now read synthetic random-walk files written by a
  fixture; the end-to-end backtest uses a test-only strategy instead of the withheld one; the empty-registry test
  points the registry at a temporary folder; `TestSharpeDefinition` was added.
- Added `tests/conftest.py` (puts `src/` on the path and stands in for torch and chronos-forecasting when they are
  not installed), `requirements-test.txt` (pinned to the versions the tests passed with) and this README, which
  replaces the Russian one.
- The code is otherwise unchanged, and its comments were already in English.

## Timeline

| When | What |
|---|---|
| 1–2 Feb 2026 | first Chronos-2 architecture and EUR/USD data |
| 17–18 Feb 2026 | multi-timeframe Chronos-2 system first committed |
| 5–6 Mar 2026 | rewritten as three modules: engine, strategy, statistics |
| 9 Mar 2026 | rebuilt as this package with tests and the registry; exp_001 run |

Code: Mark Klementev with an AI coding assistant, as described in the trading branch's
[credits](../../README.md#credits-and-ai).
