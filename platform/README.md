# algotrading-platform: my backtesting and live-trading platform on NautilusTrader

The platform I built in May and June 2026 after my first backtesting setup turned out to be unreliable. It runs
the same strategy code on past prices (backtest, walk-forward, parameter search) and on a live demo account,
writes every run to a database, and produces a report for each one. 144 tests.

[Back to the trading branch](../README.md)

## In short

- **What it replaced.** My first setup ([`research/early-engine`](../research/early-engine)) reported a Sharpe
  ratio computed from calendar-year returns (one celebrated value rested on two of them). This platform runs on
  NautilusTrader, an event-driven engine that replays tick data, and computes the Sharpe ratio from daily P&L.
- **One strategy file for everything.** A strategy is a Python class plus a YAML config. The same class runs in a
  backtest, in walk-forward analysis, in an Optuna parameter search and in the live runtime.
- **Reproducible machine-learning signals.** Every model prediction is stored with its features, a deterministic
  seed, a SHA-256 hash and the library versions, and `algoplat ml-replay` reproduces any stored prediction offline.
- **A live runtime.** A FastAPI control plane starts and supervises strategy processes, reserves trading accounts
  in Postgres, stores API keys encrypted, and a Telegram bot reports orders and lets me stop a run.
- **Its own blind spot.** Slippage defaults to zero (`config/schema.py`, `prob_slippage: float = 0.0`). All 64
  reports collected from this platform by 17 July 2026 ran with that default
  ([engine defaults](../research/engine-defaults)).

## Contents

