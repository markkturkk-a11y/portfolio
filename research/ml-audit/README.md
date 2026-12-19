# Audit of my own 71% model

The original report put the win rate at 71.2%. I asked for the model to be reviewed as if it belonged to someone else. The audit found overlapping training and evaluation dates, a shuffled split and a bug in the feature alignment. After rows with missing values were removed, a join by row position paired trades with features from roughly 20 hours later.

[Full report](71-percent-model-audit.md) / [Trading system](../../README.md)

## Did the filter help?

The clearest test compares the same 25 six-month periods. Each model trained only on trades that had closed before its test window. These results exclude fees.

| Rule | Trades | Win rate | Average result per trade |
| --- | ---: | ---: | ---: |
| Take every signal | 3,987 | 31.7% | −0.83 pips |
| Apply the XGBoost filter | 1,358 | 29.8% | −1.76 pips |

The filter removed about two thirds of the trades. The remaining trades did worse on average. The audit’s in-sample control reached 76.8% on a longer history than the original. The data and testing procedure both changed, so the two headline rates alone cannot isolate the effect of any one fix.

The [original audit](71-percent-model-audit.md#L131-L140) records the figures. Its private harness and raw console output are unavailable here.

Feature Lab was specified on 21 July 2026, a day before this audit, in response to the same family of mistakes (a
filter trained on 44 trades, leakage through forward-filling and through scalers fitted on the whole history). The
benchmark in [Decision Rehearsal Lab](https://github.com/markkturkk-a11y/portfolio/tree/decision-rehearsal-lab)
later injected exactly this kind of error, a `dropna()` followed by a join by row position (bug I1), to measure
what it costs.
