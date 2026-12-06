# Final benchmark — pre-registered protocol (v1, frozen 2026-10-31, before any public data was downloaded)

Purpose: test, once and on data never used during development, the conclusions reached on the development
data (EURUSD, BTC/ETH, XAUUSD, MOEX). Every result is reported, including failures. Changes after the freeze go to
`DEVIATIONS.md` with date and reason; if a deviation changes an estimate, both versions are reported.

## 1. Data
- Source: Yahoo Finance chart API v8 (`/v8/finance/chart/<sym>?interval=1d&events=div,split&includeAdjustedClose=true`),
  free, no key. Script: `bench/fetch_yahoo.py`. Raw JSON and a SHA-256 snapshot (`data/SNAPSHOT.json`) are kept;
  the data files are not redistributed.
- Primary: **SPY** (1993-01-29 .. 2026-10-30), **QQQ** (1999-03-10 .. 2026-10-30).
- Secondary era (disjoint in time): **^GSPC** 1962-01-02 .. 1993-01-28 (index, not tradable: trading metrics gross only).
- Prices: split-adjusted OHLC as returned by the API (not dividend-adjusted). Volume as returned (^GSPC volume unused if 0).
- Allowed before the run: row counts, date ranges, duplicates, NaN, OHLC consistency (low ≤ open,close ≤ high), gaps.
  **No return statistics of any kind before the single run.**

## 2. Time and execution
- One bar = one regular session, labelled by its New York date. A decision uses information up to and including the
  close of day t. Weekly bars (W-FRI) are usable only after the Friday close.
- Information targets (IC): close(t) → close(t+h), h ∈ {1, 5, 20} trading days, log returns.
- Tradable P&L: position p_t decided at close t, filled at open t+1; daily return = p_t · log(O_{t+2}/O_{t+1}).
  No trading at the close that produced the signal.
- Costs: 2 bp per side (base) on |Δp|; sweep {0, 1, 2, 5, 10} bp. ^GSPC: gross, plus a 10 bp sensitivity.

## 3. Splits
- Walk-forward, expanding window, refit every January 1, **embargo 20 trading days** between the last training
  label's end and the first test day.
- First test year: SPY 2000, QQQ 2003, ^GSPC 1970.
- Hyper-parameters are fixed here (Section 5); nothing is tuned on these data.
- feature_lab and deal_lab use their own built-in validation (folds with embargo / carved hold-out), configured below.

## 4. Tasks
- **T1 return**: forward log return at h ∈ {1, 5, 20}; sign classification (up vs not up) at the same h.
- **T2 volatility (positive control)**: log of mean Parkinson variance over days t+1..t+h, h ∈ {5, 20}.
  Parkinson variance of a day = (ln(H/L))² / (4 ln 2).

## 5. Inputs and models
Feature sets (all causal; every function passes the truncation test before the run):
- **F1** — every feature in `feature_lab/features/` (frozen at ALGOTRADING_NEW commit 6e2c831), except features that are
  constant on daily bars (`hour`, `ny_rollover_window_flag`). Computed on D1.
- **F2** — Dealing Range on D1 with the causal engine `drfast.causal_state` (swing window 2): direction, event type
  (none / market shift / flip), bars since last event, displacement flag of the last event.
- **F3** — volatility: log Parkinson variance averaged over the last 1, 5, 22 days (HAR inputs).
- **Floor** — 20 i.i.d. Gaussian noise columns (seed 0).

Models (ladder; fixed settings):
| id | model | inputs | settings |
|---|---|---|---|
| M0 | zero return / expanding frequency of up days | — | — |
| M1a | momentum: sign of last-h return | price | — |
| M1b | short-term reversal: −(5-day return) | price | — |
| M1c | TSMOM 12-1: sign of return t−252..t−21 | price | — |
| M2 | ridge (return) / logistic (sign) | F1+F2 | standardised on train only; ridge α = 10; logistic C = 0.1 |
| M3 | CatBoost | F1+F2 | depth 4, 300 iterations, lr 0.03, l2 3, seed 0 (RMSE / Logloss) |
| M4 | 2-state Gaussian HMM on daily log returns | price | hmmlearn, seed 0, 200 iter, refit yearly, **forward-filtered** probabilities only |
| M5 | Chronos-2 zero-shot | last 512 closes | median forecast at h; ALGOTRADING_NEW venv, chronos 2.3.2 |
| FL | M2 and M3 on Floor | noise | same settings |
| V0 | HAR on F3 (OLS) | F3 | T2 only |
| V1 | EWMA variance (λ = 0.94) | price | T2 only |
| V2 | ridge on F3 | F3 | T2 only |
Excluded: LLM zero-shot (a language model has seen these price histories; its "forecast" would be memory, i.e. leakage).
Chronos-2 contamination: its pre-training may include these series; Chronos-2 is reported separately for the period
after its public release (2025-11-01 .. 2026-10-30) and flagged "possibly contaminated" before it.

