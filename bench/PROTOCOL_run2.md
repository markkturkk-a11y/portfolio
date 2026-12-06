# run2 — second pre-registered benchmark on non-US indices (frozen 2026-11-14, before any run2 data was downloaded)

Status: FROZEN

Why: run1 (`PROTOCOL.md`, `RUN.md`) found errors in its own protocol: the H3 flag (a) was already known to look
ahead (R11), the S&P 500 had been used in development (R9), and the freeze was attested only by private commit times
(R10). run2 repeats only the parts that matter, with the corrections of `RUN.md` section 7, on three indices that
were never used in development. Owner decision of 2026-11-14 ("2 — letsgo"; CHALLENGE2 decision 1, option b).
Everything not stated here is as in `PROTOCOL.md` (v1) and in the frozen runner code. Changes after the freeze go to
`DEVIATIONS.md` under the heading "run2" with date and reason.

## 1. Data

- Source and script: Yahoo Finance chart API v8, `bench/fetch_yahoo.py --run run2` (same code path as run1).
  Snapshot with SHA-256 in `bench/data/SNAPSHOT_run2.json`. The data files are not redistributed.
- Assets: **^N225** (Nikkei 225, file `N225`), **^GDAXI** (DAX, `GDAXI`), **^FTSE** (FTSE 100, `FTSE`).
  Download range: from the first date Yahoo serves (requested from 1965-01-05 / 1987-12-30 / 1984-01-03) to
  **2026-11-13**, the last complete session before the freeze. Dates are local exchange session dates.
- **Sample start rule (bar quality, decided now, no prices compared over time):** the sample of an asset starts on
  1 January of the first year Y such that every full calendar year from Y to 2025 has at least 200 sessions and at
  most 1% sessions with high = low. 2026 is not judged. Rows with a missing open, high, low or close are dropped.
  `fetch_yahoo.py` applies this rule and records Y, the failing years and the per-year counts.
- **First test year = Y + 8** (at least eight years of training, as ^GSPC in run1).
- Allowed before the run: the checks printed by `fetch_yahoo.py` (rows, dates, duplicates, NaN, OHLC consistency,
  high = low, gaps). No return statistics of any kind before the single run.
- Development data sets (`RUN.md` section 7, lesson 8): EURUSD, BTC/ETH, XAUUSD (MT5 broker), MOEX equities and
  futures, US500/USTEC CFDs (2020–2026), and run1's SPY, QQQ, ^GSPC 1962–1993, ^VIX. None is a series of the
  Nikkei 225, DAX or FTSE 100. Checked on 2026-11-14 by file-name and content search of `~/research`, `~/projects`,
  `C:\bots` and the file names on D: (patterns N225, NI225, JP225, NIKKEI, GDAXI, DAX, GER30/40, DE30/40, FTSE, UK100,
  UKX): no data or code hit; the only file-name hits are a report folder whose UUID contains "de40".
- Before the freeze nothing of these three series was requested or read (no API probe, unlike run1 R10).

## 2. Time and execution

- The decision uses information up to the close of session t (as v1). Targets and IC: close(t) → close(t+h),
  h ∈ {1, 5, 20}.
- These are indices, not tradable, and their early opens are not reliable prices (the ^GSPC lesson, D2). All three
  use **next-close fills** (`trade_mode = next_close`: position decided at close t, earns close(t+1) → close(t+2)).
  Trading numbers are nominal (2 bp per side, as coded) and are not a claim about a tradable strategy.
- All three assets are **primary**: a rule "on every asset" means N225, GDAXI and FTSE.

## 3. What runs

One run of three frozen runners, in this order, at the commit tagged `bench-run-2`, outputs in `bench/results/run2/`:
1. `run_dr_struct.py --run run2` (H3).
2. `run_ml.py --run run2` (H6, H10, secondary H4/H5; models and features as v1 sections 4–5).
3. `run_bugs.py --run run2` (H7).
4. `report_run2.py --run run2` (verdicts by the rules below, `VERDICTS.md`, `verdicts.json`).

