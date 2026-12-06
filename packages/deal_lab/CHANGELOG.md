# Changelog

## Unreleased (after 1.1.0; version not bumped, results unchanged)

- `power.py` and `features_amp.py` (and two tests) use pandas `day_of_week`
  instead of the deprecated alias `dayofweek`. Same values. Under pandas 3.1
  the test suite went from 114,026 warnings to 1.
- `examples/quickstart.py` now runs on four independent synthetic markets
  (seeds 0-3). With one symbol both runs ended UNDERPOWERED, because the
  verdict needs three independent directions; now the no-edge run gives FAIL
  and the planted-edge run gives PASS.

## 1.1.0 — 2026-10-18

Fixes every finding of the 2026-10-18 repository audit, plus two leaks found
while writing the tests for them. Each fix has a test; the suite went from
40 to 101 tests. Results computed by 1.0 on **h1** entries stay comparable
with two exceptions: the null threshold is now measured on different data,
and a cell that passed without BH may no longer pass. **Results computed by
1.0 on h4, d1 or any non-hourly entry frame are invalid.**

### Leaks (results could be inflated)

- **Entry bars of any length** (audit HIGH). 1.0 assumed every entry bar
  lasted one hour (`SEC_H1`), so on h4 it filled three hours before the bar
  closed while the features already used the whole bar (d1: 23 hours). The bar
  length is now measured (most common spacing) or given, the close is
  `min(open + length, next open)`, and `LabelTables` carries the close times.
- **CatBoost chose its tree count on the test fold** (audit). `fit` no
  longer gets an `eval_set`, which had switched on `use_best_model`.
- **Whole-sample quantities in walk-forward** (found while testing). The
  amplitude target's anchor was the mean over all folds, test folds included,
  and the overlap weights were scaled by their whole-sample mean, which set the
  effective L2 strength from later folds. The anchor now comes from the first
  training window; weights are rescaled inside each fold. Measured: editing
  only the last fold's labels moved 1.0's first-fold dLL by 19%.
- **Hold-out boundary per symbol** (audit). Each symbol's hold-out started
  12 months before ITS last bar, so a symbol ending later did research inside
  another's hold-out. There is now one boundary for all symbols, `months`
  before the earliest last bar, stored in the lock; later symbols reuse it.

### Gates that could be skipped

- `Study.phase0()` without `calibrate()` raises `CalibrationRequired`
  (1.0 passed cells on dLL > 0 and CI alone). `allow_uncalibrated=True`
  explores with every `pass` False and verdict `UNCALIBRATED`.
- BH-FDR within the pre-registered families (spec 6.3) is applied per symbol in
  `phase0()`; the new `fdr` column is part of the pass rule. 1.0 had the
  function but never called it.
- `verdict()` measures `correlation_structure()` itself when it was skipped,
  instead of counting tickers. Unmeasurable correlation counts as one direction.
- `Holdout.research()` checks a hash of the research window (newer bars may be
  appended; revised history is refused). `confirmation()` opens once per
  symbol; `again=True` reopens and every opening is written to the lock.
- `calibrate()` refuses before the hold-out is carved.

### Calibration

- **Null on the data itself.** For directional targets the null and the power
  curve are built from the research slice (`power.signflip_market`): every
  entry bar, with its path bars, is mirrored on a coin toss. Calendar, gaps,
  volatility clustering and bar shapes stay real; the next bar's direction
  becomes unpredictable, so P(up first) = 1/2 exactly. The planted effect uses
  the same coin. The amplitude target uses a constant-volatility synthetic
  market on the data's calendar. `calibrate(synthetic=True)` restores 1.0.
- `n_null` default 20 (was 8). A cell is eligible only if at least half of the
  null runs produced it; cells without a null get no threshold (1.0 used 0).
- Power-curve detection uses the full pass rule (`phase0.cell_pass`), BH
  included.
- `Study.calibrate(per_symbol=True)` calibrates each symbol on its own data;
  otherwise a warning names symbols whose bar length or path resolution differ
  from the calibrated one.
- No `groupby.apply(include_groups=...)`: works on pandas 2.0–3.x.

### Data contract

- Naive timestamps raise `DataError` unless `tz=` names their zone. Aware
  timestamps are converted to UTC (1.0 kept the zone, so hour features meant
  local time). Epoch numbers are read as UTC in s/ms/us/ns.
- `stamp="close"` (or a pair for entry/path) shifts close-stamped files to
  open stamps. `Dataset.alignment()` checks that path bars reproduce the
  entry bars; a better fit with a one-bar shift raises a `DataWarning`.
- NaN or infinite prices are dropped with a `DataWarning` (they used to
  poison the running max/min); duplicate timestamps now warn too.
- `frame_hash` hashes timestamps as nanoseconds whatever the stored resolution.

### EV layer

- Stops gapped through fill at the gap: the loss is `k + gap` (ATR units) when
  the touching path bar opens beyond the stop. Take-profits stay at `k`.
- `CostModel(spread, commission_bp_per_side, slippage_atr, carry_bp_per_day)`
  for any symbol, passed as `costs=`; unknown symbols raise with instructions.
  The three built-in symbols keep their 1.0 numbers.

### Smaller fixes

- Touch tables switch to int32 when a horizon spans more than 32766 path bars
  (d1 on m1); int16 silently recorded late touches as "never".
- `select_lambda` purges by bar index (`ts_idx`) as documented; 1.0 ignored
  the argument and purged rows.
- The offset prior is the declared constant `phase0.OFFSET_PRIOR_M = 100`.
  1.0 called it empirical Bayes but always fell back to the same 100.
- `audit.power`: negative autocorrelation no longer inflates `n_effective`
  above `n`.
- `power.trade_fingerprint(entry_times, sides)` replaces the crude
  `(trade_count, win_rate)` fingerprint.

### Packaging

- Version from one place (`deal_lab.__version__`), `py.typed`, typed public API
  exported from `deal_lab`, sdist with tests and docs, `parquet` extra,
  `deal-lab --version`, CLI options `--tz --stamp --path-stamp --bar-seconds
  --n-entry --synthetic-null`.
- Tested on Python 3.10 with numpy 1.24 / pandas 2.0 / scipy 1.10, and on
  Python 3.12 with numpy 2.5 / pandas 3.0 / scipy 1.18.
- Renamed parameter `sub_per_h1` → `sub_per_entry` (old name still accepted).

## 1.0.0 — 2026-08-20

First installable release.
