# My activities list, with the proof

[Back to the main page](../README.md)

The claims in my activities list and the files that back each one. Links to other branches open the same repository.

| Activity line | Proof |
|---|---|
| **Decision Rehearsal Lab:** a system of eight parts, from data loaders to monitoring of demo trading bots, that checks whether data is strong enough to base a decision on | [the eight parts](../README.md#how-it-works) |
| Its decision instrument answers yes, no, or "not enough data yet" | [Decision Lab](../packages/deal_lab), its [verdict code](../packages/deal_lab/src/deal_lab/audit.py) |
| Café question (UCI Bike Sharing): after 60 days the shift looked like a win, the answer was "not enough data yet"; two years later the average gain could not be told apart from zero | [café study](../generalize/README.md), [chart](figures/cafe_rule.png), [all numbers](../generalize/RESULTS.md) |
| Pre-registered benchmark on US data, repeated on Japan, Germany and the UK; rules locked in a dated commit before the download; every later change logged | [order of events and hashes](evidence.md), [benchmark](../bench/README.md), [change log](../bench/DEVIATIONS.md) |
| Passed its positive control (volatility persistence); no trading strategy shown to beat buy-and-hold after costs and a correction for the number of strategies tried | [verdict table](../README.md#the-benchmark-as-pre-registered), [run 1 record](../bench/RUN.md) |
| One of my own earlier findings was mostly a look-ahead error | [Dealing Range](../dr/README.md), [h3.csv](../bench/results/run1/run_dr_struct/h3.csv), [chart](figures/dr_flips.png) |
| **Feature Lab:** rejects inputs that look useful only because they contain future information or fit by chance | [Feature Lab](../packages/feature_lab) |
| **Decision Lab:** judges a decision rule by its recorded outcomes after costs, with an estimate of how much more data a firm answer needs | [Decision Lab](../packages/deal_lab) |
| Both correct for the number of ideas tried and test only on later data; Decision Lab also keeps a final hold-out that it opens once and logs | [how they work](../README.md#how-it-works), [glossary](glossary.md) |
| Calibrated on pure noise and planted effects; off markets, both planted look-ahead features were caught on both datasets and no noise feature passed | [café and shop checks](../generalize/README.md#results-against-the-pre-registered-checks) |
| **leakcheck:** a scanner that flags code lines that use data from the future; I packaged and evaluated its rules, which came from an AI-co-authored checklist | [leakcheck](../packages/leakcheck), [its evaluation](../packages/leakcheck/EVAL.md) |
| **Trading bots** that ran unattended on demo accounts, with a watchdog with a kill switch, Telegram reports and statistics rebuilt from broker records; machine-learning layers, including a LightGBM mode switcher in a later gold bot that has not traded yet | [trading branch](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system), [operations layer](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/infra/ops), [watchdog](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/infra/desk), [LightGBM switcher](https://github.com/markkturkk-a11y/portfolio/blob/trading-bot-system/evidence/lightgbm-switcher.md) |
| Code from my Dealing Range research set position sizes in the later gold bots (from WinBot6 on) | [trading branch, how the lab connects to the bots](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system#approach-and-architecture), [the Dealing Range engine](../dr/README.md) |
| Decision Lab's audit module was run on the MetaTrader 5 demo bots' trades (20 July to 16 August 2026); its report was not kept, so no result is claimed | [trading branch, how the lab connects to the bots](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system#approach-and-architecture) |
| Own backtesting platforms, built after my first setup tested models on the period they were trained on | [my first setup](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/research/early-engine), [the platform that replaced it](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/platform), [research archive](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/research/archive), [audit of my 71% model](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/research/ml-audit) |
| A backtester's defaults (costs, position sizing, random seeds) change the answer | [engine defaults](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/research/engine-defaults), [costs in the sweep](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/research/sweep) |
| MetaTrader 5 adapter tested against a simulated terminal that injects faults; real-money accounts refused by default | [adapter and fake terminal](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/infra/mt5-adapter) |
| A gold bot's decision code matched the research simulator over 94 million ticks, with zero difference | [parity log](https://github.com/markkturkk-a11y/portfolio/blob/trading-bot-system/evidence/tick-parity/winbot6-parity-excerpt.md) |
| Automated sweep of 9,000+ strategy backtests across 18 signal types and 32 markets, with trading costs | [sweep code and outputs](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/research/sweep) |
| **Market data:** a Moscow Exchange collector that checks every day against the exchange's totals; a silent gap stored as "done, 0 rows" caught | [collector](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/market-data/moex) |
| US index loaders with hashed snapshots | [fetcher](../bench/fetch_yahoo.py), [snapshot](../bench/SNAPSHOT.json) |
| **Web apps:** 12 apps for student startup teams in 14 weeks, 11 deployed, 11 on one reusable core | [web-apps branch](https://github.com/markkturkk-a11y/portfolio/tree/startup-web-products) |
| Had an AI assistant audit my own trading model, at my request, as if it were someone else's work: walk-forward testing cut its 71% win rate to 29.8% | [the audit](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/research/ml-audit) |

How the work was split between me and an AI coding assistant: [credits and AI](credits-and-ai.md).