Not run: feature_lab full, deal_lab, Chronos-2 (CHALLENGE2 decision 7: only the parts that matter).
Settings as v1 (embargo 20, yearly refit, ridge α = 10, CatBoost as v1, bootstrap 2000, BH q = 0.05).
Script: `bench/run2.sh` (heavy steps one at a time, below-normal priority).

## 4. Hypotheses (predictions from run1) and decision rules

| id | prediction | rule (every asset = N225, GDAXI, FTSE) |
|---|---|---|
| R2-H6 | **Positive control**: volatility is predictable and the pipeline detects it | as v1 H6: HAR rank IC ≥ 0.30 at h = 5 and 20, ridge on F3 within ±0.05 of HAR, on every asset. **If it fails, run2 is void until the pipeline bug is found** |
| R2-H3 | With the **causal** flag (b), DR flips with displacement are **not** twice as often "true" (run1: ratios 1.5–1.85) | the test is the v1 rule on flag (b) only: ratio ≥ 2 and one-sided two-proportion p < 0.05 on every asset. Prediction: **NOT CONFIRMED**. Flag (a) is reported for reference only (known look-ahead) |
| R2-H10 | Short-term reversal exists on daily index data (run1 H4/P3) | M1b (−5-day return) return rank IC at h = 5 (`period = all`) is BH-significant (run_ml's BH family) and > 0 on every asset. Prediction: **CONFIRMED** |
| R2-H7 | Known bugs fake results | I1, I2, I3: buggy IC BH-significant (> 0) or buggy DSR > 0.95 on every asset; I5: \|ΔIC\| < 0.01 on every asset; I6: buggy win rate > clean on every asset; **I7 measured by the claim the buggy pipeline makes** (lesson 2): the naive PSR (N = 1, normal returns: Φ(SR_daily·√(n−1)), n = test rows) of the variant chosen by test Sharpe > 0.95 on every asset. Prediction: **CONFIRMED** for all six |

Secondary, reported with no new rule: H4 and H5 as computed by `run_ml.py` (on nominal, non-tradable P&L), the M1b IC
at h = 1 and 20, and flag (a) of H3.

Known limits stated now: the H3 two-proportion test treats overlapping event labels as independent (lesson 3 asked
for a block bootstrap; it is not implemented, so p is optimistic). The three indices are correlated with each other
and with the US market, though less than SPY and QQQ (0.91).

## 5. Changes against v1 (all made before the freeze, in the frozen code)

- `fetch_yahoo.py --run run2`: run2 symbols, end date, sample-start rule, `SNAPSHOT_run2.json`. run1 behaviour unchanged.
- `run_common.py`: run name `run2`, assets from the snapshot (first test year by section 1), next-close, all primary.
  run2 settings carry `fl_permutation_n = 5000` (lesson 1), unused because feature_lab is not run.
- `run_bugs.py`: **I4 is not judged in run2.** A US series (^VIX) joined by date is already in the future of a
  Tokyo or European close, so I4's clean side does not exist here; I4 runs on the dev stand-in and is reported as
  not judged. run2, like run1, requires run_ml outputs for I7.
- `report_run2.py`: the verdicts of section 4 from the outputs.

## 6. Freeze and external timestamp

- This file and the code are committed and the commit is tagged `bench-run-2` **before** `fetch_yahoo.py --run run2`
  runs. The commit is then pushed to the branch `portfolio/us-university` of a GitHub repository before the download.
  The push time recorded by GitHub is a third-party timestamp. The repository is private, so the timestamp is not
  public (owner decision 2026-11-14: nothing public now). A public hash timestamp can be added later; it would show
  only that the protocol existed by then.
- Data download time, hashes and the run log are recorded in `RUN2.md`.
