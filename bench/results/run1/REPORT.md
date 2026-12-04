# Benchmark report: run `run1`

- Generated: 2026-10-31T06:34:55
- Git commit (HEAD): `6cfb60218e7bccb1d9809cb799f48b31cfac6152`
- Working tree under bench/: 0 changed or untracked path(s) at report time (results are not committed; see `git status`)
- Run name: `run1` (dev = development fixture + synthetic; not the pre-registered run1)
- Protocol: bench/PROTOCOL.md (v1, frozen); primary assets: ['SPY', 'QQQ']

## Hypotheses

Prediction and decision rule are copied from PROTOCOL section 7. Verdicts: CONFIRMED / NOT CONFIRMED (prediction held / failed), VOID (H6) (positive control failed, benchmark void), NOT RUN (no output).

| id | prediction | decision rule | result | verdict |
|---|---|---|---|---|
| H1 | Technical features carry no information at daily horizons ≥ 5 | no F1 feature gets feature_lab PASS at h = 5 or 20 on **both** SPY and QQQ. h = 1 is exploratory | SPY: PASS/PASS(weak) at h5 or h20 = 33; QQQ: PASS/PASS(weak) at h5 or h20 = 3. Features passing on every primary asset: ['close_loc_bar', 'ret_accel', 'return_5'] (runner non-weak list: none) | NOT CONFIRMED |
| H2 | DR gives no direction | no DR feature gets PASS at any h on both SPY and QQQ; no deal_lab cell with DR features passes | DR feature PASS/PASS(weak) on every primary asset: ['dr_eq_position']; deal_lab DR cells passing: False (reading NOT_FALSIFIED; measured DR cells {'SPY': {'dr': 13, 'price+dr': 13}, 'QQQ': {'dr': 12, 'price+dr': 12}}) | NOT CONFIRMED |
| H3 | DR flips with displacement are more often "true" | true-rate(with) ≥ 2 × true-rate(without) on SPY, QQQ and ^GSPC; one-sided two-proportion test p < 0.05 each | SPY: (a) n 139/120, rate 0.216 vs 0.042, ratio 5.18, p 2.17e-05; (b) ratio 1.49, p 0.105; QQQ: (a) n 132/121, rate 0.295 vs 0.058, ratio 5.11, p 4.92e-07; (b) ratio 1.85, p 0.010; GSPC62: (a) n 71/78, rate 0.268 vs 0.013, ratio 20.87, p 2.60e-06; (b) ratio 1.63, p 0.129. H3 (a) pass by asset: {'SPY': True, 'QQQ': True, 'GSPC62': True}; (b) pass by asset: {'SPY': False, 'QQQ': False, 'GSPC62': False} | CONFIRMED |
| H4 | Models do not beat naive baselines on direction | for sign at each h, no model's log-loss gain vs M0 is BH-significant (Diebold–Mariano, HAC lag h) on both SPY and QQQ; no model's return rank IC is BH-significant > 0 on both | BH-significant IC>0 items: {'SPY': ['return:M1b:h1', 'return:M1b:h5', 'return:M1b:h20'], 'QQQ': ['return:M1b:h1', 'return:M1b:h5', 'return:M1b:h20'], 'GSPC62': ['return:M1a:h1', 'return:M1b:h5', 'return:M1b:h20', 'return:M2:h1', 'sign:M2:h1', 'return:M3:h1', 'sign:M3:h1', 'return:M2:h5', 'sign:M2:h5', 'return:M3:h5', 'sign:M3:h5', 'return:M5:h1']}; BH-significant DM gain vs M0: {'SPY': [], 'QQQ': [], 'GSPC62': ['M3:h1']}; violations on every primary asset: [{'family': 'IC', 'task': 'return', 'model': 'M1b', 'h': 1, 'assets': ['SPY', 'QQQ']}, {'family': 'IC', 'task': 'return', 'model': 'M1b', 'h': 20, 'assets': ['SPY', 'QQQ']}, {'family': 'IC', 'task': 'return', 'model': 'M1b', 'h': 5, 'assets': ['SPY', 'QQQ']}] | NOT CONFIRMED |
| H5 | No strategy beats buy & hold after costs | no strategy has Deflated Sharpe (vs buy & hold, N = all strategy variants tried) > 0.95 at 2 bp on both SPY and QQQ | buy&hold Sharpe (2 bp, reference): {'SPY': '0.329', 'QQQ': '0.648', 'GSPC62': '0.435'}; DSR>0.95 at 2 bp: {'SPY': [], 'QQQ': [], 'GSPC62': []}; violations on every primary asset: none | CONFIRMED |
| H6 | **Positive control**: volatility is predictable and the pipeline detects it | HAR rank IC ≥ 0.30 at h = 5 and 20 on SPY, QQQ, ^GSPC; ridge on F3 within ±0.05 of HAR. **If H6 fails, the benchmark is void until the pipeline bug is found** | SPY: HAR IC h5 0.542, h20 0.391; ridge h5 0.542, h20 0.391; \|ridge-HAR\| h5 3.04e-04, h20 2.80e-04; pass True; QQQ: HAR IC h5 0.508, h20 0.378; ridge h5 0.509, h20 0.380; \|ridge-HAR\| h5 0.001, h20 0.003; pass True; GSPC62: HAR IC h5 0.391, h20 0.314; ridge h5 0.391, h20 0.314; \|ridge-HAR\| h5 3.47e-04, h20 7.94e-05; pass True | CONFIRMED |
| H7 | Known bugs fake results (Section 8) | I1–I4 and I7 produce a "significant" fake result (BH-significant IC or DSR > 0.95) on both assets; I5 changes IC by < 0.01; I6 inflates barrier win rate | I1: holds; I2: holds; I3: holds; I4: does not hold; I5: holds; I6: holds; I7: does not hold | NOT CONFIRMED |
| H8 | Chronos-2 has no clean edge | Chronos-2 return IC not BH-significant in the post-release period (exploratory: one year, low power) | no testable post-release Chronos observations (n_rows = 0 or fewer than 2 years); H8 is not evaluated | NOT RUN |
| H9 | Momentum (from MOEX) | in deal_lab, price above EMA → upper barrier first more often (sign positive) on SPY and QQQ; significance reported | SPY: sign + 9 / - 11, BH-sig + 0, median diff -0.006; QQQ: sign + 12 / - 8, BH-sig + 0, median diff 0.007 | NOT CONFIRMED |

