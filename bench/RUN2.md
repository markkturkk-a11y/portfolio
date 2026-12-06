# run2 record (PROTOCOL_run2.md)

## Freeze
- Protocol and code: commit `2256d1aca3aba2c662d08f669f707895104109ff` (local tag `bench-run-2`), 2026-11-14.
  SHA-256 of `bench/PROTOCOL_run2.md`: `80c7be923e3dd26834fc22a909fcb8a55e5598b402202a30ab431a12f42d4ec4`.
- Timestamp: that commit was pushed to GitHub branch `portfolio/us-university` (merge `0c5271c`) at
  2026-11-13T22:27:23Z, before the download. Private repository; not a public timestamp.
- Nothing of ^N225, ^GDAXI, ^FTSE was requested before the push.
- leakcheck on the changed files (13 heuristic hits): all intended or not about bar time. `run_bugs.py:174/177` is the
  planted I6 intrabar bug; `m1t/bugs.py:124/125` is the planted B3 bug; `fetch_yahoo.py:54` converts Yahoo session
  timestamps to the exchange's own time zone (as run1); the rest are wall-clock log times.

## Data
- Download 2026-11-13T22:27:34Z (snapshot `fetched_utc` 22:27:35Z), `fetch_yahoo.py --run run2`. Snapshot
  `bench/SNAPSHOT_run2.json` (committed; the price files in `bench/data/` are not). Quality numbers only:

| asset | rows | sample (rule of section 1) | first test year | years before the start that fail the rule | sha256 (csv) |
|---|---|---|---|---|---|
| N225 | 9,292 | 1989-01-04 .. 2026-11-12 | 1997 | 1965–1988 (high = low on almost every session) | `9b35ffb4…` |
| GDAXI | 8,331 | 1994-01-03 .. 2026-11-13 | 2002 | 1987–1993 (same) | `8adc3fc2…` |
| FTSE | 10,577 | 1985-01-02 .. 2026-11-13 | 1993 | 1984 (5 flat bars of 2%) | `9a0e9acd…` |

  Within the samples: N225 one high = low bar, GDAXI one, FTSE none; no duplicates, no OHLC inconsistency. Gaps over
  five days: N225 41 (Japanese New Year and Golden Week holidays), GDAXI 9, FTSE 0.
- Found after the run (DEVIATIONS S4, S6): N225 ends 2026-11-12 (Yahoo returned no close for 11-13); the last GDAXI
  and FTSE bars have volume 0 and may be provisional; **FTSE open equals the previous close on most sessions**
  (2000s 95%, 2010s 99.9%, 2020s 88%), so FTSE opens are not real prices. GDAXI is a total-return index; N225 and
  FTSE are price indices.

## Run
- `bench/run2.sh` at `2256d1a` (`bench-run-2`), 2026-11-14 01:28:09–01:56:23 MSK; every step rc = 0
  (dr_struct 4 s, ml 26.8 min, bugs 1.3 min, report 2 s). Log `results/run2/run2.log`.
- Process note: at about 01:5x Claude Code reported the background shell as stopped for low system memory. The
  chain had already run to the end (`RUN2 DONE` in the log); no step was repeated and nothing was rerun.
- Test rows: N225 7,316, GDAXI 6,317, FTSE 8,556. No F1 feature failed the truncation test on any index.

## Verdicts (frozen rules, `results/run2/VERDICTS.md`)

| id | prediction | verdict | numbers |
|---|---|---|---|
| R2-H6 | positive control | **CONFIRMED** | HAR rank IC h5 / h20: N225 0.45 / 0.34, GDAXI 0.53 / 0.39, FTSE 0.46 / 0.36; ridge within 0.004. The run is valid |
| R2-H3 | causal flag (b): no doubling | **NOT CONFIRMED (as predicted)** | ratios 1.48 [0.92, 2.36] (p 0.051), 1.07 [0.63, 1.82] (p 0.40), 1.41 [0.89, 2.25] (p 0.073); none reaches the 2× rule. Flag (a), known to look ahead: 6.7 / 6.4 / 29.9 |
| R2-H10 | short-term reversal | **CONFIRMED** (by a biased statistic, see readings) | M1b IC at h = 5 (mean of yearly ICs): 0.061 / 0.062 / 0.084, all BH-significant; the null bias of this statistic is ≈ +0.022 (DEVIATIONS S1) |
| R2-H7 | known bugs fake results | **NOT CONFIRMED** | I2, I3, I5, I6, I7 hold on every index (I6 and I7 cannot fail by construction, S3); **I1 holds on none**; I4 not judged |

