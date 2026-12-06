# Timeline, February to December 2026

[Back to the main page](../README.md)

Dates come from git history, file contents and run logs. Where the source is a private repository, the row says
so; the commit hashes and timestamps behind those dates are available on request.

| When | What happened | What went wrong, or what changed |
|---|---|---|
| Feb 2026 | First code commits in my first trading repository (private; it was created in July 2025 with a two-line README; its last version, from 9 March, is published as the [early engine](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/research/early-engine)) | Manual trading had not worked, so I started automating it |
| Mar to Apr 2026 | Research archive: 122 experiments, 118 of them with results, all on EUR/USD hourly data, run on a Backtrader-based setup (private; summarised in the [trading branch](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system)) | No seeds, no noise baseline, no correction for the number of tries. One model turned $100,000 into about $3.1 million in-sample; walk-forward tests of five related configurations lost money in all 20 windows |
| 5 May 2026 | My own research platform on NautilusTrader, version 0.1.0 ([code](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/platform)) | Built after demo trading in the spring did not match the backtests (by my own account; the first committed demo log is from June), and the first setup's numbers could not be trusted |
| 10 Jun 2026 | First committed log of a trading bot on a demo account | |
| 17 Jul 2026 | New research repository. On its first day I retracted two of my own numbers: a Sharpe of 1.83 that came from an unfixed random seed, and a 3.34 that no report supported | |
| 20 to 23 Jul 2026 | Operations layer for the demo bots: Telegram monitor, one terminal per strategy, statistics rebuilt from broker records | |
| 21 Jul to 1 Aug 2026 | Feature Lab, built test-first from a written spec that lists the self-deceptions it must prevent | |
| 20 Aug 2026 | Decision Lab 1.0, with 40 tests | An audit, and the tests written for its fixes, later found four leaks, fixed in 1.1 (see the [mistakes log](mistakes-log.md)) |
| 26 Aug 2026 | Automated sweep: 9,328 backtests, 18 signal families, 32 markets, costs included | About half of the backtests made money before costs and a third after; the best systems of 2005–2017 did not hold up in 2018–2021 |
| Aug to Nov 2026 | Demo trading bots: a crypto desk on a demo exchange account, and a family of gold bots tested tick by tick against the research simulator | |
| 26 Sep to 8 Oct 2026 | Market-data collector for the Moscow Exchange | A data hole had been stored as "done, 0 rows"; now every day is checked against the exchange's totals |
| 26 Sep 2026 | Adapter from my trading platform to MetaTrader 5, tested against a fake terminal that injects faults | |
| 17 to 27 Oct 2026 | Dealing Range research campaign: 14 pre-registered hypotheses, all null after costs | |
| 30 to 31 Oct 2026 | Benchmark run 1: protocol frozen, data downloaded, one run. Feature Lab, Decision Lab 1.1 and leakcheck 0.1 packaged | A flag known to look ahead had been pre-registered anyway (deviation R11) |
| 1 Nov 2026 | Calibration of the tests on noise and on planted signals (after the run) | Persistent noise passes raw p < 0.05 too often |
| 13 to 14 Nov 2026 | Benchmark run 2 on Japan, Germany and the UK: frozen, downloaded, one run | My first write-up overclaimed; an AI review after run 2 found the biased statistic and the overclaim, and I then rewrote the record, keeping the frozen verdicts |
| 29 Nov 2026 | Café and online-shop study: pre-registered (the bike data had already been seen in a smoke run; the shop data had not), then run on each dataset; the shop run was resumed once after a crash (deviation 3 in [`RESULTS.md`](../generalize/RESULTS.md)) | One of four pre-set checks failed on the bike data, and the report says so |
| Dec 2026 | This public repository assembled from the private one; then one-command reproduction (`make verify`), a Colab notebook and leakcheck 0.2 were added | |

## The private history, week by week

![Weekly commit counts of the private research history, 17 July to 1 December 2026, with the two protocol freezes marked](figures/commit_history.png)

The research repository behind this copy has 514 commits on 18 branches, from 17 July to 1 December 2026. The chart
counts them per ISO week (Monday to Sunday, UTC) on all branches. Only those counts were exported
([`commit_history_weekly.csv`](figures/data/commit_history_weekly.csv)); the figure is drawn by
[`make_figures.py`](figures/make_figures.py). A commit is a rough unit of work, from a one-line fix to a new module.

The dotted lines are the two protocol freezes in the [order of events](evidence.md#order-of-events): run 1 on
30 October at 23:13:31 UTC (commit `d42c29d`) and run 2 on 13 November at 22:26:55 UTC (commit `2256d1a`). The
café and shop protocol followed on 29 November (commit `d04b187`).
