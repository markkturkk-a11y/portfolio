# Research archive, March to April 2026

My first systematic research: 122 experiments on EUR/USD hourly data, run on a simple Backtrader-based setup. The
summary table lists 118 of them with results, 3 that failed and 1 that was skipped. It is kept here as the "before" picture, because almost every tool in this project exists to prevent a
mistake that this archive made.

[Back to the trading branch](../../README.md)

## Files

- [`experiment-summary.md`](experiment-summary.md): one row per experiment with its date, strategy family and
  version, Sharpe ratio, win rate, profit factor and profit. The original hypothesis text, which spelled out each
  strategy's rules and parameters, is cut down to the family and version. The first entry is dated 9 March 2026;
  the results of the other 117 are dated 2 to 15 April.
- [`walkforward/`](walkforward): walk-forward tests of five configurations of the XGBoost strategy
  (`wf_config_1.json` to `wf_config_5.json`), with the strategy parameters removed from the files and their
  names. Each file lists its test windows and their results.

## What it shows

- **Testing on the training period.** Experiment exp_058 reports a profit of $2,997,115 on a simulated $100,000,
  measured on the same period the model was tuned on. In the walk-forward files, where each model is trained only
  on earlier data, all 20 test windows of the five configurations lost money.
- **The engine's defaults.** The setup reported a calendar-year Sharpe ratio, so one celebrated value of 7.46 rested
  on two yearly points; its "7 bps" commission was in fact 0.7 basis points, with no spread and no slippage.
- **Position sizing.** About 72 distinct sets of trades lie behind 115 runs; on identical trades, sizing alone moved
  the Sharpe ratio from 0.38 to 1.22.
- **No safeguards.** No fixed random seeds, no noise baseline and no correction for the number of experiments.

The archive's own config folder kept the overfit configuration as a warning, with the comment "Saved here to
illustrate how easy it is to fool yourself". Its parameters are not published.