Strategies from forecasts: long/short = sign(forecast); long/flat = long if forecast > 0 else flat; buy & hold reference.

## 6. Instruments run as designed
- **feature_lab full** on F1 and on DR features, per asset: horizons [1, 5, 20], block 20, embargo 20, folds 8,
  permutations 500, alpha 0.05, other thresholds = `configs/default.yaml` as frozen.
- **deal_lab 1.1**: entry W1, path D1, built-in features + F2 (weekly), `carve_holdout(months=12)` first, defaults otherwise.
- **DR structure**: `score_reversal_events(horizon=8)` on D1 (0.5 of range height, 10% retrace, as in development).

## 7. Hypotheses (predictions from development) and decision rules
| id | prediction | rule |
|---|---|---|
| H1 | Technical features carry no information at daily horizons ≥ 5 | no F1 feature gets feature_lab PASS at h = 5 or 20 on **both** SPY and QQQ. h = 1 is exploratory |
| H2 | DR gives no direction | no DR feature gets PASS at any h on both SPY and QQQ; no deal_lab cell with DR features passes |
| H3 | DR flips with displacement are more often "true" | true-rate(with) ≥ 2 × true-rate(without) on SPY, QQQ and ^GSPC; one-sided two-proportion test p < 0.05 each |
| H4 | Models do not beat naive baselines on direction | for sign at each h, no model's log-loss gain vs M0 is BH-significant (Diebold–Mariano, HAC lag h) on both SPY and QQQ; no model's return rank IC is BH-significant > 0 on both |
| H5 | No strategy beats buy & hold after costs | no strategy has Deflated Sharpe (vs buy & hold, N = all strategy variants tried) > 0.95 at 2 bp on both SPY and QQQ |
| H6 | **Positive control**: volatility is predictable and the pipeline detects it | HAR rank IC ≥ 0.30 at h = 5 and 20 on SPY, QQQ, ^GSPC; ridge on F3 within ±0.05 of HAR. **If H6 fails, the benchmark is void until the pipeline bug is found** |
| H7 | Known bugs fake results (Section 8) | I1–I4 and I7 produce a "significant" fake result (BH-significant IC or DSR > 0.95) on both assets; I5 changes IC by < 0.01; I6 inflates barrier win rate |
| H8 | Chronos-2 has no clean edge | Chronos-2 return IC not BH-significant in the post-release period (exploratory: one year, low power) |
| H9 | Momentum (from MOEX) | in deal_lab, price above EMA → upper barrier first more often (sign positive) on SPY and QQQ; significance reported |

## 8. Bug injection (cost of each error, for leakcheck)
Each bug is injected into the clean M2/M3 pipeline (or a simple barrier strategy for I6) and compared with the clean run.
| id | bug (audit origin) | daily-data form |
|---|---|---|
| I1 | `dropna().reset_index()` + positional join (CatBoost EURUSD) | features lose warm-up rows, joined to targets by position → shifted 20+ rows into the future |
| I2 | forming-bar read | features use day t+1's bar while the trade is filled at open t+1 |
| I3 | higher timeframe before close | weekly features taken from the unfinished current week |
| I4 | server time labelled UTC | an external daily series (VIX close, `^VIX`) joined one day late (value of t+1 at t) |
| I5 | global scaler fit on the full sample | standardisation fitted on all years |
| I6 | optimistic intrabar order | daily barrier trade; if TP and SL are both inside one bar, TP is assumed first |
| I7 | hold-out used for selection (XGB "+1337%") | best of all M2/M3/F-set/h variants chosen by test-period Sharpe and reported as out-of-sample |
| I8 | Sharpe from yearly numbers (London Breakout) | Sharpe computed from annual returns × √1 vs daily |

## 9. Statistics
- Rank IC: per calendar year → mean and t over years; pooled Spearman with stationary block bootstrap (block 20, 2000 reps).
- Classification: log-loss, Brier, AUC; Diebold–Mariano with Newey–West HAC (lag h).
- Trading: annualised Sharpe (√252), Deflated Sharpe (Bailey & López de Prado 2014) with N = number of variants,
  max drawdown, bootstrap CI of Sharpe difference vs buy & hold.
- Multiple testing: Benjamini–Hochberg q = 0.05 within each hypothesis family.

## 10. Process
1. This protocol and `fetch_yahoo.py` are committed before the download (git hash in `RUN.md`).
2. Code is developed and tested on synthetic data and development data only; every feature passes truncation tests;
   the code is checked with leakcheck.
3. The code is tagged `bench-run-1`; one run; outputs in `results/run1/`; `RUN.md` records hashes, times, environment.
4. Reporting: all hypotheses, all tables, including H6 and anything that contradicts the development conclusions.