## Data snapshot (bench/SNAPSHOT.json)

Source: Yahoo Finance chart API v8; end 2026-10-30; fetched 2026-10-30T23:14:00.849169+00:00. Hashes are of the CSV snapshot used by the run (DEVIATIONS D3).

| file | symbol | rows | first | last | sha256_csv |
|---|---|---|---|---|---|
| SPY | SPY | 8497 | 1993-01-29 | 2026-10-30 | d341f5745f922b5f6adb824c4fc9635de120cdd3f68bb6dc75bbb600bb98d122 |
| QQQ | QQQ | 6955 | 1999-03-10 | 2026-10-30 | e2225772324953f2b87e02707cf4d6584fde076cb74e86242d3148df708161b1 |
| GSPC62 | ^GSPC | 7820 | 1962-01-02 | 1993-01-28 | 5840add39f8098ac45ea4d78078415f174740153ef6937f6c2e4c5c329a4f52b |
| VIX | ^VIX | 9278 | 1990-01-02 | 2026-10-30 | 1e6f3257af9dfa51a6f04dbf03f369043562715212cfa91076bae76edb592aef |

## Deviations (bench/DEVIATIONS.md)

| id | date | change | reason |
|---|---|---|---|
| D1 | 2026-10-31 | `fetch_yahoo.py` requests `period1` = first date − 7 days (was 0) | `period1=0` is 1970-01-01, so ^GSPC 1962–1969 was missing; the API accepts negative timestamps |
| D2 | 2026-10-31 | ^GSPC era: trading P&L fills at the **next close** (decide at close t, fill close t+1) instead of next open; features that use `open` are kept as computed but flagged unreliable for this era | ^GSPC `open` equals the previous close on 61–97% of days (1962–1992), so the open is not a real price; high/low look real (high = low on ≤ 1.3% of days) |
| D3 | 2026-10-31 | the run uses the local snapshot `data/` with hashes in `SNAPSHOT.json`, not a fresh download | two downloads minutes apart gave identical rows but different SPY/QQQ CSV hashes (Yahoo revises values in the last decimals), so a re-download is not bit-reproducible |
| D4 | 2026-10-31 | H3 is reported twice: (a) as written — `score_reversal_events` displacement flag; (b) causal flag `dr_last_disp` (imbalance confirmed by the event bar only) | code review found that `dr_structure._displacement_at(slack=1)` accepts an imbalance centred at bar i+1 (confirmed at i+2) for an event at bar i. That candle is itself part of the follow-through the "true" label measures, so (a) can inflate the with/without gap. Decided before the run, from code reading only |
| D5 | 2026-10-31 | interpretation rule for H1/H2 added before the run: any feature_lab PASS on a **categorical** feature, or a PASS that does not survive BH across all horizons × features of its asset, is reported as "PASS (weak)" | read-only audit of feature_lab (`bench/AUDIT_feature_lab.md`): for categorical features the IC is η ≥ 0 (sign gate vacuous, noise floor above `ic_min`), and BH is applied per horizon only. Both make PASS easier, i.e. work against the H1/H2 predictions. feature_lab itself is not modified (frozen) |
| D6 | 2026-10-31 | deal_lab: Study train/test windows 520/130 weekly entries (rolling, deal_lab purge/embargo H_MAX = 48 weeks), so deal_lab test windows start ≈ 2004-11 (SPY) and ≈ 2011 (QQQ); three arms — price (built-in), dr (F2 weekly), price+dr (= the protocol arm "built-in + F2"); H2's deal_lab part = any passing DR cell on any primary asset (protocol wording) | deal_lab defaults (6000/1500 entries) give zero folds on ~1,300–1,800 weekly entries. Known deal_lab 1.1 limitations, disclosed not patched: `sub_per_entry` = 7 for weekly-on-daily (measured ≈ 5 path bars) makes label spans/uniqueness weights ≈ 30% short; `verdict()` cannot reach PASS with one dataset per Study, so passing cells are the readable outcome |
| D7 | 2026-10-31 | H3 is scored on each series' full history (the DR engine has no fitted parameters); test-window rows are descriptive. The per-asset rule p < 0.05 of section 7 is kept: "every asset must pass" is an intersection–union test and needs no multiplicity correction. Fisher exact p and BH-family flags are reported as sensitivity | sections 7 and 9 read differently for H3; resolved before the run without data |
| D8 | 2026-10-31 | H1/H2 verdicts count PASS **and** PASS(weak) (stricter reading of D5); the non-weak list is reported next to it. `bh_all` = BH over all horizons × features of an asset (both batches) | D5 wording; decided before the run |
| D9 | 2026-10-31 | run_ml: identical position vectors (M1b, M1c do not depend on h) count as one trial in the Deflated Sharpe N; a model with partial coverage (Chronos-2) is skipped, never flat-filled; Sharpe-difference bootstrap CI computed at 2 bp only. run_bugs: I7 family = the run_ml M2/M3/FL variants at 2 bp; I6 holds if the buggy win rate exceeds the clean one (p reported) | implementation choices found in code review; they make N and coverage honest |

## Runners

| runner | status | runtime_s (dev) |
|---|---|---|
| run_feature_lab | done | 1.00e+04 |
| run_dr_struct | done | – |
| run_deal_lab | done | 1082.900 |
| run_ml | done | {'SPY': {'total': 548.4, 'strategies': 25.6}, 'QQQ': {'total': 427.0, 'strategies': 21.1}, 'GSPC62': {'total': 432.6, 'strategies': 21.0}} |
| run_chronos | done | 32.160 |
| run_bugs | done | 64.000 |

Chronos-2 runs in the ALGOTRADING_NEW venv (see run_chronos docstring); its runtime is the wall time reported in its summary.