## Readings (not verdicts)

- **R2-H6.** The pipeline finds a known signal on three new markets, at about the run1 level.
- **R2-H3.** No doubling is shown, but the data do not exclude one: the ratio CIs reach 2.36 (N225) and 2.25 (FTSE).
  Pooled over the three indices, 77/343 against 86/512 gives ×1.34 [1.01, 1.76]; test-window ratios are 1.61 and 1.64
  on N225 and FTSE. Honest reading: a modest effect of about ×1.3–1.5 with the causal flag is possible; the ×6–30 of
  flag (a) is mostly look-ahead, as in run1. The prediction "fails on all three" was a low-risk one (about 100
  events per arm). The test treats overlapping labels as independent, so p is optimistic.
- **R2-H10 — weaker than the verdict.** The rule's statistic, the mean of within-year rank ICs, is biased toward
  reversal: on simulated random walks its null mean for M1b is +0.011 / +0.022 / +0.053 at h = 1 / 5 / 20 and the
  t-test over years rejects far too often (DEVIATIONS S1). The rise of IC with horizon (0.035 → 0.134) is mostly this
  artefact. Bias-adjusted h = 5 values: N225 ≈ 0.039, GDAXI ≈ 0.040, FTSE ≈ 0.062. The unbiased reading is the pooled
  IC with its block-bootstrap CI: N225 0.034 [−0.001, 0.070], GDAXI 0.047 [0.006, 0.087], FTSE 0.068 [0.033, 0.104]
  at h = 5. So: reversal is robust on FTSE, marginal on GDAXI, not established on N225 (whose pooled IC sits at run1's
  minimum detectable effect of ≈ 0.03–0.04; no return-side positive control was run, S7). The first version of this
  record said stale prices "do not explain a reversal"; that was not tested and is withdrawn. run1's reversal
  survives on its pooled reading (P3: SPY 0.054 [0.031, 0.076]).
- **R2-H7, I1 — the failed prediction.** The positional-join bug did not fake a result here: buggy IC 0.032 / 0.006 /
  0.027, none significant. The reason is in the data, not in the code: `dropna()` dropped 3,315 (N225), 1,473 (GDAXI)
  and 3,538 (FTSE) rows (run1: 65), because three volume-based features (`cmf_20`, `mfi_14`, `vwap_dist`) are NaN where
  Yahoo reports zero index volume, almost all in the early years. The
  join then shifts features by years, not by weeks, and a feature from years later carries nothing about the next
  five days. The bug still corrupts the result (GDAXI clean IC 0.068 → buggy 0.006), but in the direction "real
  signal destroyed", not "fake signal created". Lesson: the size and even the sign of an error's price depend on
  the data, which is the point of measuring it per data set. (The buggy IC is also scored on a shorter period than the
  clean one, because the last shifted rows have no feature row.)
- **I7.** The variant chosen by test Sharpe would be reported with a naive PSR of 0.986 / 0.999 / 0.996 (Sharpe 0.41 /
  0.61 / 0.45); its DSR is 0.35 / 0.03 / 0.09. As in run1, selection on the test period looks significant and is not.
  This is a demonstration, not a test: with ~7,000 rows the best of 48 variants clears the naive bar almost surely (S3).
- **I2, I3** inflate IC to 0.37–0.48 on every index. **I5** changes IC by less than 0.004. **I6** raises the win rate
  in direction only (p 0.31–0.40), which the rule guarantees by construction (S3); FTSE's I6 enters at an open that
  is mostly not a real price (S4).
- **Secondary.** H4 (as computed): M1b is BH-significant at every horizon on every index (by the biased statistic, S1), so H4's "no model beats the
  baseline" fails because of the reversal rule again. Some ridge/CatBoost ICs are BH-significant on GDAXI and FTSE,
  and N225 has one (sign M3 h = 1), but none is significant on all three, and no model beats the base rate on sign log-loss (Diebold–Mariano, none significant).
  H5 (nominal, non-tradable P&L): no variant has DSR > 0.95; buy & hold Sharpe 0.17 / 0.30 / 0.23.
- I8 (consistency only): Sharpe from yearly returns 0.13 / 0.49 / 0.31 against the annualised daily 0.14 / 0.52 / 0.23.
