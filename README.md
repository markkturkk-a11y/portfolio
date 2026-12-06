# Trading bot system

Automated trading bots on demo accounts, the software that tested them, and the checks that kept them honest.

[![tests](https://github.com/markkturkk-a11y/portfolio/actions/workflows/ci.yml/badge.svg?branch=trading-bot-system)](https://github.com/markkturkk-a11y/portfolio/actions/workflows/ci.yml?query=branch%3Atrading-bot-system) [![license: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE) ![python 3.11 | 3.12](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue)

> **Three projects, one per branch:**
> [Decision Rehearsal Lab](https://github.com/markkturkk-a11y/portfolio/tree/decision-rehearsal-lab) ·
> **Trading bot system** (this branch) ·
> [Web apps for student startup teams](https://github.com/markkturkk-a11y/portfolio/tree/startup-web-products)

## At a glance

This branch holds trading bots I built, the software I built to test them on past prices, and the checks that
caught their mistakes. No real money was traded: the bots ran on demo accounts, and the gold bots WinBot6 to
WinBot8 had not traded live. The branch exists because a trading idea can look profitable for many wrong reasons, and I wanted each
result to survive trading costs, data the strategy had never seen, and a real trading terminal before I believed it.

The most interesting result: a gold bot's own code and my research simulator made exactly the same trades over
about 94.7 million price updates, so the bot did what the research said. That proves the code matches the
research. It does not prove that a strategy makes money. That question belongs to a separate benchmark in
[Decision Rehearsal Lab](https://github.com/markkturkk-a11y/portfolio/tree/decision-rehearsal-lab), whose rules
were written down before it ran: there, no strategy was shown to beat simply holding the index after costs.

My older brother, a trader, described the trading strategies. I turned their rules into algorithms and features
for the machine-learning models, chose the questions, the statistical tests and the pass/fail rules, and built the bots with an
AI coding assistant (Claude Code), which wrote much of the code, tests and documentation.

![Histogram of 9,328 backtests: 4,763 made money before trading costs, 3,068 after](evidence/figures/costs_shift.png)

*Each bar counts tests of a trading rule on past prices (2005–2017) by their score, return per unit of risk. Right
of the vertical line, the test made money. Trading costs push the whole shape to the left: about half of the tests
made money before costs, one in three after. Data: [`sweep_design.csv`](research/sweep/xlab/out/sweep_design.csv);
script: [`make_figures.py`](evidence/figures/make_figures.py).*

**Key results**

- A gold bot's own code and my research simulator made exactly the same 1,543 trades on the same gold price
  history, with zero difference in the final result ([parity log](evidence/tick-parity/winbot6-parity-excerpt.md)).
- An automated search picked the ten best trading systems on 2005–2017 prices. All ten did worse on 2018–2021:
  a winner picked from many tries keeps only part of its score ([sweep](research/sweep), [Results](#results)).
- A fake trading terminal that misbehaves on purpose exposed two real bugs in a bot. Both were fixed and retested
  ([fault-injection log](evidence/fault-injection/winbot3-fault-excerpts.md)).

**Start here (3 minutes):** [parity log](evidence/tick-parity/winbot6-parity-excerpt.md) ·
[audit of my own "71% win rate" model](research/ml-audit) · [the kill switch](infra/desk) · [the sweep](research/sweep) ·
[my backtesting platform](platform)

**Not here:** the strategies' rules, parameters and trained models, and all broker data, stay private
([why](#what-is-not-public-and-why)). Unfamiliar terms are explained in the [glossary](docs/glossary.md).

## Contents

1. [Motivation](#motivation)
2. [Approach and architecture](#approach-and-architecture)
3. [Methods](#methods)
4. [Results](#results)
5. [Validation](#validation)
6. [Reproduce](#reproduce)
7. [Limitations and threats to validity](#limitations-and-threats-to-validity)
8. [What is not public, and why](#what-is-not-public-and-why)
9. [Repository map](#repository-map)
10. [Timeline](#timeline)
11. [Credits and AI](#credits-and-ai)
12. [License and how to cite](#license-and-how-to-cite)

## Motivation

My first research, from February to April 2026, produced numbers that were too good: one experiment reported an
impossible simulated profit of $2,997,115 on $100,000 (about $3.1 million at the end), because it was tested on the
same period the model had been trained on ([archive](research/archive)). Walk-forward tests of five related configurations lost money in all 20 test windows.
Each part of this branch guards against a specific mistake of that kind:

| Mistake | What catches it here |
|---|---|
| testing a model on the data it was trained on | walk-forward testing in the [71% audit](research/ml-audit) and the [archive](research/archive) |
| choosing the best of thousands of backtests and believing it | the [sweep](research/sweep) with separate design, validation and hold-out periods; the deflated Sharpe ratio |
| a backtesting engine's defaults (fills, slippage, seeds, how the Sharpe ratio is computed) | the [engine comparisons](research/engine-defaults); a test in the [early engine](research/early-engine) that pins down its calendar-year Sharpe ratio |
| bot code that does not do what the research did | the [tick-parity check](evidence/tick-parity) |
| a terminal that misbehaves (late cancels, late history, requotes) | the [fault-injecting fake terminals](evidence/fault-injection) and the [adapter's 22 checks](infra/mt5-adapter) |
| a bot's own log that misreports profit | statistics rebuilt from the broker's deal history in [`infra/ops`](infra/ops) |
| a runaway loss while nobody watches | the [watchdog and kill switch](infra/desk) |
| market data with silent gaps | the [Moscow Exchange collector](market-data/moex), which checks each day against the exchange's totals |

## Approach and architecture

```mermaid
flowchart LR
    S["Market data<br/>MOEX collector, minute bars,<br/>public daily prices"] --> R["Research<br/>Feature Lab, Decision Lab,<br/>sweep, archive"]
    R --> P["Backtesting platforms<br/>simple engine, then NautilusTrader"]
    P --> B["Bots<br/>rules + ML layers"]
    B --> X["Execution<br/>MT5 adapter, Bybit API"]
    X --> K["Risk<br/>watchdog and kill switch,<br/>real-account guard, model expiry"]
    K --> M["Monitoring<br/>Telegram, statistics<br/>from broker deals"]
    M -. "audit" .-> R
    P -. "tick parity:<br/>same trades?" .- B
    F["Fake terminals<br/>injected faults"] -. "tests" .-> X
    D["Data checks<br/>daily totals"] -. "verifies" .-> S
```

Two backtesting setups came before the bots:

- **The early engine, February and March 2026** ([`research/early-engine`](research/early-engine)). Chronos-2
  forecasts, a backtrader engine and an experiment registry that hashed every config and data file. Its Sharpe
  ratio came from calendar-year returns and its commission was 0.7 basis points with no spread or slippage; a test
  added for this copy reproduces the first of these exactly.
- **My own platform on NautilusTrader, May and June 2026** ([`platform`](platform)). One strategy class runs in
  backtests, walk-forward analysis, Optuna searches and a live runtime with a FastAPI control plane, a supervisor
  that restarts crashed runs, encrypted account keys and a Telegram bot. Every model prediction is stored with its
  seed and input hash so it can be replayed. Its MetaTrader 5 terminals ran under Wine in Docker
  ([`infra/mt5-docker`](infra/mt5-docker)).

The bots came in three groups:

- **MetaTrader 5 bots, July and August 2026.** Rule-based bots traded on a MetaTrader 5 demo account, one line with
  an XGBoost trade filter and one driven by a Chronos forecasting model. Every trade went to Telegram.
  [`infra/ops`](infra/ops) is their operations layer.
- **A crypto desk, late August to early October 2026.** About ten trading bots on a Bybit demo account ran among
  more than 25 small services, on a Linux server from 1 September. A watchdog closed everything if equity fell 45%
  from its peak ([`infra/desk`](infra/desk)).
- **Gold bots, October and November 2026** (WinBot2 to WinBot11). They added a CatBoost gate and a LightGBM
  "switcher" that chooses between normal trading, a single position and a pause
  ([`evidence/lightgbm-switcher.md`](evidence/lightgbm-switcher.md)). They were built to run without orders first and
  then on a demo account. The WinBot6 to WinBot8 READMEs say they had not traded live, so nothing here is a trading
  result for them.

How [Decision Rehearsal Lab](https://github.com/markkturkk-a11y/portfolio/tree/decision-rehearsal-lab) connects to
the bots:

- Feature Lab screened the inputs of a five-timeframe XGBoost ensemble: it used 18 features that had passed the
  lab's look-ahead check. The ensemble stayed a research model, and no bot used it. The gold bots' model features
  were checked another way, by comparing the bot's code with the research code.
- A port of the code from my Dealing Range research, which the lab later packaged as its Dealing Range engine,
  became a position-size multiplier in the gold bots from WinBot6 (19 October 2026) on.
- Decision Lab's audit module was run on the demo bots' trades from 20 July to 16 August 2026 with a block
  bootstrap. Its report was not kept, so this branch gives no result from it.

## Methods

**Backtest accounting in the sweep** ([`research/sweep/xlab/core.py`](research/sweep/xlab/core.py)). A position is
fixed at the close of bar *t* and earns the return from *t* to *t*+1, so no bar trades on its own close. Each change
of position pays a cost of |pos<sub>t</sub> − pos<sub>t−1</sub>| × the market's cost per side, from 0.6 to 5 basis
points. The Sharpe ratio is the mean of per-bar net returns divided by their standard deviation (ddof = 1), times the
square root of bars per year. Every configuration ran under two sizing rules: the raw signal, and the signal scaled
to 15% annual volatility using only past returns (leverage capped at 3). The periods are fixed in code: search sees
2005–2017 only, 2018–2021 is for validation, 2022–2026 is the hold-out. Portfolio rows also carry a block-bootstrap
interval for the Sharpe ratio.

**Correcting for the number of tries.** `core.py` and [`infra/desk/dsr.py`](infra/desk/dsr.py) implement the
deflated Sharpe ratio (Bailey and López de Prado, 2014), which raises the bar a strategy has to clear according to
how many variants were tried, and the probabilistic Sharpe ratio, which accounts for skew, fat tails and sample
length.

**Walk-forward testing** ([`research/ml-audit`](research/ml-audit)). Six-month test windows follow a four-year
warm-up. For a window starting at *T*, the model is trained only on trades that had fully closed before *T*, which
keeps every training label out of the test window. Twenty-five windows cover 2013 to 2025. A positive control runs
the original shuffled, in-sample method through the same harness and has to reproduce the inflated number.

**Tick parity** ([`evidence/tick-parity`](evidence/tick-parity)). The bot's decision code and the research simulator
each process the same 94,675,136 gold ticks. The check compares the money total, trades, stops, baskets and daily
stops, and before that the lot multiplier on 1,000,000 random ticks.

**Fault injection** ([`evidence/fault-injection`](evidence/fault-injection), [`infra/mt5-adapter`](infra/mt5-adapter)).
A fake terminal replays prices and injects faults that real terminals produce: cancellations that arrive late,
closing deals that reach the trade history late, requotes, rejected orders and a dropped terminal link. Each test
runs the bot's code before and after the fix.

**Statistics from the broker** ([`infra/ops`](infra/ops)). Every two hours each strategy's round trips are rebuilt
from the broker's own deal history, with a full report every 24 hours, instead of trusting the bots' logs.

**The kill switch** ([`infra/desk/watchdog.py`](infra/desk/watchdog.py)). Every ten minutes the watchdog reads
account equity and computes the drawdown as 1 − equity / peak, where the peak is stored in a state file and survives
restarts. At 45% it stops the trading bots, closes every position and writes a flag file; while the flag exists,
systemd refuses to start the bots.

**Data checks** ([`market-data/moex`](market-data/moex)). Downloaded ticks are compared with the exchange's daily
number of trades, and candles with daily volume within 0.1%. A day that does not match goes back into the queue.

## Results

### Demo trading

Five strategy lines traded on a MetaTrader 5 demo account from mid-July to late August 2026. The statistics report
from that time and the raw trade files were not kept, so no demo-trading result is claimed here.

### The sweep: what search finds when nothing is there

One automated run on 26 August 2026: 4,664 configurations from 18 signal families on 32 markets, each under two
sizing rules, so 9,328 backtests, all with costs ([`research/sweep`](research/sweep)).

| Measure | Value |
|---|---|
| backtests with a positive Sharpe ratio before costs | 4,763 of 9,328 (51%) |
| the same after costs | 3,068 (32.9%) |
| median Sharpe ratio after costs | −0.196 |

The distribution of these Sharpe ratios before and after costs is the chart at the top of this page.

The 102 portfolio systems (the same signals combined into portfolios across markets), followed through all three
periods:

| The ten best systems of 2005–2017 | 2005–2017 | 2018–2021 | 2022–2026 hold-out |
|---|---|---|---|
| Sharpe ratio range | 0.66 to 0.80 | −0.43 to +0.39 | −0.35 to +1.06 |
| above zero | 10 of 10 | 5 of 10 | 8 of 10 |
| lower than in 2005–2017 | | 10 of 10 | 7 of 10 |

![The ten best of 102 portfolio systems in 2005–2017 scored lower in 2018–2021; in the 2022–2026 hold-out seven of ten scored lower, but eight of ten stayed above zero](evidence/figures/search_winners_later.png)

*Each dot is one portfolio system. Dots below the dashed line did worse than in the years the search looked at.
In 2018–2021 all ten blue dots fall below it. In the 2022–2026 hold-out seven of the ten fall below it, but eight
of the ten stayed above zero. Data: [`gauntlet_d1.csv`](research/sweep/xlab/out/gauntlet_d1.csv); script:
[`make_figures.py`](evidence/figures/make_figures.py).*

Across all 102 systems the correlation between the 2005–2017 Sharpe ratio and the later one is 0.47 for 2018–2021
and 0.42 for the hold-out (Pearson, printed by [`make_figures.py`](evidence/figures/make_figures.py)). These are
the systems' own Sharpe ratios, not a comparison with buy-and-hold. In the pre-registered benchmark in Decision
Rehearsal Lab, no strategy was shown to beat buy-and-hold after costs and a correction for the 70 variants tried.

What this means: a winner picked from many tries keeps only part of its score. The ten best averaged a Sharpe
ratio of 0.71 in 2005–2017, −0.06 in 2018–2021 and 0.45 in the hold-out. What it does not mean: the hold-out does not show that these systems have
no edge, since eight of the ten stayed above zero there. It also cannot certify one, because the run reported all
three periods at once instead of letting the validation period cull candidates first (see
[Limitations](#limitations-and-threats-to-validity)).

### The engine changed the verdict

| Case | Simple engine | Tick-level NautilusTrader |
|---|---|---|
| one strategy (iFVG), the configuration that was ported (v31), EUR/USD hourly, May 2023 to February 2026 | Sharpe 1.30, 150 trades | −0.147 (30 trades) and −1.396 (57 trades) in two runs of the port with slightly different session windows |
| a forecasting strategy run twice with identical parameters and no fixed seed | | Sharpe 3.121, then 2.618 |
| fill rules, London Breakout port, identical 205 signals | $66.1k | $54.5k |

The best of the iFVG strategy's 1,728 grid configurations (v30, Sharpe 1.54 on the simple engine) has no
NautilusTrader report. All 64 NautilusTrader reports collected by 17 July 2026 had slippage set to zero
([`research/engine-defaults`](research/engine-defaults)).

### My own 71% model

| Configuration | Win rate | Profit factor | Expectancy |
|---|---|---|---|
| A: in-sample, the original method (positive control) | 76.8% | 7.04 | +35.99 pips |
| B: walk-forward, no fees | 29.8% | 0.89 | −1.76 pips |
| C: walk-forward with costs | 29.8% | 0.86 | −2.21 pips |

The documented 71.2% win rate came from a shuffled train/test split, evaluation on the training period and an
"out-of-sample" slice that the model had trained on. A row-alignment bug in the original simulation was a second
look-ahead. Out of sample, the XGBoost filter picked trades that won less often than taking every signal (29.8%
against 31.7%), and the base rules were below the 33.3% breakeven of a 2:1 bracket
([full report](research/ml-audit/71-percent-model-audit.md)).

### Backtests that justified a bot

A filter trained on 44 trades looked like an improvement on a backtest that included its own training trades
(`final_report.json`: profit factor up from 2.17 to 3.04). Other backtests in the same folder disagreed: the
two-year report shows it removing $81,476 of profit, even though its profit factor rose from 2.33 to 2.55, and
another shows the profit factor falling from 0.97 to 0.77
([`evidence`](evidence/README.md#the-filter-trained-on-44-trades)). The demo account's trade files
were not kept, so no demo result is claimed here.

### Bugs that no backtest shows

MetaTrader 5 ignored a magic-number filter, so one bot managed another's positions; a stale cached price forced
5-pip stops; a configuration error would have inflated lot sizes about 1,000 times. Each was fixed in code. The
fake terminals found two more: an order race that opened 8 positions under a limit of 6, and late trade history
that overstated a basket's profit by up to 496.76 in account currency (up to 399.41 with a longer delay).

## Validation

| Suite | What it checks | Result |
|---|---|---|
| [`infra/ops/tests`](infra/ops/tests) | Telegram reports and charts, the cross-process state lock (with real separate processes), statistics from broker deals, the minute-bar collector | 105 passed |
| [`infra/desk/tests`](infra/desk/tests) | the kill switch: fires at a 45% drawdown from the peak and not at 44%, the peak survives a restart, an API outage keeps the peak; only trading bots are stopped; deflated Sharpe; volume bars | 18 passed |
| [`market-data/moex/tests`](market-data/moex/tests) | the two offline check scripts: an empty page that is not the end of a day, a traded day stored as empty, the task runner's lock and outage handling | 2 passed |
| [`tools/tests`](tools/tests) | the secret scanner's rules | 35 passed |
| [`platform/tests`](platform/tests) | the platform: config schema, warm-up planning, reports, Bybit download and ingest, ML inference records and replay seeds, credential encryption, account reservation, control-plane routes, the runner supervisor's retries, the Telegram bot | 144 passed (NautilusTrader 1.226.0) |
| [`research/early-engine/tests`](research/early-engine/tests) | the first backtesting setup on synthetic prices, the experiment registry, and the definition of its Sharpe ratio (mean over standard deviation of calendar-year returns) | 15 passed |
| [`test_mt5_adapter.py`](infra/mt5-adapter/mt5_adapter/test_mt5_adapter.py) | 22 behaviours of the MetaTrader 5 adapter against the fake terminal | 22 of 22 OK in CI (Linux, Python 3.12); see the [adapter README](infra/mt5-adapter/README.md#what-changed-for-this-public-copy) for one test fix |

[CI](.github/workflows/ci.yml) runs all of these on every push, plus [`tools/secret_scan.py`](tools/secret_scan.py)
over the tracked files. The operations layer runs on Ubuntu and Windows with Python 3.11 and 3.12.

The kill-switch tests found a real boundary bug: in floating point 1 − 66/120 is 0.44999999999999996, so a drawdown
of exactly 45% did not fire. The public copy adds a tolerance of 10<sup>−9</sup> to the comparison; the code that ran
on the desk had the bug.

Controls built into the research: the 71% audit's positive control reproduced the inflated number before the
walk-forward result was trusted, and the sweep computes every Sharpe ratio before and after costs, so the effect
of costs is measured on the same backtests.

## Reproduce

These commands were run for this README (Python 3.12, macOS); each line ends with the shown result.

```bash
pip install -r infra/ops/requirements.txt && python -m pytest infra/ops/tests -q   # 105 passed
pip install numpy pytest && python -m pytest infra/desk/tests -q                   # 18 passed
pip install -e "market-data/moex[test]" && python -m pytest market-data/moex/tests -q   # 2 passed
python -m pytest tools/tests -q                                                    # 35 passed
pip install "nautilus_trader==1.226.0" -e "platform[live,dev]" && (cd platform && python -m pytest -q)   # 144 passed
pip install -r research/early-engine/requirements-test.txt && python -m pytest research/early-engine/tests -q   # 15 passed
python tools/secret_scan.py --root .            # needs a git checkout; 351 files scanned, 0 skipped, 0 hit(s)
pip install pandas matplotlib && python evidence/figures/make_figures.py
# sr_VALID: top-10 range -0.427 .. 0.388, 5 of 10 above zero, 10 of 10 below the diagonal; all 102: Pearson r = 0.47
# sr_HOLDOUT: top-10 range -0.347 .. 1.059, 8 of 10 above zero, 7 of 10 below the diagonal; all 102: Pearson r = 0.42
# sweep: 9328 backtests, 4763 positive before costs, 3068 after, median after costs -0.196
```

The adapter checks need NautilusTrader 1.231.0, which publishes Linux wheels for Python 3.12. In CI there they give
22 of 22 OK
([adapter README](infra/mt5-adapter/README.md#what-changed-for-this-public-copy)):
`pip install -r infra/mt5-adapter/requirements.txt && python infra/mt5-adapter/mt5_adapter/test_mt5_adapter.py`.
The sweep itself cannot be rerun from this branch, because its price data is not redistributed; its outputs are
committed and the figures are drawn from them.

## Limitations and threats to validity

- **Demo, not real money.** The bots that traded did so on demo accounts, so nothing here says anything about real
  fills or real costs. The MetaTrader 5 trade files were not kept, and the gold bots WinBot6 to WinBot8 had not traded live.
- **The sweep's hold-out was not protected by the run.** `core.py` states that validation should cull survivors
  before the hold-out is looked at, but `gauntlet.py` reported all three periods for all 102 systems at once.
- **Outputs without inputs.** The sweep's price data and the 71% audit's harness stay private, and the audit's printed
  output was not saved; its figures are those recorded in the report.
- **Dates from file timestamps.** The sweep and the 71% audit were kept in a local folder outside version control.
- **Parity is a test of the code.** The bot matched the simulator; that says nothing about whether the strategy makes
  money. In the WinBot7 run the intermediate lot-multiplier check disagreed on 617,959 ticks without changing any
  trade.
- **Small samples.** The XGBoost filter was trained on 44 trades.
- **AI-assisted checks are not independent.** Reviews run by the AI assistant read the same output files that
  produced the numbers.
- **The public code is a lightly edited copy.** Comments were translated, placeholders replace account numbers and
  paths, test helpers were added, the kill-switch comparison was fixed, one adapter check was changed after a CI
  failure, and the MetaTrader 5 fleet's ports were locked to localhost again (each folder's README lists its
  changes).

## What is not public, and why

- **Strategy code, rules, parameters and trained models.** They are the bots' substance, and no claim in this branch
  depends on them.
- **Broker and exchange data**, account numbers, balances and order IDs.
- **The strategies that ran on the platforms**, including the platform's production-tuned example strategy and
  the early engine's Chronos strategy. The London Breakout strategy (S04) also had its own repository, April to May
  2026; its code, rules and parameters stay private. The platform's individual run reports stay private too; they are
  summarised in [`research/engine-defaults`](research/engine-defaults).
- **Working documents written with AI coding agents** (the operations layer's specs and plans, the Moscow Exchange
  collector's design notes and decision log). They are working notes, not results; the folder READMEs describe the
  code, and the Moscow Exchange README summarises three decisions from the log.
- **The full history.** This branch was copied in December 2026 from a private research repository with 514 commits
  on 18 branches between 17 July and 1 December 2026. `platform/`, `infra/mt5-docker/` and `research/early-engine/` come from
  separate private repositories (February to June 2026). Commit hashes and timestamps of that history are available on
  request.

## Repository map

```
infra/ops/            operations layer for the MetaTrader 5 demo bots (105 tests)
infra/desk/           crypto desk: watchdog and kill switch, systemd units, Bybit API layer,
                      deflated Sharpe, volume bars, log of 46 rejected hypotheses (18 tests)
infra/mt5-adapter/    NautilusTrader adapter for MetaTrader 5 and a fault-injecting fake terminal (22 checks)
infra/mt5-docker/     five MetaTrader 5 terminals under Wine in Docker, driven over RPyC
platform/             my backtesting and live-trading platform on NautilusTrader (144 tests)
market-data/moex/     Moscow Exchange collector with a QSH order-book decoder (2 offline checks in CI, more by hand)
research/sweep/       the automated sweep: code (xlab/) and outputs (xlab/out/)
research/early-engine/   my first backtesting setup, February–March 2026 (15 tests)
research/archive/     the March–April 2026 experiments, the "before" picture
research/engine-defaults/   three cases where the backtester changed the result
research/ml-audit/    the audit of my 71% model
evidence/             parity and fault-injection logs, the LightGBM switcher, contradicting backtests, figures
tools/                secret scanner run in CI
docs/glossary.md      terms used in this branch
```

## Timeline

| When | What |
|---|---|
| Feb–Mar 2026 | the early engine: Chronos-2 forecasts, backtrader, an experiment registry; its baseline run exp_001 on 9 March ([`research/early-engine`](research/early-engine)) |
| Mar–Apr 2026 | research archive on a simple Backtrader-based engine: 122 experiments in the summary table, 118 with results ([`research/archive`](research/archive)) |
| May 2026 | my own platform on NautilusTrader: version 0.1.0 on 5 May, the MetaTrader 5 adapter and Docker fleet in May, the live runtime on 30 May ([`platform`](platform), [`infra/mt5-docker`](infra/mt5-docker)) |
| Jun–Jul 2026 | platform switched to Bybit on 22 June; 64 reports collected by 17 July, every one with slippage left at zero, the platform's default ([`research/engine-defaults`](research/engine-defaults)) |
| 10 Jun 2026 | first committed log of a bot on a demo account |
| Jul 2026 | operations layer and MetaTrader 5 demo bots; audit of the 71% model |
| 26 Aug 2026 | the automated sweep |
| Aug–Oct 2026 | crypto desk: about ten trading bots on a Bybit demo account among more than 25 services, on a Linux server from 1 September |
| Sep–Oct 2026 | NautilusTrader–MetaTrader 5 adapter; Moscow Exchange collector |
| Oct–Nov 2026 | gold bot family (WinBot2–11), tested tick by tick against the research simulator and on a fake terminal |
| Dec 2026 | public copy; kill-switch tests and figures added |

## Credits and AI

Research design and analysis: Mark Klementev. Code: Mark Klementev with an AI coding assistant. I chose the questions, the hypotheses, the tests and the
pass/fail rules, and decided what counted as a failure. An AI coding assistant (Claude Code) wrote much of the code,
tests and documentation; how it was used across the project is described in Decision Rehearsal Lab's
[credits](https://github.com/markkturkk-a11y/portfolio/blob/decision-rehearsal-lab/docs/credits-and-ai.md). The
trading strategies, including the Dealing Range rules, were described by my older brother, a trader; I turned them
into algorithms and tested them.

Comments, the evidence excerpts and the desk's research log were translated from Russian for publication. The code
is unchanged except for what each folder's README lists: translated comments and messages, a few shortened comments,
placeholder account numbers, labels and local paths, synthetic test fixtures, test helpers that let the suites run
outside Windows, one module (`infra/ops/features.py`) cut down to the two indicators the charts draw, the
kill-switch fix described under [Validation](#validation), one adapter check (check 10) changed in December
2026 to remove a race in the test, the withheld strategy removed from the early engine's registry, a missing
`greenlet` dependency added to the platform, platform test fixtures that named a private strategy replaced with
synthetic ones, safer live-runtime defaults (required passwords, a constant-time token check), and the MetaTrader 5
fleet's network policy restored to its 1 May 2026 version and tightened (bridge and web desktops on localhost, a
password per web desktop).

## License and how to cite

[MIT](LICENSE), © 2026 Mark Klementev. Citation metadata for this branch is in [`CITATION.cff`](CITATION.cff).
GitHub's "Cite this repository" button shows the default branch's citation (Decision Rehearsal Lab).

> Klementev, M. (2026). *Trading bot system* (branch `trading-bot-system` of `markkturkk-a11y/portfolio`).
> https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system