1. [What it does](#what-it-does)
2. [Architecture](#architecture)
3. [How to run](#how-to-run)
4. [Tests](#tests)
5. [Limitations](#limitations)
6. [What is withheld](#what-is-withheld)
7. [What changed for this public copy](#what-changed-for-this-public-copy)
8. [Timeline](#timeline)

## What it does

| Command | What happens |
|---|---|
| `algoplat data fetch / ingest` | downloads Bybit candles (no keys needed) or Dukascopy FX ticks and M1 bars, and converts them into a NautilusTrader Parquet catalog |
| `algoplat backtest --config X.yaml` | runs one backtest and writes `report.md` and an interactive `dashboard.html` (both in Russian) to `reports/<date>_<strategy>_<symbol>_<id>/` |
| `algoplat wfa --train-months 6 --test-months 2` | rolling walk-forward analysis: each test window follows its training window, and a model that implements `fit()` is refitted on the training slice only |
| `algoplat optimize --param rsi_period:5-30 --trials 100` | Optuna search over strategy parameters |
| `algoplat ml-replay <prediction_id>` | re-runs a stored model prediction with its saved inputs and seed and prints any difference |
| `algoplat live submit` | sends a run to the control plane, which starts it on a reserved demo account |

Things a strategy gets from `BaseFXStrategy` (`strategies/base.py`): position size as a percentage of equity,
orders with a stop and target in pips or prices, a daily-loss kill switch (5% by default), automatic warm-up
(the strategy declares how many bars its indicators need, and the runner loads that much data before the start
date), and an optional timer that recalculates parameters on simulated time in a backtest and on real time in
live trading.

## Architecture

```mermaid
flowchart LR
    C["YAML config<br/>(Pydantic schema)"] --> R["Runners<br/>backtest, wfa, optimize,<br/>replay, live"]
    D["Data<br/>Bybit candles, Dukascopy ticks<br/>→ Parquet catalog, S3"] --> R
    S["Strategy class<br/>BaseFXStrategy + optional<br/>ML predictor"] --> R
    R --> N["NautilusTrader engine"]
    R --> P["Postgres / SQLite<br/>runs, orders, predictions,<br/>walk-forward windows"]
    R --> O["Reports<br/>Markdown + Plotly dashboard"]
    CP["Control plane (FastAPI)<br/>runner supervisor,<br/>account reservation"] --> R
    R -- "events via Redis" --> T["Telegram bot<br/>charts, /stop, /flatten"]
    N --> X["Venues<br/>Bybit (NautilusTrader adapter),<br/>MetaTrader 5 (own adapter over RPyC)"]
```

| Folder in `src/algotrading_platform/` | Contents |
|---|---|
| `strategies/` | `BaseFXStrategy`, session filters, the parameter-recalculation hook |
| `runners/` | backtest (with a month-by-month tick feed for long periods), walk-forward, Optuna, replay, live, warm-up planning |
| `data/` | Bybit and Dukascopy loaders, catalog ingest, S3 install and manifest, DuckDB views |
| `ml/` | `BaseMLPredictor`, the inference recorder, seeding, model-weight loader |
| `reporting/` | Markdown report and Plotly dashboard (Russian), trade and forecast metrics |
| `persistence/` | SQLAlchemy models, Alembic migrations (in `alembic/`), S3 client, the event sink |
| `control_plane/` | FastAPI routes (`/runs`, `/runs/{id}/stop`, `/runs/stop_all`, `/runs/{id}/flatten`, `/runs/{id}/logs`), bearer-token auth, runner supervisor, account manager, Fernet encryption of credentials |
| `telegram_bot/` | aiogram bot: trade charts, a daily digest, admin whitelist, commands |
| `adapters/` | glue over NautilusTrader's Bybit adapter, and a MetaTrader 5 adapter that talks to a terminal through RPyC |
| `cli/` | the `algoplat` command and the MetaTrader 5 live runner |

A few design decisions, each visible in the code:

- **Daily Sharpe ratio.** `runners/backtest.py` groups the realised P&L of closed trades by the day they closed,
  turns each day's total into a return on that morning's equity, and annualises with √252. This replaced the
  calendar-year figure of the first setup. It has its own flaw, listed under [Limitations](#limitations). The
  changelog records why the earlier QuantStats report was dropped: its chart started in 1970 because the
  tick-level returns had no timestamps.
- **Tick data and memory use.** The [loader](src/algotrading_platform/data/dukascopy.py) collects weekly batches into monthly Parquet files. For spans over 180 days, the [runner](src/algotrading_platform/runners/backtest.py) reads ticks one month at a time. For a 51-month EUR/USD backtest, the [changelog](CHANGELOG.md#L18) reports 22 GB before streaming and 1.4 GB after, about 94% less. The public copy contains the implementation and the recorded figures. It lacks the original memory trace and machine configuration.
- **Account reservation.** The control plane reserves a free account with `SELECT … FOR UPDATE SKIP LOCKED`, so
  two runs cannot take the same account, and releases it when a run stops or fails.
- **Supervision.** A crashed strategy process is restarted after 30, 60 and 120 seconds; after the third failure
  the run is marked failed and its account released (`control_plane/runner_manager.py`).
- **Switching to a real account needs only a database row; only demo accounts were used.** A Bybit account is
  `testnet`, `demo` or `mainnet`, and promoting a run means adding a `mainnet` row, with no code change.

The MetaTrader 5 adapter here (`adapters/mt5/`, May 2026) connects to terminals running in Docker
([`infra/mt5-docker`](../infra/mt5-docker)). It is an earlier, separate design from the adapter in
[`infra/mt5-adapter`](../infra/mt5-adapter) (September 2026): the two share almost no code (line similarity of
0.04 to 0.11 per module, measured with Python's `difflib`). The later one adds the fault-injecting fake terminal
and the real-account guard.

## How to run

Python 3.11 or 3.12. Tested with NautilusTrader 1.226.0, the version the platform was developed against; newer
NautilusTrader releases removed `BybitEnvironment`, which `adapters/bybit_factory.py` imports.

```bash
pip install "nautilus_trader==1.226.0" -e "platform[live,dev]"
cd platform && python -m pytest -q          # 144 passed

# a crypto backtest needs no credentials: candles come from Bybit's public API
algoplat data fetch  --source bybit --symbol BTCUSDT --interval M5 --from 2024-07-01 --to 2024-07-31
algoplat data ingest --source bybit --symbol BTCUSDT --interval M5
algoplat backtest --config examples/configs/rsi_btc_demo.yaml
```

The live runtime (`docker/docker-compose.yml`) starts Postgres, Redis, the control plane and the Telegram bot.
Copy `docker/env.example` to `docker/.env` and fill in the placeholders first. The FX data commands
(`algoplat data install`) expect an S3 bucket of your own; see `env.example`.

## Tests

`python -m pytest -q` inside `platform/` collects 144 tests from 28 files. On 6 December 2026 they gave
**144 passed** on macOS (Python 3.12, NautilusTrader 1.226.0). CI runs them on Linux too (job
`platform` in the branch's workflow). They cover
the config schema, warm-up planning, report folder names, the Russian report and dashboard (including a run with
no trades), Bybit candle download and catalog ingest with a fake HTTP layer, symbol-to-category inference, chunked
Dukascopy downloads, the recalculation timer, model metrics, the inference recorder and replay seeds, Fernet
encryption, account reservation and release, the control-plane routes with and without a token, the runner
supervisor's retry and failure path, the Telegram digest, templates and event subscriber, and the CLI.

## Limitations

- **Slippage is zero by default**, and nothing warns about it; every collected report used the default.
- **The daily Sharpe ratio skips days without a closed trade.** Only days on which a trade closed enter the
  series, yet it is annualised as if there were 252 of them. If a fraction *p* of trading days have a closed
  trade, this overstates the Sharpe ratio by roughly 1/√*p* (with trades on one day in four, about twice).
- **No look-ahead or leakage checks.** Walk-forward refits models on past data only, but nothing in the platform
  checks a strategy's features for future information. That came later, in Decision Rehearsal Lab's Feature Lab.
- **No correction for the number of tries.** Optuna returns the best trial; there is no deflated Sharpe ratio or
  hold-out period built in.
- **Russian output.** The Markdown report and the HTML dashboard are in Russian.
- **The MetaTrader 5 path was frozen in June 2026** in favour of Bybit; its live runner was used on demo accounts
  only.

## What is withheld

- **Strategies.** A production-tuned example strategy with its config, and every strategy from my private
  research. The examples left
  are textbook demos: an RSI mean-reversion strategy with an optional ML hook, a parameter-recalculation demo and
  a one-trade execution check.
- **The developer documentation** (`docs/`, in Russian) and the specifications and plans for the live
  runtime. This README replaces them.
- **Market data**, S3 buckets, credentials and server addresses.
- **A later branch** (17 July 2026) with strategy indicators, research scripts and a fix for newer NautilusTrader
  versions. The fix is small, but it ships with strategy code, so it is not included; this copy pins
  NautilusTrader 1.226.0 instead.

## What changed for this public copy

Copied from the private repository's `main` branch as of 22 June 2026, without its git history.

- `docker/docker-compose.yml`: Postgres (5432) and Redis (6379) are now published on `127.0.0.1` only, like the
  control plane; the private copy published them on all interfaces.
- **Comments translated.** Russian comments, docstrings, log and exception messages, and help texts (including the
  Telegram `/help` reply) were translated into English. Strings the tests check, and the report and dashboard
  modules that produce Russian output by design (`reporting/report_ru.py`, `reporting/dashboard_ru.py`), were left
  in Russian. `CHANGELOG.md` was translated.
- **Placeholders.** A local-network IP address in the root env file and in two command-line defaults
  (`cli/algoplat.py`, `cli/live_runner.py`) became `127.0.0.1`; the S3 provider's endpoint and region became
  `s3.example.com` and `your-region`; a personal domain in `docker/nginx-cp-algo.conf` became `cp.example.com`.
- **`pyproject.toml`.** Project URLs now point to this folder; `docs/` was removed from the source-distribution
  list; `sqlalchemy` became `sqlalchemy[asyncio]`, because the asyncio extension needs `greenlet`, which was not
  installed automatically on macOS and without which the suite stopped at collection.
- **Renamed:** `.env.example` and `docker/.env.example` became `env.example` and `docker/env.example`, because
  this repository does not publish files named `.env*`; copy them to `.env` before use.
- **Removed:** `docs/`, the production-tuned example strategy and its config, `tests/verify_mt5_adapter.py` (a
  unittest file for the May adapter that pytest never collected; it subclassed a non-existent
  `asyncio.IsolatedAsyncioTestCase`, and after correcting that to `unittest`, both of its tests still failed in
  setup against NautilusTrader 1.226.0, so it was deleted), and the Russian README,
  replaced by this one.
- **Test fixtures without strategy details.** `tests/test_report_ru.py` and `tests/test_backtest_reports.py` used
  the withheld strategy's name, symbol, parameters, metrics and entry idea as sample inputs. They now use the RSI
  demo strategy, EUR/USD, generic parameters, clearly synthetic metrics and a neutral hypothesis, with the
  assertions changed to match. A docstring in `strategies/base.py` that named the strategy's stop levels now says
  "for example swing levels".
- **Authorship wording.** `LICENSE` and the `pyproject.toml` author now name Mark Klementev (the private copy said
  "algotrading team"). Comments in `reporting/` and the changelog that credited metrics and reports to "the ML
  team" now name their source: the early engine (`algotrading_ml`, published as
  [`research/early-engine`](../research/early-engine)).
- **Unfinished comments** reworded: a question in `adapters/mt5/providers.py`, a "stub for sprint 4" banner in
  `cli/algoplat.py` (the live commands it labels are implemented), a reference to an internal task number in
  `tests/test_runner_manager_retry.py`, and a Russian comment in `pyproject.toml`, now translated.
- **Safer defaults for the live runtime.** `docker/env.example` leaves `POSTGRES_PASSWORD` and `CP_API_TOKEN`
  empty, and `docker/docker-compose.yml` refuses to start until they are set (`${VAR:?…}`) instead of falling back
  to `changeme`. `control_plane/auth.py` compares the bearer token with `hmac.compare_digest` instead of `!=`.
  `docker/nginx-cp-algo.conf` no longer tells you to rebind port 8080, which the compose file already binds to
  localhost.
- The code is otherwise unchanged.

## Timeline

From the private repository's commit history.

| When | What |
|---|---|
| 5 May 2026 | version 0.1.0, the research platform: backtests, walk-forward, Optuna, ML replay, reports (56 tests at the time) |
| 7–19 May 2026 | MetaTrader 5 adapter over RPyC, debugged against a terminal running in Docker |
| 30 May 2026 | live runtime: control plane, runner supervisor, Telegram bot |
| 20 Jun 2026 | readable report folder names |
| 22 Jun 2026 | switch of the live focus to Bybit, MetaTrader 5 path frozen, incremental candle download |
| 15 Jun – 17 Jul 2026 | commits outside `main`: research strategies and the NautilusTrader fix (not included) |

[Project contributions](../README.md#contributions).