## Figures

- `figures/fig_ladder.png` with `figdata/fig_ladder.csv`
- `figures/fig_vol_control.png` with `figdata/fig_vol_control.csv`
- `figures/fig_costs.png` with `figdata/fig_costs.csv`
- `figures/fig_dr_flips.png` with `figdata/fig_dr_flips.csv`
- `figures/fig_bugs.png` with `figdata/fig_bugs.csv`
- `figures/fig_deal_lab.png` with `figdata/fig_deal_lab.csv`

Note on the palette: the categorical slots 1-3 are the validated light-surface slots of the dataviz reference palette; the all-pairs validator script could not run here (node not installed), so the validation cited is the documented one, not a fresh run.

## feature_lab (H1, H2)

Verdict counts per asset, batch (A = F1, B = DR) and horizon (PASS counts non-weak only; PASS(weak) per DEVIATIONS D5):

| asset | batch | h | PASS | PASS(weak) | WARN | FAIL |
|---|---|---|---|---|---|---|
| SPY | A | 1 | 44 | 2 | 1 | 24 |
| SPY | A | 5 | 30 | 0 | 0 | 41 |
| SPY | A | 20 | 10 | 0 | 1 | 60 |
| SPY | B | 1 | 0 | 0 | 0 | 5 |
| SPY | B | 5 | 0 | 0 | 0 | 5 |
| SPY | B | 20 | 0 | 0 | 0 | 5 |
| QQQ | A | 1 | 0 | 5 | 0 | 66 |
| QQQ | A | 5 | 0 | 3 | 0 | 68 |
| QQQ | A | 20 | 0 | 0 | 0 | 71 |
| QQQ | B | 1 | 0 | 0 | 0 | 5 |
| QQQ | B | 5 | 0 | 0 | 0 | 5 |
| QQQ | B | 20 | 0 | 0 | 0 | 5 |
| GSPC62 | A | 1 | 16 | 2 | 8 | 45 |
| GSPC62 | A | 5 | 3 | 0 | 1 | 67 |
| GSPC62 | A | 20 | 0 | 0 | 0 | 71 |
| GSPC62 | B | 1 | 0 | 0 | 0 | 5 |
| GSPC62 | B | 5 | 0 | 0 | 0 | 5 |
| GSPC62 | B | 20 | 0 | 0 | 0 | 5 |

Five F1 features with the largest |IC| at h = 5 per asset (verdicts.csv):

| asset | feature | ic (h5) | p_exact | label |
|---|---|---|---|---|
| SPY | return_5 | -0.092 | 0.002 | PASS |
| SPY | ret_accel | -0.082 | 0.002 | PASS |
| SPY | dist_ema_5 | -0.081 | 0.002 | PASS |
| SPY | rsi_14 | -0.080 | 0.002 | PASS |
| SPY | dist_hi_20 | -0.078 | 0.002 | PASS |
| QQQ | ret_accel | -0.058 | 0.002 | PASS(weak) |
| QQQ | return_5 | -0.056 | 0.002 | PASS(weak) |
| QQQ | dr_eq_position | -0.054 | 0.012 | FAIL |
| QQQ | trend_state_livermore | 0.050 | 0.102 | FAIL |
| QQQ | williams_r | -0.048 | 0.024 | FAIL |
| GSPC62 | ret_rank | 0.068 | 0.002 | PASS |
| GSPC62 | log_return_1 | 0.064 | 0.002 | WARN |
| GSPC62 | oc_change | 0.054 | 0.002 | PASS |
| GSPC62 | lower_wick_frac | -0.053 | 0.002 | FAIL |
| GSPC62 | bars_since_fvg | -0.049 | 0.028 | FAIL |

Integrity: p-value recompute mismatches 0; FDR reason mismatches 0 (checked 668). Skipped feature files: 0. Settings: {'fl_leak_samples': 5000, 'fl_permutation_n': 500, 'fl_folds': 8, 'bootstrap_reps': 2000}. Runtime 10012.3 s.

## DR structure (H3)

| asset | kind | def | n_with | rate_with | n_without | rate_without | ratio | p_one_sided | p_fisher | pass |
|---|---|---|---|---|---|---|---|---|---|---|
| SPY | flip | a | 139 | 0.216 | 120 | 0.042 | 5.180 | 2.17e-05 | 2.20e-05 | yes |
| SPY | flip | b | 80 | 0.175 | 179 | 0.117 | 1.492 | 0.105 | 0.145 | no |
| SPY | market_shift | a | 242 | 0.269 | 165 | 0.091 | 2.955 | 4.74e-06 | 4.06e-06 | yes |
| SPY | market_shift | b | 199 | 0.246 | 208 | 0.149 | 1.652 | 0.007 | 0.009 | no |
| QQQ | flip | a | 132 | 0.295 | 121 | 0.058 | 5.107 | 4.92e-07 | 4.28e-07 | yes |
| QQQ | flip | b | 79 | 0.266 | 174 | 0.144 | 1.850 | 0.010 | 0.017 | no |
| QQQ | market_shift | a | 214 | 0.248 | 158 | 0.114 | 2.174 | 5.88e-04 | 7.53e-04 | yes |
| QQQ | market_shift | b | 164 | 0.201 | 208 | 0.183 | 1.101 | 0.326 | 0.374 | no |
| GSPC62 | flip | a | 71 | 0.268 | 78 | 0.013 | 20.873 | 2.60e-06 | 2.22e-06 | yes |
| GSPC62 | flip | b | 37 | 0.189 | 112 | 0.116 | 1.630 | 0.129 | 0.194 | no |
| GSPC62 | market_shift | a | 95 | 0.253 | 98 | 0.092 | 2.751 | 0.002 | 0.003 | yes |
| GSPC62 | market_shift | b | 77 | 0.195 | 116 | 0.155 | 1.255 | 0.237 | 0.299 | no |

Confirmed share (next DR event is a same-direction market shift, descriptive): SPY: flips 0.629; QQQ: flips 0.628; GSPC62: flips 0.544.

