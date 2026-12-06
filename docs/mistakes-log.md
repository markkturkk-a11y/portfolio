# Mistakes log

[Back to the main page](../README.md)

Every tool in this project exists because of a mistake that came before it. This log keeps them: how each was
found, what it did to the numbers, and what changed. Entries marked *trading branch* are documented with their
evidence in the [trading bot branch](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system). The one
marked *private repository* is not; the commit hashes and timestamps behind it are available on request.

The "How it was found" column names who found each mistake where the files record it: an AI review, an audit, a
test built to catch it, or me. "Finder not recorded" means the files do not say.

## In the trading research (March to August 2026)

| # | Mistake | How it was found | What it did to the numbers | Fix |
|---|---|---|---|---|
| 1 | An XGBoost model was tested on the same period it was trained on | finder not recorded; walk-forward retraining, each model seeing only earlier data | $100,000 became about $3.1 million in-sample; walk-forward tests of five related XGBoost configurations lost money in all 20 test windows | walk-forward testing became the default (*trading branch*) |
| 2 | The model was evaluated on shuffled, overlapping training data; on top of that, after `dropna` features were joined to prices by row position, which shifted them by 20 hourly bars | an AI assistant, in an audit of my own model that I asked for as if the model were someone else's; its report also records the join bug, found two days later | a 71% backtest win rate fell to 29.8% in walk-forward testing, a losing strategy (figure from the audit write-up; the run output was not saved) | Feature Lab's truncation proof; leakcheck's rules (*trading branch*) |
| 3 | A trading log booked every external close at the take-profit price | finder not recorded; reading the logging code after a run of 36 wins in 36 trades | stop-loss exits were never recorded as losses | statistics rebuilt from broker records, not bot logs (*private repository*) |
| 4 | Position size changed the Sharpe ratio of identical trades | finder not recorded; grouping archive runs by their trade lists | Sharpe from 0.38 to 1.22 on the same trades | compare trade sets, not only summary numbers (*trading branch*) |
| 5 | The first backtest setup reported a calendar-year Sharpe, and its "7 bps" commission was 0.7 bp | finder not recorded; reading the engine's defaults | one celebrated Sharpe of 7.46 rested on two yearly points | my own platforms with explicit spread settings and per-instrument fees and a daily Sharpe (the platform's daily Sharpe counts only days with a closed trade, a limitation its README states) (*trading branch*: the [first setup](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/research/early-engine), with a test that reproduces its yearly Sharpe, and the [platform](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/platform)) |
| 6 | Forecast runs without a fixed random seed | finder not recorded; rerunning identical parameters | Sharpe 3.121 one time, 2.618 the next | seeds fixed; seeded reruns are byte-identical (*trading branch*) |
| 7 | A trade filter trained on 44 trades from the demo account (the trade file does not record the account type; all bots ran on demo accounts) was judged inside its own training window | finder not recorded; comparing it with other backtests already in the same folder | profit factor rose from 2.17 to 3.04 in-sample, while other backtests showed it falling from 0.97 to 0.77 | the filter was not trusted; the demo trade files were not kept (*trading branch*) |
| 8 | Live bugs: MetaTrader 5 ignored a magic-number filter, a stale price forced 5-pip stops, and a config would have inflated lot sizes about 1,000 times | finder not recorded; running the bots on demo accounts | one bot managed other bots' positions | fixed in code; fault-injection tests added (*trading branch*) |

## Inside the instruments

| # | Mistake | How it was found | What it did | Fix |
|---|---|---|---|---|
| 9 | Decision Lab 1.0 assumed hourly entry bars, so 4-hour and daily entries filled hours early | a code audit on 18 October 2026, before version 1.1 (who ran it is not recorded) | optimistic fills | fixed in 1.1 ([`CHANGELOG.md`](../packages/deal_lab/CHANGELOG.md)) |
| 10 | CatBoost chose its number of trees on the test fold | the same audit (who ran it is not recorded) | test-fold information inside the model | fixed in 1.1 |
| 11 | Each symbol had its own hold-out boundary | the same audit (who ran it is not recorded) | later data of one market inside another's training period | one common boundary in 1.1 |
| 12 | Benjamini-Hochberg was only called from dead code | the same audit (who ran it is not recorded) | no multiple-testing control in practice | fixed in 1.1 |
| 13 | Feature Lab's fast mode had a near-vacuous sign check and skipped the false-discovery step | a pre-run audit by an AI subagent with 13 findings ([`AUDIT_feature_lab.md`](../bench/AUDIT_feature_lab.md)) | fast-mode passes are not evidence | only full-mode verdicts count; rules frozen in the protocol; fixes planned for the next release of Feature Lab |
| 14 | Persistent noise passes raw significance too often | finder not recorded; post-hoc calibration on 200 noise features | random-walk features had raw p < 0.05 in 12% to 18% of cases; the full test, with its false-discovery step, passed 0 of the 200 noise features | documented as a limit |

## In the pre-registered runs

| # | Mistake | How it was found | What it did | Fix |
|---|---|---|---|---|
| 15 | Weekly features computed from a week that had not finished (planted on purpose, bug I3) | the bug-injection test, by design | rank IC rose from 0.014 to 0.463, the Sharpe ratio from 0.15 to 4.06 | shows the size of a real leak |
| 16 | Model selection on the test period (planted, bug I7) | the bug-injection test, by design, comparing a naive test with the deflated Sharpe | on QQQ the top 4 of 48 variants were noise models | report the deflated Sharpe, never the best variant alone |
| 17 | A Dealing Range flag that could use the two bars after the event | finder not recorded; first in development (18 Oct, see [R11](../bench/DEVIATIONS.md)), again by code review before run 1 | ×5.18 with the flag, ×1.49 with a causal flag | causal flag added before the run ([D4](../bench/DEVIATIONS.md)) |
| 18 | The leaky flag was still pre-registered, although development had documented the leak | finder not recorded; the second challenge after the run | the frozen verdict for H3 is not evidence | logged as [R11](../bench/DEVIATIONS.md) |
| 19 | The frozen reversal statistic leans toward finding reversal | an AI review (a separate Claude session) after run 2 | a null bias of about +0.022 in IC at the 5-day horizon (+0.053 at 20 days) | logged as [S1](../bench/DEVIATIONS.md); frozen verdicts kept |
| 20 | The first run 2 write-up said reversal "replicates outside the US" | the same AI review after run 2, which also found the biased statistic (row 19) | an overclaim | I then rewrote the record, keeping the frozen verdicts; the diff is in the private history |
| 21 | Bug I1, predicted to fake a signal, removed a real one on DAX | run 2 itself, the pre-registered test | rank IC fell from 0.068 to 0.006 | written up as a result: an error's cost depends on the data; run 1 had already shown the same on the 1962–1993 S&P 500 (0.105 to 0.019), and the run 2 prediction missed it |
