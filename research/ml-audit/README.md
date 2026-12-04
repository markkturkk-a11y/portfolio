# Audit of my own 71% model

In July 2026 one of my models was documented with a 71.2% win rate and $1,000 turning into $177,006 in a backtest.
I handed it to an AI assistant as if it were someone else's work, so that the review would come without favours;
the assistant's audit is the full report below. Tested walk-forward, with each model trained only on trades that
had closed before the test window, the win rate fell to 29.8% and the strategy lost money.

[Back to the trading branch](../../README.md)

The full report is [`71-percent-model-audit.md`](71-percent-model-audit.md). It covers the defects (a shuffled
train/test split on autocorrelated data, evaluation on the training period, an "out-of-sample" slice that was
not), the controlled experiment with a positive control that reproduced the inflated number, and the results.
The report also corrects a second defect in the original simulation: after `dropna()`, features were matched to
prices by row position, so each trade saw features from a bar about 20 hours later, a look-ahead. The figures are
those recorded in the report; the audit harness's printed output was not saved.

Feature Lab was specified on 21 July 2026, a day before this audit, in response to the same family of mistakes (a
filter trained on 44 trades, leakage through forward-filling and through scalers fitted on the whole history). The
benchmark in [Decision Rehearsal Lab](https://github.com/markkturkk-a11y/portfolio/tree/decision-rehearsal-lab)
later injected exactly this kind of error, a `dropna()` followed by a join by row position (bug I1), to measure
what it costs.