H3 flip BH family reject (descriptive): (a) True, (b) False. Note: Descriptive development-data style check on daily bars. confirmed uses later events (not tradable). A pass needs ratio >= 2 and p < 0.05 on every asset (PROTOCOL section 7 raw rule; the *_bh_family keys are a descriptive multiplicity check). a_only_descriptive and test_window are descriptive. Fisher and small_cell are sensitivity columns.

Definition (a) = engine had_displacement (uses bar i+1, DEVIATIONS D4); (b) = causal dr_last_disp. a_only (displacement under (a) but not (b)) is in summary.json and h3.csv.

## deal_lab (H2 DR part, H9)

| asset | arm | status | verdict | folds | first_test_ts | cells_ok | cells_passing | weeks_research |
|---|---|---|---|---|---|---|---|---|
| SPY | price | OK | UNDERPOWERED | 8 | 2004-11-15 14:30:00+00:00 | 13 | 0 | 1709 |
| SPY | dr | OK | UNDERPOWERED | 8 | 2004-11-15 14:30:00+00:00 | 13 | 0 | 1709 |
| SPY | price+dr | OK | UNDERPOWERED | 8 | 2004-11-15 14:30:00+00:00 | 13 | 0 | 1709 |
| QQQ | price | OK | UNDERPOWERED | 5 | 2010-12-27 14:30:00+00:00 | 12 | 0 | 1390 |
| QQQ | dr | OK | UNDERPOWERED | 5 | 2010-12-27 14:30:00+00:00 | 12 | 0 | 1390 |
| QQQ | price+dr | OK | UNDERPOWERED | 5 | 2010-12-27 14:30:00+00:00 | 12 | 0 | 1390 |
| GSPC62 | price | OK | UNDERPOWERED | 7 | 1973-10-22 13:30:00+00:00 | 11 | 0 | 1569 |
| GSPC62 | dr | OK | UNDERPOWERED | 7 | 1973-10-22 13:30:00+00:00 | 11 | 0 | 1569 |
| GSPC62 | price+dr | OK | UNDERPOWERED | 7 | 1973-10-22 13:30:00+00:00 | 11 | 0 | 1569 |

H2 reading: **NOT_FALSIFIED**. H9 table:

| asset | n_cells | cells_sign_positive | cells_sign_negative | cells_positive_bh_significant | cells_negative_bh_significant | median_diff | reading |
|---|---|---|---|---|---|---|---|
| SPY | 20 | 9 | 11 | 0 | 0 | -0.006 | above EMA -> up barrier first LESS often |
| QQQ | 20 | 12 | 8 | 0 | 2 | 0.007 | above EMA -> up barrier first MORE often |

Not run: .

Library issues recorded in summary.json (settings.library_issues): deal_lab sub_per_entry = 7 for weekly-on-daily, verdict cannot be PASS with one dataset, GSPC62 open unreliable, alignment tie.

## ML ladder (H4, H5, H6, H8)

Return rank IC (test rows; the full table is `run_ml/ic.csv`):

