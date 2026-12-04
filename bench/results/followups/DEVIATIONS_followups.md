# Follow-ups F1–F3: independent verification and deviations

Verification on 2026-11-30 of the F1–F3 follow-ups pre-registered in `bench/post/PREREG_followups_2026-11-30.md`
(commit 5c54a9e). The result files are in `bench/results/post_followups/{f1,f2,f3}/`. This file changes no result and
no frozen verdict. It records what was checked and what departs from the pre-registration.

## 1. Order of commits

The home PC runs on UTC+3 and the commits are stamped +0100, so PC time = commit time + 2 h.

| step | commit / log | time (+0100) |
|---|---|---|
| prereg F1–F3 | 5c54a9e | 21:57:25 |
| F2 wrapper `calib_null_blocks.py` | 144a001 | 22:03:53 |
| F2 run start (f2_log.txt 00:05:53 PC) | log | 22:05:53 |
| F1 run (F1.json written 00:33:32 PC, 1,301.8 s) | log | about 22:11–22:33 |
| F3 results | c94fcf0 | 22:24:26 |
| F1 results | c44a114 | 22:35:18 |
| F2 results (block_120 verdicts.csv written 02:16:42 PC) | 1d0687f | 00:18:28 (30 Nov) |

The prereg commit precedes every computation and every result commit. Each result commit comes after the end of
its run.

## 2. Code against the prereg

**F1 (`bench/post/f1_h3_block_bootstrap.py`).** The script matches the prereg on these points:
- circular moving block with ceil(T/L) starts drawn uniformly on 0..T−1;
- an event counts once for each block that covers its bar;
- 10,000 replicates, with flags (a) and (b) on the same draws;
- percentiles with `inverted_cdf`, NaN replicates dropped and +inf replicates kept;
- seeds `[20261130, code, L]`;
- synchronised blocks on the union calendar and independent blocks per index;
- the count gate runs first.

**F2 (`bench/post/calib_null_blocks.py`).** Against P7, the config differs only in `shared.block` and
`full.permutation_n` (checked by diff). The memo returns the value that feature_lab's own function computes: 1,800
hits and 0 misses for each L.

**F3.** The verifier imports the standard library only. The fixture generator reads no data, so the fixture is
purely synthetic (GARCH(1,1)). `--check` reproduces the committed CSV on the server.

Deviations not already listed in F1.md, F2.md or F3.md:

- **V1. The F1 code was not committed before it ran.** The prereg fixes the code as "the branch at the commit that
  adds the F scripts", and it asks every output JSON to record the git commit of the code that ran. The F2 wrapper
  was committed before its run (144a001). The F1 script was committed only together with its results (c44a114), and
  `F1.json` has `code_commit: null`. The only link between the committed script and the run is the SHA-256
  `2190d562…2cd091` in F1.json. It equals the committed file (checked on the server). F1.md mentions the null
  commit but does not list the late commit of the code as a deviation.
- **V2. The F3 code and results share one commit (c94fcf0).** The tests ran on a local commit 6e2808d that was
  never pushed. The claim that the pushed files are byte-identical to that commit was not re-checked here.
- **V3. Quantile method in the F1 i.i.d. sensitivity run.** The prereg calls this run "the P1 method at 10,000
  replicates". P1 uses `np.quantile` with the default linear method, and F1 uses `inverted_cdf`. This changes only
  the third decimal. The i.i.d. run does not enter any decision rule.
- **V4. F2 seeds.** The common settings give each cell `default_rng([20261130, code, L])`. F2 keeps feature_lab's
  own permutation seed (META seed or 0), as P7 did. That keeps it comparable with P7 by design, but F2.md does not
  list it as a deviation.
