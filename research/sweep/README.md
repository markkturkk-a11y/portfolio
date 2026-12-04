# The automated sweep (26 August 2026)

One automated run over every combination of 18 signal families, their parameter grids and 32 markets, with
trading costs charged on every trade. The aim was to measure how good a strategy found by search looks when
nothing real is there, before believing any single result.

[Back to the trading branch](../../README.md)

## What the files show

| File | Rows | What it is |
|---|---|---|
| [`xlab/out/sweep_design.csv`](xlab/out/sweep_design.csv) | 9,328 | every configuration (4,664) under two position-sizing rules, on the design period 2005–2017, costs included (`bps` column, 0.6 to 5 basis points per side) |
| [`xlab/out/edge_per_turn.csv`](xlab/out/edge_per_turn.csv) | 4,660 | almost the same configurations (4,660 of the 4,664) measured as gross edge per unit of turnover, to compare with the cost per trade |
| [`xlab/out/port_d1_design.csv`](xlab/out/port_d1_design.csv), [`port_h1_design.csv`](xlab/out/port_h1_design.csv) | 102 and 234 | the same signals combined into portfolios across markets |
| [`xlab/out/gauntlet_d1.csv`](xlab/out/gauntlet_d1.csv) | 102 | portfolio systems followed through the design period, a validation period (2018–2021) and a final hold-out (2022–2026) |
| [`xlab/out/ml_ic_*.json`](xlab/out) | 6 | ridge, XGBoost and CatBoost forecasters scored by rank IC |

All 32 markets (stock indices, currency pairs, metals and energy) were tested on daily bars; six of them, four
currency pairs plus gold and silver, were also tested on hourly bars. The signal families are textbook rules:
breakouts (Donchian, range and volatility breakouts), trend (moving-average crossovers, EWMAC, time-series
momentum), reversal (short-term, z-score, RSI, Bollinger, range fades, gap fades, sweeps of the previous day's
range), a low-volatility bias, and calendar effects (day of week, hour of day, turn of the month).

## What it found

- 4,763 of the 9,328 backtests (51%) made money before costs. After costs, 3,068 (32.9%) did. The median Sharpe
  ratio after costs was −0.196.
- The ten best portfolio systems of 2005–2017 had design-period Sharpe ratios of 0.66 to 0.80. In 2018–2021 the
  same ten scored between −0.43 and +0.39, and in the 2022–2026 hold-out between −0.35 and +1.06 (eight of the
  ten above zero). These are the systems' own Sharpe ratios, not a comparison with buy-and-hold.
- `xlab/core.py` fixes the three periods and states the intended rule: search sees only the design period, the
  validation period culls survivors, and the hold-out is looked at once, at the end. In this run `gauntlet.py`
  reported all three periods for all 102 systems at once, so the validation period did not cull anything before
  the hold-out was seen.

![The ten best of 102 portfolio systems in 2005–2017 scored lower in 2018–2021, and seven of ten in the hold-out](../../evidence/figures/search_winners_later.png)

Across all 102 portfolio systems the Pearson correlation between the 2005–2017 Sharpe ratio and the later one is 0.47
for 2018–2021 and 0.42 for the hold-out. The ten best of 2005–2017 averaged 0.71 there, −0.06 in 2018–2021 and 0.45
in the hold-out. The chart and these numbers come from
[`evidence/figures/make_figures.py`](../../evidence/figures/make_figures.py), which reads only the CSV files above.

## How the code is laid out

`core.py` holds the data loader, the backtest with costs, volatility targeting, the statistics and the deflated
Sharpe ratio; `signals.py` registers the 18 signal families and their grids; `sweep.py`, `psweep.py` and
`edge_per_turn.py` run the passes; `gauntlet.py` runs the three-period test; `ml*.py` hold the forecasters.

The price data (Dukascopy hourly files, daily index and commodity files, Bybit crypto files) is not
redistributed, so the code here documents the method and the outputs are the evidence. Before publication the
only change was replacing a hard-coded path on my machine with a path relative to the file.