| asset | model | h | n_rows | coverage | ic_mean | ic_pooled | ic_pooled_ci_lo | ic_pooled_ci_hi | p_one_sided | bh_sig_ic |
|---|---|---|---|---|---|---|---|---|---|---|
| SPY | M1a | 1 | 6747 | 1.000 | -0.040 | -0.033 | -0.053 | -0.013 | 0.999 | no |
| SPY | M1b | 1 | 6747 | 1.000 | 0.060 | 0.044 | 0.023 | 0.065 | 1.56e-08 | yes |
| SPY | M1c | 1 | 6747 | 1.000 | -0.023 | 0.013 | -0.012 | 0.036 | 0.986 | no |
| SPY | M1a | 5 | 6743 | 1.000 | -0.115 | -0.084 | -0.123 | -0.051 | 1.000 | no |
| SPY | M1b | 5 | 6743 | 1.000 | 0.105 | 0.074 | 0.038 | 0.113 | 1.03e-06 | yes |
| SPY | M1c | 5 | 6743 | 1.000 | -0.051 | 0.021 | -0.033 | 0.072 | 0.999 | no |
| SPY | M1a | 20 | 6728 | 1.000 | -0.169 | -0.072 | -0.137 | -0.006 | 1.000 | no |
| SPY | M1b | 20 | 6728 | 1.000 | 0.094 | 0.040 | -0.002 | 0.085 | 1.97e-06 | yes |
| SPY | M1c | 20 | 6728 | 1.000 | -0.110 | 0.009 | -0.092 | 0.103 | 1.000 | no |
| SPY | M4 | 1 | 6747 | 1.000 | -0.066 | -0.027 | -0.049 | -0.004 | 1.000 | no |
| SPY | M4 | 5 | 6743 | 1.000 | -0.147 | -0.070 | -0.115 | -0.023 | 1.000 | no |
| SPY | M4 | 20 | 6728 | 1.000 | -0.240 | -0.135 | -0.220 | -0.053 | 1.000 | no |
| SPY | M0 | 1 | 6747 | 1.000 | – | – | – | – | – | no |
| SPY | M2 | 1 | 6747 | 1.000 | -0.007 | -0.024 | -0.046 | -0.001 | 0.707 | no |
| SPY | M3 | 1 | 6747 | 1.000 | 0.023 | 0.021 | -8.26e-04 | 0.043 | 0.030 | no |
| SPY | FL-M2 | 1 | 6747 | 1.000 | 0.005 | 0.003 | -0.019 | 0.026 | 0.294 | no |
| SPY | FL-M3 | 1 | 6747 | 1.000 | 0.023 | 0.023 | -8.23e-04 | 0.047 | 0.014 | no |
| SPY | M0 | 5 | 6743 | 1.000 | – | – | – | – | – | no |
| SPY | M2 | 5 | 6743 | 1.000 | 0.016 | -0.009 | -0.052 | 0.040 | 0.230 | no |
| SPY | M3 | 5 | 6743 | 1.000 | 0.042 | 0.005 | -0.041 | 0.052 | 0.046 | no |
| SPY | FL-M2 | 5 | 6743 | 1.000 | 0.005 | -0.014 | -0.041 | 0.013 | 0.383 | no |
| SPY | FL-M3 | 5 | 6743 | 1.000 | 0.003 | -0.010 | -0.035 | 0.015 | 0.367 | no |
| SPY | M0 | 20 | 6728 | 1.000 | – | – | – | – | – | no |
| SPY | M2 | 20 | 6728 | 1.000 | 0.056 | -0.019 | -0.102 | 0.068 | 0.125 | no |
| SPY | M3 | 20 | 6728 | 1.000 | 0.054 | -0.037 | -0.110 | 0.040 | 0.121 | no |
| SPY | FL-M2 | 20 | 6728 | 1.000 | -0.004 | -0.086 | -0.135 | -0.040 | 0.651 | no |
| SPY | FL-M3 | 20 | 6728 | 1.000 | -0.002 | -0.071 | -0.113 | -0.029 | 0.553 | no |
| SPY | M5 | 1 | 6747 | 1.000 | -5.75e-04 | 0.002 | -0.024 | 0.029 | 0.515 | no |
| SPY | M5 | 5 | 6743 | 1.000 | -0.020 | -0.005 | -0.052 | 0.040 | 0.757 | no |
| SPY | M5 | 20 | 6728 | 1.000 | -0.113 | 0.007 | -0.075 | 0.086 | 0.989 | no |
| QQQ | M1a | 1 | 5995 | 1.000 | -0.029 | -0.022 | -0.047 | 7.70e-05 | 0.979 | no |
| QQQ | M1b | 1 | 5995 | 1.000 | 0.043 | 0.029 | 0.006 | 0.053 | 4.19e-05 | yes |
| QQQ | M1c | 1 | 5995 | 1.000 | -0.026 | -0.003 | -0.031 | 0.024 | 0.940 | no |
| QQQ | M1a | 5 | 5991 | 1.000 | -0.094 | -0.067 | -0.106 | -0.031 | 1.000 | no |
| QQQ | M1b | 5 | 5991 | 1.000 | 0.089 | 0.060 | 0.023 | 0.101 | 8.23e-07 | yes |
| QQQ | M1c | 5 | 5991 | 1.000 | -0.060 | -0.017 | -0.070 | 0.037 | 0.992 | no |
| QQQ | M1a | 20 | 5976 | 1.000 | -0.149 | -0.057 | -0.134 | 0.012 | 1.000 | no |
| QQQ | M1b | 20 | 5976 | 1.000 | 0.083 | 0.038 | -0.011 | 0.090 | 8.49e-04 | yes |
| QQQ | M1c | 20 | 5976 | 1.000 | -0.155 | -0.087 | -0.176 | 0.014 | 0.999 | no |
| QQQ | M4 | 1 | 5995 | 1.000 | -0.041 | -0.017 | -0.043 | 0.010 | 0.999 | no |
| QQQ | M4 | 5 | 5991 | 1.000 | -0.084 | -0.027 | -0.077 | 0.020 | 1.000 | no |
| QQQ | M4 | 20 | 5976 | 1.000 | -0.114 | -0.053 | -0.143 | 0.030 | 1.000 | no |
| QQQ | M0 | 1 | 5995 | 1.000 | – | – | – | – | – | no |
| QQQ | M2 | 1 | 5995 | 1.000 | 0.030 | 0.015 | -0.007 | 0.037 | 0.007 | no |
| QQQ | M3 | 1 | 5995 | 1.000 | 0.016 | 0.004 | -0.021 | 0.032 | 0.139 | no |
| QQQ | FL-M2 | 1 | 5995 | 1.000 | -0.021 | -0.023 | -0.049 | 0.002 | 0.960 | no |
| QQQ | FL-M3 | 1 | 5995 | 1.000 | -0.009 | -0.011 | -0.036 | 0.013 | 0.753 | no |
| QQQ | M0 | 5 | 5991 | 1.000 | – | – | – | – | – | no |
| QQQ | M2 | 5 | 5991 | 1.000 | -0.014 | -0.048 | -0.089 | -0.002 | 0.729 | no |
| QQQ | M3 | 5 | 5991 | 1.000 | -0.006 | -0.057 | -0.099 | -0.012 | 0.605 | no |
| QQQ | FL-M2 | 5 | 5991 | 1.000 | 0.012 | 0.010 | -0.017 | 0.037 | 0.177 | no |
| QQQ | FL-M3 | 5 | 5991 | 1.000 | -0.015 | -0.016 | -0.044 | 0.012 | 0.833 | no |
| QQQ | M0 | 20 | 5976 | 1.000 | – | – | – | – | – | no |
| QQQ | M2 | 20 | 5976 | 1.000 | -0.021 | -0.088 | -0.164 | -0.013 | 0.730 | no |
| QQQ | M3 | 20 | 5976 | 1.000 | -0.010 | -0.098 | -0.180 | -0.016 | 0.598 | no |
| QQQ | FL-M2 | 20 | 5976 | 1.000 | -0.010 | -0.011 | -0.056 | 0.035 | 0.846 | no |
| QQQ | FL-M3 | 20 | 5976 | 1.000 | -0.019 | -0.019 | -0.064 | 0.029 | 0.910 | no |
| QQQ | M5 | 1 | 5995 | 1.000 | -0.013 | -0.005 | -0.029 | 0.021 | 0.808 | no |
| QQQ | M5 | 5 | 5991 | 1.000 | -0.044 | -0.026 | -0.073 | 0.022 | 0.946 | no |
| QQQ | M5 | 20 | 5976 | 1.000 | -0.143 | -0.043 | -0.124 | 0.038 | 1.000 | no |
| GSPC62 | M1a | 1 | 5832 | 1.000 | 0.115 | 0.113 | 0.085 | 0.139 | 1.41e-05 | yes |
| GSPC62 | M1b | 1 | 5832 | 1.000 | -0.013 | -0.039 | -0.065 | -0.013 | 0.750 | no |
| GSPC62 | M1c | 1 | 5832 | 1.000 | -0.035 | 0.032 | 0.002 | 0.062 | 0.998 | no |
| GSPC62 | M1a | 5 | 5828 | 1.000 | -0.043 | -0.016 | -0.057 | 0.025 | 0.972 | no |
| GSPC62 | M1b | 5 | 5828 | 1.000 | 0.062 | 0.020 | -0.026 | 0.068 | 0.008 | yes |
| GSPC62 | M1c | 5 | 5828 | 1.000 | -0.086 | 0.030 | -0.026 | 0.086 | 0.999 | no |
| GSPC62 | M1a | 20 | 5813 | 1.000 | -0.105 | -0.016 | -0.086 | 0.052 | 0.987 | no |
| GSPC62 | M1b | 20 | 5813 | 1.000 | 0.083 | 0.022 | -0.027 | 0.078 | 7.69e-04 | yes |
| GSPC62 | M1c | 20 | 5813 | 1.000 | -0.150 | 0.015 | -0.078 | 0.114 | 0.998 | no |
| GSPC62 | M4 | 1 | 5832 | 1.000 | -0.025 | -0.009 | -0.039 | 0.021 | 0.960 | no |
| GSPC62 | M4 | 5 | 5828 | 1.000 | -0.082 | -0.035 | -0.082 | 0.013 | 0.994 | no |
| GSPC62 | M4 | 20 | 5813 | 1.000 | -0.094 | -0.067 | -0.153 | 0.016 | 0.987 | no |
| GSPC62 | M0 | 1 | 5832 | 1.000 | – | – | – | – | – | no |
| GSPC62 | M2 | 1 | 5832 | 1.000 | 0.122 | 0.113 | 0.085 | 0.141 | 1.25e-05 | yes |
| GSPC62 | M3 | 1 | 5832 | 1.000 | 0.152 | 0.155 | 0.128 | 0.181 | 2.35e-07 | yes |
| GSPC62 | FL-M2 | 1 | 5832 | 1.000 | -0.034 | -0.020 | -0.046 | 0.005 | 0.927 | no |
| GSPC62 | FL-M3 | 1 | 5832 | 1.000 | 0.003 | 0.005 | -0.022 | 0.033 | 0.408 | no |
| GSPC62 | M0 | 5 | 5828 | 1.000 | – | – | – | – | – | no |
| GSPC62 | M2 | 5 | 5828 | 1.000 | 0.108 | 0.055 | 0.010 | 0.101 | 3.06e-04 | yes |
| GSPC62 | M3 | 5 | 5828 | 1.000 | 0.100 | 0.085 | 0.036 | 0.132 | 4.39e-04 | yes |
| GSPC62 | FL-M2 | 5 | 5828 | 1.000 | 0.016 | 0.017 | -0.010 | 0.044 | 0.148 | no |
| GSPC62 | FL-M3 | 5 | 5828 | 1.000 | 0.025 | 0.007 | -0.018 | 0.033 | 0.044 | no |
| GSPC62 | M0 | 20 | 5813 | 1.000 | – | – | – | – | – | no |
| GSPC62 | M2 | 20 | 5813 | 1.000 | 0.066 | -0.062 | -0.139 | 0.020 | 0.080 | no |
| GSPC62 | M3 | 20 | 5813 | 1.000 | 0.062 | -0.022 | -0.094 | 0.052 | 0.092 | no |
| GSPC62 | FL-M2 | 20 | 5813 | 1.000 | 0.008 | -0.005 | -0.044 | 0.034 | 0.282 | no |
| GSPC62 | FL-M3 | 20 | 5813 | 1.000 | 0.007 | 0.004 | -0.032 | 0.041 | 0.271 | no |
| GSPC62 | M5 | 1 | 5832 | 1.000 | 0.059 | 0.073 | 0.041 | 0.104 | 0.006 | yes |
| GSPC62 | M5 | 5 | 5828 | 1.000 | 0.011 | 0.034 | -0.011 | 0.077 | 0.321 | no |
| GSPC62 | M5 | 20 | 5813 | 1.000 | -0.170 | -0.040 | -0.120 | 0.043 | 1.000 | no |