- **V5. Machine paths in committed files.** The following files contain `C:\Users\<PC user>\…` and `D:\worker\…`:
  - the prereg;
  - F1.md (lines 124–126);
  - F2.md (lines 127–133);
  - F3.md (lines 54 and 127–128).

  `<home>/research-venv` appears in `f3_test_counts.json`. Earlier committed run logs already contain the same
  kind of paths. There are no secrets, keys, tokens or e-mail addresses in the new files. No market data was added:
  F1 and F2 outputs are aggregates, and `synthetic_d1.csv` is synthetic. These paths must not reach the site.
  They are left unedited here, so that the committed result files stay as they were produced.
  [Public copy, December 2026: paths with a user name were replaced with `<repo>` and `<home>`; see [docs/evidence.md](../../../docs/evidence.md).]

## 3. Numbers recomputed independently

The recomputation code was written separately. It counts coverage by (idx − start) mod T < L, not by the
difference-array method of F1. It reads the committed `events.csv` and T from the F1 CSV.

| number | F1/F2 file | recomputed |
|---|---|---|
| SPY causal, L = 20 | 0.72710 [lo], 2.81810 [hi] | 0.72710, 2.81810 |
| QQQ causal, L = 20 (F1-c) | 1.08343, 3.13194 | 1.08343, 3.13194 |
| SPY leaky, L = 20 (F1-d) | 2.33824, 24.2667 | 2.33824, 24.2667 |
| pooled run 2, independent, L = 60 (lowest lower bound) | 1.00471, 1.76714 | 1.00471, 1.76714 |
| pooled Katz | 1.3365 [1.0147, 1.7603] | 1.33650 [1.01474, 1.76028] |
| F2 rw, L = 120, h = 1: share of p < 0.05 | 0.16 [0.083, 0.285] | 0.16 [0.083, 0.285] (8 of 50) |
| F2 false PASS, every L | 0 of 600 rows | 600 FAIL at each L; BH per horizon rejects nothing |
| F2 iid: highest Wilson lower bound | 0.032 | 0.032 (L = 60, h = 5) |

`bench/verify_key_numbers.py` was rerun on the server: 77 checks, 77 OK. Not reported in F2.md: rw at L = 20,
h = 1 is 0.18 [0.098, 0.308].

## 4. What changes on the site

None of the rules F1-a, F1-b, F1-c, F1-d, F2-a, F2-c or F3-a fired, and no published number changes. F1-e applies,
and F2-b fires (rw).

- **N14** (×5.18 → ×1.49, CI 0.75–2.78; QQQ ×1.85 "significant"; ×20.9 → ×1.63). The numbers and the word
  "significant" stay. If block robustness is mentioned, the wording is: "QQQ ×1.85 is significant, also with 20–120-day
  block bootstrap (lower bound 1.08–1.16, post hoc)." The "five times" sentence stays (leaky lower bound at L = 20:
  2.34 on SPY and 2.64 on QQQ, both ≥ 2).
- **N15 / pooled ×1.34.** The number stays, labelled post hoc, and the frozen R2-H3 verdict stays NOT CONFIRMED.
  The site (website/) currently gives no interval. If an interval is quoted, the wording is: "Pooled across the
  three, ×1.34 (post hoc; 95% CI [1.01, 1.76] assuming independent events; with 20–120-day block bootstrap the lower
  bound stays above 1, lowest 1.005). A modest effect of about ×1.3–1.5 is possible; a doubling is not." The
  site's earlier wording "computed after the run, assuming independence" is now out of date. The block CI no longer
  assumes independent events.
- **N17** ("0 of 200 noise features passed, upper bound 1.9%"). The number stays, and it now also holds with 5,000
  permutations at blocks 20, 60 and 120 (0 of 200 at each, Wilson upper bound 1.9%). The caveat must be extended
  (F2-b, required): "Noise that persists over time passes too often at the raw p-value level. For random-walk
  features, longer permutation blocks (up to 120 days) do not fix this: 14–16% of p-values fall below 0.05 at a
  120-day block. No noise feature passed at the verdict level." Optional (F2-b, second clause): "For AR(0.99)
  noise at the 20-day horizon, post hoc, a 20-day block was too short; at 60 and 120 days the excess goes away."
- **N18** (MDE IC about 0.03–0.04). F1–F3 do not touch it, and it stays unchanged.
