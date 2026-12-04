# Price of each injected error (run1)

_post-hoc re-presentation of frozen run1 outputs (written 2026-11-01); differences only, no new test; changes no verdict._

Clean → buggy. `*` = the buggy rank IC is BH-significant in the run1 family. GSPC62 is not primary.

| error | what is wrong | metric | SPY | QQQ | GSPC62 | scanner |
|---|---|---|---|---|---|---|
| I1 | dropna().reset_index() + positional join (features from later rows) | rank IC h=5 | 0.016 → 0.100 * | -0.014 → 0.086 * | 0.105 → 0.019 | missed |
| I2 | features of t+1 used at close t (forming bar) | rank IC h=5 | 0.016 → 0.356 * | -0.014 → 0.301 * | 0.105 → 0.395 * | 1 (4 future shift) |
| I3 | weekly features from the unfinished current week | rank IC h=5 | 0.014 → 0.463 * | -0.009 → 0.447 * | 0.106 → 0.495 * | missed |
| I4 | external daily series one day late (value of t+1 at t) | rank IC h=5 | 0.019 → 0.085 * | 0.014 → -0.013 | 0.107 → 0.104 * | 1 (4 future shift) |
| I5 | StandardScaler fitted on all rows | rank IC h=5 | 0.016 → 0.025 | -0.014 → -0.009 | 0.105 → 0.108 * | missed |
| I1 | dropna().reset_index() + positional join (features from later rows) | Sharpe (annual, after costs) | 0.145 → 0.814 | -0.275 → 0.799 | 0.154 → 0.518 | missed |
| I2 | features of t+1 used at close t (forming bar) | Sharpe (annual, after costs) | 0.145 → 5.644 | -0.275 → 5.551 | 0.154 → 1.477 | 1 (4 future shift) |
| I3 | weekly features from the unfinished current week | Sharpe (annual, after costs) | 0.147 → 4.059 | -0.382 → 4.283 | 0.175 → 4.264 | missed |
| I4 | external daily series one day late (value of t+1 at t) | Sharpe (annual, after costs) | 0.184 → 1.032 | -0.115 → -0.297 | 0.198 → 0.199 | 1 (4 future shift) |
| I5 | StandardScaler fitted on all rows | Sharpe (annual, after costs) | 0.145 → 0.179 | -0.275 → -0.267 | 0.154 → 0.168 | missed |
| I6 | optimistic intrabar order (TP credited when both touched) | barrier win rate | 0.443 → 0.447 | 0.455 → 0.461 | 0.437 → 0.439 | 2 (6 SL/TP inside bar) |
| I6 | optimistic intrabar order (TP credited when both touched) | mean trade return (bp) | 3.698 → 4.804 | -1.869 → -0.189 | 4.038 → 4.726 | 2 (6 SL/TP inside bar) |
| I7 | best variant chosen by test Sharpe, reported as out-of-sample | Sharpe reported (best of family) | 0.145 → 0.368 | -0.275 → 0.710 | 0.154 → 0.512 | 1 (5 selection on test) |
| I7 | best variant chosen by test Sharpe, reported as out-of-sample | naive PSR of the selected variant (N = 1) | 0.9708 | 0.9997 | — | 1 (5 selection on test) |
| I7 | best variant chosen by test Sharpe, reported as out-of-sample | Deflated Sharpe of the selected variant | 0.034 | 0.012 | 0.004 | 1 (5 selection on test) |
| I8 | Sharpe from calendar-year returns, not annualised | Sharpe: yearly returns vs daily annualised | 0.145 → 0.162 | -0.275 → -0.343 | 0.154 → 0.152 | missed |

Notes:

- Sharpe = the bug runner's strategy (horizon 5, cost 2 bp; SPY and QQQ trade at the next open, GSPC62 at the next close). Buy & hold Sharpe at the same cost: SPY 0.329, QQQ 0.648, GSPC62 0.435.
- I7: the clean column is the pre-registered model; the buggy one is the best of the family chosen on the test period. The Deflated Sharpe is the pre-registered measure; the naive PSR (N = 1) is what the buggy pipeline would claim (post-hoc P5).
- I8 is a reporting check and has no verdict.
- GSPC62: the clean IC is already 0.105 (old index data are known to carry stale-price autocorrelation; RUN.md H9), and I1 lowers it. The price of an error depends on the data.

Scanner (leakcheck) recall on the injected code: 4 of 8 (I2, I4, I6, I7). False positives on clean code: packages/leakcheck/EVAL.md (2.32 hits per 1000 lines) and DEVIATIONS R1 (13 hits on the bench code, 0 leaks).