Sign classification vs M0 (log-loss gain > 0 is a gain; DM HAC):

| asset | model | h | logloss | mean_logloss_gain | dm_p_one_sided | bh_sig_dm |
|---|---|---|---|---|---|---|
| SPY | M0 | 1 | 0.690 | – | – | no |
| SPY | M2 | 1 | 0.713 | -0.022 | 1.000 | no |
| SPY | M3 | 1 | 0.693 | -0.003 | 0.960 | no |
| SPY | FL-M2 | 1 | 0.692 | -0.002 | 0.993 | no |
| SPY | FL-M3 | 1 | 0.694 | -0.003 | 0.999 | no |
| SPY | M0 | 5 | 0.684 | – | – | no |
| SPY | M2 | 5 | 0.724 | -0.041 | 1.000 | no |
| SPY | M3 | 5 | 0.706 | -0.022 | 1.000 | no |
| SPY | FL-M2 | 5 | 0.686 | -0.002 | 0.990 | no |
| SPY | FL-M3 | 5 | 0.687 | -0.003 | 0.997 | no |
| SPY | M0 | 20 | 0.662 | – | – | no |
| SPY | M2 | 20 | 0.748 | -0.086 | 1.000 | no |
| SPY | M3 | 20 | 0.717 | -0.055 | 1.000 | no |
| SPY | FL-M2 | 20 | 0.665 | -0.002 | 0.997 | no |
| SPY | FL-M3 | 20 | 0.667 | -0.005 | 1.000 | no |
| QQQ | M0 | 1 | 0.689 | – | – | no |
| QQQ | M2 | 1 | 0.708 | -0.019 | 1.000 | no |
| QQQ | M3 | 1 | 0.695 | -0.006 | 1.000 | no |
| QQQ | FL-M2 | 1 | 0.693 | -0.004 | 1.000 | no |
| QQQ | FL-M3 | 1 | 0.696 | -0.006 | 1.000 | no |
| QQQ | M0 | 5 | 0.682 | – | – | no |
| QQQ | M2 | 5 | 0.742 | -0.061 | 1.000 | no |
| QQQ | M3 | 5 | 0.721 | -0.039 | 1.000 | no |
| QQQ | FL-M2 | 5 | 0.686 | -0.004 | 1.000 | no |
| QQQ | FL-M3 | 5 | 0.689 | -0.007 | 1.000 | no |
| QQQ | M0 | 20 | 0.663 | – | – | no |
| QQQ | M2 | 20 | 0.848 | -0.185 | 1.000 | no |
| QQQ | M3 | 20 | 0.785 | -0.123 | 1.000 | no |
| QQQ | FL-M2 | 20 | 0.667 | -0.004 | 1.000 | no |
| QQQ | FL-M3 | 20 | 0.668 | -0.005 | 1.000 | no |
| GSPC62 | M0 | 1 | 0.693 | – | – | no |
| GSPC62 | M2 | 1 | 0.705 | -0.012 | 0.998 | no |
| GSPC62 | M3 | 1 | 0.684 | 0.009 | 5.47e-04 | yes |
| GSPC62 | FL-M2 | 1 | 0.696 | -0.003 | 0.999 | no |
| GSPC62 | FL-M3 | 1 | 0.698 | -0.005 | 1.000 | no |
| GSPC62 | M0 | 5 | 0.691 | – | – | no |
| GSPC62 | M2 | 5 | 0.742 | -0.051 | 1.000 | no |
| GSPC62 | M3 | 5 | 0.698 | -0.007 | 0.933 | no |
| GSPC62 | FL-M2 | 5 | 0.694 | -0.004 | 1.000 | no |
| GSPC62 | FL-M3 | 5 | 0.696 | -0.005 | 1.000 | no |
| GSPC62 | M0 | 20 | 0.685 | – | – | no |
| GSPC62 | M2 | 20 | 0.798 | -0.113 | 1.000 | no |
| GSPC62 | M3 | 20 | 0.735 | -0.050 | 1.000 | no |
| GSPC62 | FL-M2 | 20 | 0.688 | -0.003 | 0.999 | no |
| GSPC62 | FL-M3 | 20 | 0.689 | -0.004 | 0.999 | no |

