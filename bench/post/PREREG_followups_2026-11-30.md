# Pre-registration: post-hoc follow-ups F1–F3 after run 1 and run 2

**Status: post-hoc follow-ups after run 1 and run 2 (not part of the frozen protocols).** `bench/PROTOCOL.md` (run 1)
and `bench/PROTOCOL_run2.md` (run 2) are frozen and stay unchanged, and so do their verdicts. Run 1 and run 2 have
already been seen, so these follow-ups are not blind tests. They only check how robust the published numbers are.
This file was written on 2026-11-29 and committed before any F1–F3 computation was run. Every result will be reported
whatever it is, including results that weaken the site. A change to anything below after this commit goes to a
"Deviations" section of the F1–F3 result file, with the date and the reason. If a change moves an estimate, both
versions are reported.

## Common settings

- Machine: the home PC (Windows, CPU only). The RTX 2070 Super GPU is not used, because nothing here needs it. The
  work directory is `D:\worker\uni\`. The bench data are read in place, read-only, from
  `<repo>\bench\data\`, and only derived result files leave the PC.
- Software: Python 3.12.14 (uv cpython-3.12.14), numpy 2.5, pandas 3.1, scipy 1.18, and feature_lab from
  `packages/feature_lab` in this branch. Each output JSON records the exact versions, the git commit of the code that
  ran, and the SHA-256 of every input file.
- Code: the branch `portfolio/us-university` at the commit that adds the F scripts. The frozen files (`bench/run_*.py`,
  `bench/lib/`, `packages/`, `bench/post/posthoc_run1.py`, `bench/post/calib_null_feature_lab.py`) are imported,
  never edited.
- Base seed: **20261130**. Each analysis cell uses `np.random.default_rng([20261130, code, L])`, where `code` is
  SPY 1, QQQ 2, GSPC62 3, N225 4, GDAXI 5, FTSE 6 and pooled run 2 = 7, and `L` is the block length.
- Outputs go to `bench/results/post_followups/{f1,f2,f3}/` (CSV, JSON and a short MD).

## F1. Block bootstrap CIs for the H3 flip-rate ratio

**Data.** The committed event files: `bench/results/run1/run_dr_struct/events.csv` (SPY, QQQ, GSPC62) and
`bench/results/run2/run_dr_struct/events.csv` (N225, GDAXI, FTSE). Only rows with `kind == "flip"` are used. Each
event is placed in time by `idx`, its trading-day bar index. `T` is the number of rows in that asset's frame as loaded
by `bench.run_common.load` (read on the home PC). Run 2 uses the same frames as run 2 itself, `rc.assets("run2")`.
A sanity gate runs before any bootstrap: the full-sample counts must equal those in `h3.csv`. For example, SPY with
flag (b) must give 14/80 against 21/179, ×1.49. If any count differs, F1 stops and the difference is reported.

**Statistic.** The ratio R = (k_with / n_with) / (k_without / n_without) of the "true" rate for flips with
displacement against flips without it. It is computed for flag (a) `disp_a` (leaky, for reference) and for flag (b)
`disp_b` (causal).

**Method (primary).** A circular moving-block bootstrap over trading days, with block length L ∈ {20, 60, 120}:
- Draw ceil(T / L) block starts uniformly on 0..T−1. Each block covers the bar indices s .. s+L−1 (mod T).
- The replicate holds every event whose `idx` falls in a drawn block. An event is counted once for every time its bar
  is covered.
- Run 10,000 replicates per cell. Flags (a) and (b) share the same draws.
- The 95% CI uses percentiles: `np.quantile(..., [0.025, 0.975], method="inverted_cdf")`.
- Degenerate replicates:
  - n_with = 0, n_without = 0, or k_with = k_without = 0 gives NaN. These replicates are dropped and their number is
    reported.
  - k_without = 0 with k_with > 0 gives +inf. These replicates are kept in the ordering.
- Each cell also reports the share of replicates with R ≤ 1 and with R ≥ 2.

**Sensitivity runs.** These are reported but do not enter the decision rules:
- the Politis–Romano stationary bootstrap with mean block length L (`bench.lib.stats.stationary_bootstrap_idx` on the
  bar index);
- an i.i.d. bootstrap over events with 10,000 replicates, which is the P1 method of `posthoc_run1.py` at 10,000
  replicates instead of 2,000.

**Cells.** Run 1: SPY, QQQ and GSPC62 × flags (a) and (b) × L. Run 2: N225, GDAXI and FTSE × flags (a) and (b) × L.
The pooled run 2 cell uses the causal flag (b) and sums the counts over the three indices. Its point estimate is
(77/343) / (86/512) = ×1.34. It is computed two ways, and both are reported:
- **Synchronised blocks (primary).** Blocks of L positions are drawn on the union calendar of the trading dates of
  N225, GDAXI and FTSE. The same date windows apply to all three indices, which keeps their correlation.
- **Independent blocks.** Each index is resampled separately with its own blocks, and the counts are then summed.

**Comparison.** Each block CI is set next to the published CI that assumed independence:

| cell | published | source |
|---|---|---|
| SPY causal | 1.49 [0.75, 2.78] | P1, i.i.d. bootstrap over events |
| QQQ causal | 1.85 [1.13, 3.17], "significant" | P1, two-proportion p 0.010 |
| GSPC62 causal | 1.63 [0.65, 3.76] | P1 |
| N225 / GDAXI / FTSE causal | 1.48 [0.92, 2.36], 1.07 [0.63, 1.82], 1.41 [0.89, 2.25] | Katz log CI, DEVIATIONS S2 |
| pooled run 2 causal | 1.34 [1.01, 1.76] | Katz log CI, DEVIATIONS S2 |
| leaky flag (a) | ×5.18 / 5.11 / 20.9 (run 1), ×6.7 / 6.4 / 29.9 (run 2) | h3.csv |

**Decision rules, fixed now:**
- **F1-a.** If the 95% lower bound of the pooled run 2 causal ratio is **< 1 at L = 20** in either version
  (synchronised or independent), the site must say that the pooled ×1.34 is **not robust** to time dependence. N15 and
  every place that cites [1.01, 1.76] are rewritten to say so.
- **F1-b.** If the pooled lower bound is ≥ 1 at L = 20 but < 1 at L = 60 or 120, the site must say that the pooled
  result depends on the assumed length of dependence and give the L at which it fails.
- **F1-c.** If QQQ causal has a lower bound < 1 at L = 20, the word "significant" for QQQ in N14 is replaced by
  "significant only if events are treated as independent".
- **F1-d.** If the lower bound of the leaky flag (a) is < 2 at L = 20 on SPY or QQQ, the "five times" sentence must
  add that the block CI reaches below ×2.
- **F1-e.** Results that hold up are reported as "post hoc, robust to blocks of 20–120 days". They never upgrade a
  frozen verdict. R2-H3 stays "NOT CONFIRMED" and run 1 H3 (b) stays "NOT CONFIRMED".

## F2. P7 null calibration with 5,000 permutations and block lengths 20, 60 and 120

**Data and features.** Data: SPY only, the run 1 frame (8,497 rows, 1993-01-29 .. 2026-10-30), as in P7. Features:
the same 200 noise features as P7, 50 of each kind (`iid`, `ar09`, `ar099` and `rw`, seeds 0..49, generated by
`calib_null_feature_lab.noise_series`). The series are therefore identical to P7's, and block 20 at 5,000
permutations can be compared directly with P7's block 20 at 500 permutations.

**Method.** The feature_lab full mode path of P7, unchanged:
- `write_config`, `run_check`, `exact_pvalues` and `finalize_verdicts` with the D5 labels;
- BH per horizon over the 200 features, horizons 1, 5 and 20;
- 8 folds, embargo 20, leak_samples 5000, fold sign consistency ≥ 0.66.

A new wrapper, `bench/post/calib_null_blocks.py`, sets only `full.permutation_n = 5000` and `shared.block = L` for
L ∈ {20, 60, 120} in the config it writes, and writes to `.../f2/block_<L>/`. `shared.block` is the block of
feature_lab's block permutation (`check.py` → `block_permutation_pvalue(..., config["block"], ...)`).

**Statistics.** Each kind × horizon cell and the pooled ALL cell report:
- the **false-PASS count** (PASS + PASS(weak)) out of n, with a Wilson 95% interval;
- the share of p_exact < 0.05, with a Wilson 95% interval;
- the KS p of p_exact against the uniform distribution.

With 5,000 permutations the p floor is 1/5001, and under BH over 200 tests a single floor p survives. Unlike in P7,
the floor therefore no longer protects the count.

**Run order and budget.** P7 took 3,532 s at 500 permutations. At 5,000 permutations each block length may take
about 10 hours. The runs go in the order L = 20, 60, 120 under `bench/lowprio.py`. If the time budget runs out, the
finished block lengths are reported and the missing ones are named. The number of permutations or features is never
reduced.

**Decision rules, fixed now:**
- **F2-a.** If any false PASS appears at L = 20, N17 ("0 of 200 passed, upper bound 1.9%") is replaced with the new
  count and Wilson bounds. If the pooled false-PASS Wilson lower bound is > 5% at any L, the site must say that
  feature_lab is anti-conservative on persistent noise at the verdict level, not only at the p-value level.
- **F2-b.** If `rw` (or `ar099` at h = 20) still has a Wilson lower bound > 5% for the share of p < 0.05 at
  L = 120, the site must say that longer blocks do not fix the excess for near-unit-root features. If the share
  becomes consistent with 5% at L = 60 or 120, the site may say that, post hoc, the block of 20 was too short for
  such features.
- **F2-c.** An excess on `iid` noise (Wilson lower bound > 5%) at any L would undermine every feature_lab p-value in
  the benchmark. It is reported first, in the summary line.

## F3. A synthetic fixture and a key-number verifier

**Fixture.**
- The tests use `bench/tests/fixtures/dev_xauusd_D1.parquet` (development gold data). It is gitignored, so a fresh
  clone has no fixture, and the tests that use `dev_gold` error.
- A deterministic generator, `bench/tests/fixtures/make_synthetic_d1.py` (seed 20261130), writes a synthetic daily
  OHLCV frame with the same columns and dtypes and a similar length. The frame is committed as
  `bench/tests/fixtures/synthetic_d1.csv` (CSV, because `*.parquet` is ignored).
- `conftest.dev_gold` falls back to it when the parquet is absent. If a test asserts a property of real gold data,
  that test is changed, and the change is listed in the commit message and the F3 result file.

**Acceptance.** On a fresh `git clone` of the branch into `D:\worker\uni\fresh\`, with no `bench/data/` and no
parquet fixtures, `python -m pytest bench/tests -q` must report **0 errors and 0 failures**. Skips are allowed only
with their reasons listed. The pass/fail/skip counts before and after are reported.

**Verifier.** `bench/verify_key_numbers.py` uses the Python standard library only and reads only committed result
files:
- `bench/results/run1/run_dr_struct/h3.csv` and `bench/results/run2/run_dr_struct/h3.csv`;
- `bench/results/run1/posthoc/p1_h3_ratio_ci.csv`;
- `bench/results/run1/post/error_prices/error_prices.csv` and `bench/results/run2/run_bugs/bugs.csv`.

It recomputes the following numbers and asserts that each equals the published number at the published precision:
- **H3 run 1, flips.**
  - Flag (a): ×5.18 = (30/139) / (5/120) on SPY, ×5.11 on QQQ, ×20.9 on GSPC62.
  - Flag (b): ×1.49 = (14/80) / (21/179) on SPY, ×1.85 = (21/79) / (25/174) on QQQ, ×1.63 = (7/37) / (13/112) on
    GSPC62.
  - The SPY causal CI [0.75, 2.78] is read from p1.
- **H3 run 2, flips.**
  - Flag (b): ×1.48, 1.07 and 1.41.
  - Flag (a): ×6.7, 6.4 and 29.9.
  - Pooled causal: ×1.34 = (77/343) / (86/512), with its Katz CI [1.01, 1.76] recomputed.
- **Error prices (rank IC at h = 5, clean → buggy).**
  - I2: SPY 0.016 → 0.356, QQQ −0.014 → 0.301, GSPC62 0.105 → 0.395.
  - I3: SPY 0.014 → 0.463, QQQ −0.009 → 0.447, GSPC62 0.106 → 0.495.
  - Sharpe: I2 SPY 0.145 → 5.644 and I3 SPY 0.147 → 4.059 ("0.15 → 4.06", N10).
  - Run 2: buggy I2 and I3 ICs lie within the published 0.37–0.48.

The verifier prints one line per check and exits with a non-zero code on any mismatch.

**Decision rule (F3-a).** For any mismatch, the site number is corrected to the value in the file, or the file is
shown to be wrong. Either way, the mismatch is logged in the F3 result file. Neither case is ever silently fixed.

## What would weaken the published claims (summary)

| claim | weakened if |
|---|---|
| N15 pooled ×1.34 [1.01, 1.76] | block-20 lower bound < 1 (F1-a), or < 1 at L = 60 or 120 (F1-b) |
| N14 "significant only on QQQ" | QQQ causal block-20 lower bound < 1 (F1-c) |
| N14 "five times was look-ahead" | not weakened by a wide leaky CI; the wording changes only under F1-d |
| N17 "0 of 200 noise features passed" | any false PASS with 5,000 permutations (F2-a) |
| P7 reading "block length cause not established" | resolved either way by F2-b |
| every quoted number | any verifier mismatch (F3-a) |