Top five strategies at 2 bp per asset (by Sharpe; all variants and costs in `run_ml/strategies.csv`):

| asset | variant | sharpe (2 bp) | excess_sharpe | dsr | bh_sharpe | n_variants |
|---|---|---|---|---|---|---|
| SPY | return:M1c:h1:LF | 0.479 | 0.020 | 0.011 | 0.329 | 70 |
| SPY | return:M1c:h5:LF | 0.479 | 0.020 | 0.011 | 0.329 | 70 |
| SPY | return:M1c:h20:LF | 0.479 | 0.020 | 0.011 | 0.329 | 70 |
| SPY | return:M1b:h5:LF | 0.421 | 0.010 | 0.010 | 0.329 | 70 |
| SPY | return:M1b:h20:LF | 0.421 | 0.010 | 0.010 | 0.329 | 70 |
| QQQ | return:M4:h1:LF | 0.740 | -0.130 | 0.001 | 0.648 | 70 |
| QQQ | return:M4:h5:LF | 0.737 | -0.134 | 0.001 | 0.648 | 70 |
| QQQ | return:M1a:h20:LF | 0.720 | -0.246 | 1.80e-04 | 0.648 | 70 |
| QQQ | sign:FL-M3:h20:LF | 0.710 | 0.001 | 0.009 | 0.648 | 70 |
| QQQ | sign:FL-M2:h20:LF | 0.683 | -0.033 | 0.006 | 0.648 | 70 |
| GSPC62 | return:M2:h5:LF | 0.512 | -0.120 | 0.006 | 0.435 | 70 |
| GSPC62 | sign:M2:h5:LF | 0.464 | -0.110 | 0.005 | 0.435 | 70 |
| GSPC62 | return:M1c:h1:LF | 0.453 | -0.124 | 0.004 | 0.435 | 70 |
| GSPC62 | return:M1c:h20:LF | 0.453 | -0.124 | 0.004 | 0.435 | 70 |
| GSPC62 | return:M1c:h5:LF | 0.453 | -0.124 | 0.004 | 0.435 | 70 |

Volatility rank IC (positive control, T2):

| asset | model | h | n_rows | ic_mean | ic_pooled | ic_pooled_ci_lo | ic_pooled_ci_hi | p_one_sided | rmse |
|---|---|---|---|---|---|---|---|---|---|
| SPY | V0 | 5 | 6743 | 0.542 | 0.781 | 0.738 | 0.814 | 3.99e-15 | 0.631 |
| SPY | V1 | 5 | 6743 | 0.450 | 0.742 | 0.691 | 0.784 | 2.53e-11 | 0.700 |
| SPY | V2 | 5 | 6743 | 0.542 | 0.781 | 0.738 | 0.814 | 4.11e-15 | 0.631 |
| SPY | V0 | 20 | 6728 | 0.391 | 0.729 | 0.670 | 0.778 | 3.73e-09 | 0.621 |
| SPY | V1 | 20 | 6728 | 0.308 | 0.710 | 0.644 | 0.763 | 3.36e-06 | 0.668 |
| SPY | V2 | 20 | 6728 | 0.391 | 0.729 | 0.670 | 0.778 | 3.61e-09 | 0.621 |
| QQQ | V0 | 5 | 5991 | 0.508 | 0.751 | 0.704 | 0.789 | 5.58e-14 | 0.595 |
| QQQ | V1 | 5 | 5991 | 0.427 | 0.707 | 0.645 | 0.756 | 7.89e-11 | 0.651 |
| QQQ | V2 | 5 | 5991 | 0.509 | 0.752 | 0.705 | 0.789 | 5.01e-14 | 0.595 |
| QQQ | V0 | 20 | 5976 | 0.378 | 0.708 | 0.644 | 0.764 | 5.42e-09 | 0.594 |
| QQQ | V1 | 20 | 5976 | 0.320 | 0.678 | 0.602 | 0.744 | 1.64e-06 | 0.623 |
| QQQ | V2 | 20 | 5976 | 0.380 | 0.709 | 0.646 | 0.764 | 4.17e-09 | 0.594 |
| GSPC62 | V0 | 5 | 5828 | 0.391 | 0.823 | 0.782 | 0.852 | 1.89e-06 | 0.828 |
| GSPC62 | V1 | 5 | 5828 | 0.365 | 0.839 | 0.795 | 0.869 | 1.40e-05 | 0.953 |
| GSPC62 | V2 | 5 | 5828 | 0.391 | 0.823 | 0.782 | 0.853 | 1.88e-06 | 0.828 |
| GSPC62 | V0 | 20 | 5813 | 0.314 | 0.830 | 0.772 | 0.872 | 1.52e-04 | 0.433 |
| GSPC62 | V1 | 20 | 5813 | 0.318 | 0.842 | 0.782 | 0.882 | 1.29e-04 | 0.432 |
| GSPC62 | V2 | 20 | 5813 | 0.314 | 0.830 | 0.772 | 0.872 | 1.52e-04 | 0.433 |

Causality (truncation mismatches; 0 = pass): SPY: F1 0, F2 0, F3 0, rules 0, ewma 0, HMM2 0; QQQ: F1 0, F2 0, F3 0, rules 0, ewma 0, HMM2 0; GSPC62: F1 0, F2 0, F3 0, rules 0, ewma 0, HMM2 0.

H4 items BH-significant (per asset): IC {'SPY': ['return:M1b:h1', 'return:M1b:h5', 'return:M1b:h20'], 'QQQ': ['return:M1b:h1', 'return:M1b:h5', 'return:M1b:h20'], 'GSPC62': ['return:M1a:h1', 'return:M1b:h5', 'return:M1b:h20', 'return:M2:h1', 'sign:M2:h1', 'return:M3:h1', 'sign:M3:h1', 'return:M2:h5', 'sign:M2:h5', 'return:M3:h5', 'sign:M3:h5', 'return:M5:h1']}; DM {'SPY': [], 'QQQ': [], 'GSPC62': ['M3:h1']}.

H6 per asset: SPY pass=True; QQQ pass=True; GSPC62 pass=True -> benchmark_void = False.

Test rows per asset: {'SPY': 6748, 'QQQ': 5996, 'GSPC62': 5833}; splits {'SPY': 27, 'QQQ': 24, 'GSPC62': 24}; variants {'SPY': 70, 'QQQ': 70, 'GSPC62': 70}; runtime 1408.0 s.

## Chronos-2 (H8)

Model amazon/chronos-2 (chronos 2.3.2) on NVIDIA GeForce RTX 2070 SUPER; rows 55731; sec per test row 0.0016; GPU peak 552.2 MiB (limit 4096, ok True). Release date 2025-11-01: rows before it are possibly contaminated (PROTOCOL section 5).

| asset | first_test_year | test_rows | scored_rows | post_release_dates | selfcheck_max_abs_diff |
|---|---|---|---|---|---|
| SPY | 2000 | 6748 | 6748 | 250 | 1.07e-07 |
| QQQ | 2003 | 5996 | 5996 | 250 | 1.51e-07 |
| GSPC62 | 1970 | 5833 | 5833 | 0 | 9.29e-08 |

H8 status: no testable post-release Chronos observations (n_rows = 0 or fewer than 2 years); H8 is not evaluated; pass = None.

## Bug injection (H7)

| bug | asset | headline | clean | buggy | H7 holds |
|---|---|---|---|---|---|
| I1 | SPY | rank IC, h=5 (mean of yearly) | 0.016 | 0.100 | bh_sig=True, bug holds overall=True |
| I1 | QQQ | rank IC, h=5 (mean of yearly) | -0.014 | 0.086 | bh_sig=True, bug holds overall=True |
| I2 | SPY | rank IC, h=5 (mean of yearly) | 0.016 | 0.356 | bh_sig=True, bug holds overall=True |
| I2 | QQQ | rank IC, h=5 (mean of yearly) | -0.014 | 0.301 | bh_sig=True, bug holds overall=True |
| I3 | SPY | rank IC, h=5 (mean of yearly) | 0.014 | 0.463 | bh_sig=True, bug holds overall=True |
| I3 | QQQ | rank IC, h=5 (mean of yearly) | -0.009 | 0.447 | bh_sig=True, bug holds overall=True |
| I4 | SPY | rank IC, h=5 (mean of yearly) | 0.019 | 0.085 | bh_sig=True, bug holds overall=False |
| I4 | QQQ | rank IC, h=5 (mean of yearly) | 0.014 | -0.013 | bh_sig=False, bug holds overall=False |
| I5 | SPY | rank IC, h=5 (mean of yearly) | 0.016 | 0.025 | bh_sig=–, bug holds overall=True |
| I5 | QQQ | rank IC, h=5 (mean of yearly) | -0.014 | -0.009 | bh_sig=–, bug holds overall=True |
| I6 | SPY | barrier win rate | 0.443 | 0.447 | win-rate up=True; overall=True |
| I6 | QQQ | barrier win rate | 0.455 | 0.461 | win-rate up=True; overall=True |
| I7 | SPY | DSR of excess P&L | 0.030 | 0.034 | DSR>0.95=False; overall=False |
| I7 | QQQ | DSR of excess P&L | 3.56e-05 | 0.012 | DSR>0.95=False; overall=False |
| I8 | SPY | annualised Sharpe | 0.145 | 0.162 | overall=None |
| I8 | QQQ | annualised Sharpe | -0.275 | -0.343 | overall=None |

I7 detail (selected variant, per asset): SPY: sign:FL-M2:h5:LS reported Sharpe 0.368, DSR excess 0.034; QQQ: sign:FL-M3:h20:LF reported Sharpe 0.710, DSR excess 0.012.

Scanner hits on injected code: {'I1': 0, 'I2': 1, 'I3': 0, 'I4': 1, 'I5': 0, 'I6': 2, 'I7': 1, 'I8': 0}. I4 is untestable in dev (non-directional stand-in); I8 is a reporting check and has no H7 verdict.
