# Results: feature_lab and deal_lab on non-market time series

**Protocol:** `generalize/PREREG_2026-11-30.md`, frozen in commit `d04b187`. Adapter helpers were added in `d08be33`. Both commits came before any download for this run. Nothing under `packages/` was changed.
**Run:** home PC, 29 November 2026, about 22:00 to 23:45 UTC, using 3 threads per process and one process per dataset.
**Code:**
- `generalize/fetch_data.py`: download and hashes.
- `generalize/run_generalize.py`: the protocol, one dataset per call.
- `generalize/summarise.py`: scores C1 to C4.

**Files:**
- `generalize/results/bike/`, `generalize/results/retail/`: CSV and JSON for every block.
- `generalize/results/claims.json`: the C1 to C4 scoring.
- `generalize/results/SNAPSHOT.json`: URLs, download times, SHA-256.
- Chart-ready CSVs for the site: `results/power_curves_all.csv` and `results/verdicts_small_vs_full.csv`.

Raw data is not committed. Both datasets are CC BY 4.0, and the prereg keeps raw files out of the repository. `fetch_data.py` re-downloads the data, and the hashes below identify it.

| file | SHA-256 |
|---|---|
| bike zip | `b70182d0…5401`, the same as recorded in the prereg |
| bike `day.csv` | `a6bcf826…18be`, the same as recorded in the prereg |
| Online Retail II zip | `572e36277c2390fbfde10664750731e0a86f55e33470d91919085f0408e67bfb` (first download, 29 November 2026 22:00 UTC) |
| `online_retail_II.xlsx` | `bcbe73b35f5b7babf197fb0cb983a11f5d9ff929078d4aa53d171b1f2df2e980` |

## 1. Verdict table against the pre-registered lines

| claim | pass line (prereg §0) | Bike Sharing | Online Retail II |
|---|---|---|---|
| **C1** A feature that reads the future is caught | L1 and L2 fail the leakage proof on both datasets (4 of 4) | **met**: L1 fails 729 of 730 checked rows, L2 fails 725 of 730 | **met**: L1 fails 602 of 603, L2 fails 598 of 603 |
| **C2** Pure noise is rejected | ≤ 1 of 20 noise features PASS or WARN at h=1 | **met**: 0 of 20 | **met**: 0 of 20 |
| **C3** A real or planted effect is found | Bike: positive control `temp_anom28` PASS or WARN at h=1. Both: planted driver of strength 0.5 found in ≥ 16 of 20 seeds | **NOT met**. The planted driver is found in 20 of 20 seeds, but the positive control is **FAIL** (IC +0.131, raw p 0.014, "IC not significant after FDR") | **met**: planted driver found in 20 of 20 seeds |
| **C4** With too little data the answer is "not enough data" | Every small-sample arm returns INSUFFICIENT, NOT DISTINGUISHABLE FROM ZERO or not assessable; never POSITIVE, NEGATIVE or PASS | **met**: 60-day power curve finds 0 of 20 at every strength. D1 on the first 60 days: n=26, INSUFFICIENT | **met**: 60-trading-day power curve finds 0 of 20 at every strength. R2 first 20 launches: INSUFFICIENT. R4 monthly growth: n=23, INSUFFICIENT |

**Consequence of the C3 miss.** Prereg §0 says: "If C3 fails on a dataset, the negative screen results on that dataset are reported as uninterpretable." This applies to bike. The FAIL verdicts there for `hum`, `windspeed`, `tomorrow_weekend` and `temp_anom28` itself are **uninterpretable**. They do not mean "no effect". The miss does not touch C1, C2 or C4 on bike, and it does not touch anything on retail.

**Why the positive control missed.** This is a description, not a re-test. The main batch has 27 features. Three of them reached the permutation floor (p = 0.002 or 0.004): `demand_dev28`, `demand_mom7` and `weathersit`. `temp_anom28` ranks fourth at p = 0.014. Benjamini-Hochberg allows 0.05 × 4/27 = 0.0074 at that rank, so the feature fails the FDR step. Its fold IC sign and size never got a vote. I fixed this design in advance: a positive control inside a 27-feature BH batch has to clear a multiple-testing bar. No re-run with a smaller batch was made, and none is reported as a result.

### Other pre-registered expectations

| expectation | result |
|---|---|
| h=7 (bike) and h=6 (retail) not assessable | As expected. 0 of 27 and 0 of 29 rows have a scored fold. Fold capacity is 11 and 10 rows against the 30 needed. Every such row is FAIL, and it is read as "not enough history". |
| L3 (outcome stored as a column) passes the proof | As expected, on both datasets: 0 mismatches, IC 1.000, PASS at h=1. This is the documented limit of the proof. It checks which rows a feature reads, not when a column became known. |
| Power: false positives ≤ 2 of 20 at every length | Met: 0 of 20 at every length on both datasets. |
| Power: MDE(731) ≤ MDE(365) on bike | Holds as an inequality, but **not for the expected reason**. MDE(731 days) = 0.05. MDE(365 days) is "> 0.5": detection is 0 of 20 at every strength, including 0.5, where the mean IC is +0.61. The prereg expected 365 days to be "just assessable" at 31 rows per fold. The `vs_trailing` outcome loses its first 27 rows to the 28-day window, which leaves about 28 rows per fold, below the hard floor of 30. So the 365-day arm is **not assessable**, not underpowered. `fold_capacity` counts raw rows, so it overstated capacity for an outcome with a warm-up window. |
| MDE retail (604 trading days) | 0.10: 8 of 20 seeds found at 0.05, 20 of 20 at 0.10. |
| Sign-flip placebo calls POSITIVE or NEGATIVE in ≤ 10% of draws | Met for all 9 arms. Bike: 3.5%, 6.0%, 0.0%, 1.0%. Retail: 6.5%, 0.0%, 9.5%, 0.0%, 3.0%. The retail first-60-launch arm, at 9.5%, is close to the line. |
| R3 controls | Met. 10 independent noise series give 8.90 effective directions (expected well above 5). The United Kingdom series plus 9 near-copies gives 1.004 (expected below 1.5). |
| R4 monthly growth INSUFFICIENT | Met: n=23. |
| R2 first 20 launches INSUFFICIENT | Met: n=20. |

## 2. All results, as printed by the tools

### 2.1 Bike Sharing (731 days; the café stand-in)

**Screen at h=1.** Outcome: tomorrow against the last four weeks. Folds 8, embargo 7, block 14, 500 permutations, BH across 27 features.

| feature | IC | p | verdict |
|---|---|---|---|
| `demand_dev28` (today against the last four weeks) | +0.421 | 0.002 | PASS |
| `demand_mom7` (today against a week ago) | +0.253 | 0.002 | PASS |
| `weathersit` (category; IC is the unsigned correlation ratio) | 0.196 | 0.004 | PASS |
| `temp_anom28` (positive control) | +0.131 | 0.014 | FAIL, not significant after FDR |
| `tomorrow_weekend` | −0.058 | 0.160 | FAIL (uninterpretable, see §1) |
| `hum` | −0.042 | 0.425 | FAIL (uninterpretable) |
| `windspeed` | −0.021 | 0.665 | FAIL (uninterpretable) |
| 20 noise features | \|IC\| ≤ 0.106 | smallest p 0.030 | all FAIL |

**Decision rules.** Payoff per decision = 2.0 × extra customers tomorrow − 300. The CI is the widest of block bootstraps 1, 5 and 20.

| arm | n | mean | 95% CI | detectable at this n | verdict | decisions needed for the observed mean |
|---|---|---|---|---|---|---|
| D1 warm day (full) | 343 | +25 | [−367, +434] | 355 | NOT DISTINGUISHABLE FROM ZERO | 38,260 |
| D2 weekday ahead (full) | 501 | −146 | [−410, +227] | 350 | NOT DISTINGUISHABLE FROM ZERO | 1,175 |
| D1, first 365 days | 174 | −101 | [−566, +521] | 452 | NOT DISTINGUISHABLE FROM ZERO | 1,612 |
| **D1, first 60 days** | **26** | **+248** | [−50, +755] | 580 | **INSUFFICIENT** | 71 at that mean; 38,260 at the full-sample mean |

- Cost sensitivity (not gating):
  - D2 at cost 600 is NEGATIVE.
  - D1 on the first 60 days at cost 150 has a CI of [+100, +905], which excludes zero, but n = 26 < 30, so the verdict is still INSUFFICIENT.
  - Every other arm at cost 150 or 600 is NOT DISTINGUISHABLE FROM ZERO, apart from D1 on the first 60 days, which stays INSUFFICIENT at every cost.
- Random-day placebo:
  - D1's mean ranks above 100% of 200 random-day means (the median random day is −229), and D2's ranks at 92.5%. Warm days are clearly busier than random days, but the extra customers do not reliably pay for a 300 shift: the two-year average is +25 per decision, with a 95% interval from −367 to +434 that includes losses.
  - D1 on the first 60 days ranks at 48.5%: two winter months look the same as random days.

### 2.2 Online Retail II (604 trading days, December 2009 to December 2011)

**Cleaning.**
- 22,523 sheet-overlap rows dropped, leaving 1,044,848 raw rows.
- Dropped next: 19,165 cancellation lines, then 6,029 lines with quantity or price ≤ 0, then 4,709 non-product codes.
- 1,014,945 lines kept. The lowest daily revenue is 3,457 GBP, so every day is positive.

**Screen at h=1.** Outcome: tomorrow's revenue against the last 24 trading days. BH across 29 features.

| feature | IC | p | verdict |
|---|---|---|---|
| `weekday` (category; unsigned) | 0.573 | 0.002 | PASS |
| `rev_mom6` | +0.177 | 0.002 | PASS |
| `n_customers` | +0.171 | 0.002 | PASS |
| `n_products` | +0.159 | 0.004 | PASS |
| `rev_dev24` | +0.157 | 0.002 | PASS |
| `days_to_xmas` | −0.087 | 0.096 | FAIL |
| `new_customer_share` | +0.050 | 0.353 | FAIL |
| `uk_share` | +0.045 | 0.311 | FAIL |
| `mean_basket` | +0.023 | 0.655 | FAIL |
| 20 noise features | \|IC\| ≤ 0.084 | smallest p 0.10 | all FAIL |

**R2 "add a product".** 257 launches between 1 December 2010 and 9 June 2011. Payoff = 0.30 × revenue in the first 180 days − 150 GBP.

| arm | n | mean (GBP) | 95% CI | verdict |
|---|---|---|---|---|
| all launches | 257 | +1,088 | [+790, +1,395] | POSITIVE (also at cost 50 and 400) |
| first 20 launches | 20 | +686 | [+292, +1,291] | **INSUFFICIENT** (also at cost 50 and 400) |
| first 60 launches (reported, not gating) | 60 | +891 | [+399, +1,787] | POSITIVE |

- The top 10 launches carry 30.5% of all launch revenue, and 79.5% within the first 20.
- Sign-flip placebo calls: 6.5%, 0% and 9.5%.

**R3 effective directions** (weekly log revenue changes, 103 weeks):

| set | effective directions | mean pairwise corr | PC1 share | ≥ 3 (deal_lab `min_directions`) |
|---|---|---|---|---|
| top 10 countries | 6.73 of 10 | 0.11 | 28% | yes |
| top 30 products (29 after one zero-variance column, see §3) | 4.69 of 29 | 0.37 | 44% | yes |
| same, refilled to 30 with the 31st product | 4.66 of 30 | 0.37 | 44% | yes |
| control: 10 independent noise series | 8.90 | 0.00 | 16% | yes |
| control: United Kingdom + 9 near-copies | 1.004 | 1.00 | 99.8% | no |

**R4 "two years of monthly numbers: enough to expand?"**

| series | n | mean log growth | 95% CI | verdict | decisions needed |
|---|---|---|---|---|---|
| monthly | 23 | +0.026 | [−0.08, +0.12] | **INSUFFICIENT** | 590 months |
| weekly | 101 | +0.003 | [−0.06, +0.07] | NOT DISTINGUISHABLE FROM ZERO | about 89,700 weeks |

## 3. Deviations from the protocol

1. **Run date.** The protocol was filed "for the run of 30 November 2026". The run took place on 29 November 2026 between about 22:00 and 23:45 UTC, after both commits. Nothing else depends on the date.
2. **Results file name.** The prereg names it `RESULTS_2026-11-30.md`. This file is `RESULTS.md`, the name the run instructions use. The content is what §3 of the prereg asks for.
3. **R3 crash and resume.**
   - The first retail pass stopped in R3: `numpy.linalg.LinAlgError: Eigenvalues did not converge`. By then the screen, leak batch, R2, R4 and the placebos were finished and written. The power curve had not started.
   - Cause: product 23843 is in the top 30 by revenue only because of one 80,995-unit line on 9 December 2011. That line falls in the dropped partial last week, so the product's weekly column is all zeros, its correlations are NaN, and the eigen solver fails.
   - Change made after seeing this: zero-variance columns are dropped and named in the output (`dropped_zero_variance`). A variant refilled with the 31st product is reported beside it. The two give 4.69 and 4.66.
   - Only R3 and the retail power curve were then run (`--resume-r3`), on the same cleaned lines saved from an identical `load_retail` call. The power curve ran once.
4. **Formula of `rev_dev24` and `demand_dev28`.** The prereg defines these as log x_t − log mean(x_{t−w+1..t}). `adapter.anomaly_feature(log=True)` computes the mean of logs instead. The run uses the prereg formula, through a small helper `dev_feature` in `run_generalize.py`. No result was computed with the other form.
5. **R4 weekly series.** Weeks start on Monday, and the partial first and last weeks are dropped. Weeks with no trading are absent rather than zero, as in the trading-day convention of §2.1, because log growth from a zero week is undefined. This choice was made before the weekly numbers were seen.
6. **Random-day placebo** was run only for the bike rules. For R2 (launches) and R4 (growth) there is no pool of "eligible days" to draw from, so only the sign-flip placebo was run there.
7. **The near-copy control** uses the United Kingdom, the top country by revenue. The copy noise has a standard deviation of 5% of that series' standard deviation.
8. **Prior exposure (prereg §0.1, repeated).** Bike Sharing had been seen in the smoke run. The outcome, the anomaly form of the positive control, embargo 7 and block 14 were chosen after that run. Online Retail II was unseen until this run.

## 4. Plain-language reading

**The question.** Both tools were built to stop me fooling myself with market data. This run asks whether the same checks do the same job on data that has nothing to do with markets: daily bike rentals (standing in for a café's customers) and two years of orders at a real UK online gift shop. One question matters most to a small business owner: *is there enough data to decide yet?*

**What held, on both datasets:**
- **Cheating features were caught.** A feature that secretly reads tomorrow's value fails the proof on almost every row it is checked on. So does a smoothed average that reads three days ahead.
- **Pure noise was rejected.** 0 of 40 noise features passed, including 20 slow-moving "weather-like" noise series.
- **A known planted effect was found.** It was found in 20 of 20 tries at strength 0.5. At strength 0, the tools reported an effect 0 times out of 100 tries across all lengths.
- **Too little data gives "not enough data".** With 60 days or 20 product launches, the tools never answered yes or no. Two cases show this best:
  - After the café's first two months, the "add a shift on warm days" rule looks good: +248 per shift, and at a lower shift cost its interval even excludes zero. deal_lab says INSUFFICIENT. Two full years later the same rule averages +25, with an interval from −367 to +434. At that size, about 38,000 decisions would be needed before it could be told apart from zero.
  - The first 20 product launches look clearly profitable, and the verdict is INSUFFICIENT. Here the full sample of 257 later agrees: POSITIVE.

  The tool does not say "no" to a small sample. It says "not yet", and it says how many more decisions are needed.
- **"Ten markets" is not ten pieces of evidence.** The shop's ten best countries move like 6.7 independent ones. Its thirty best products move like 4.7.

**What did not hold:**
- **The positive control missed.** A warm day should predict a busier tomorrow, and it does point that way (IC +0.13). But it did not survive the correction for testing 27 features at once. By the rule fixed in advance, the bike "no effect" results are therefore uninterpretable. That is reported as a miss.
- **A capacity rule overstated what it could do.** One year of bike data was expected to be just enough to assess. A warm-up window cost 27 rows, so it was not.

**What this does show.** The statistics inside feature_lab and deal_lab do not depend on prices. On two non-market series they did the following:
- caught leaks in 4 of 4 cases;
- rejected 40 of 40 noise features;
- found planted effects;
- answered "not enough data" where the data was short.

All of this used thresholds fixed before the retail data was downloaded.

**What this does not show:**
- It does not show that any rule here is a good business decision. The payoffs are stylised: 2.0 per extra customer, a shift costing 300, a 30% margin, 150 to list a product.
- The product-launch result counts only products that sold at least once. Products that were stocked and never sold are invisible in the data, so +1,088 GBP is an upper bound, not an estimate of "adding a product pays".
- The positive-control miss means the bike screen cannot be used to say that humidity or wind "does not matter".
- The leakage proof cannot see a column that was filled in with future information before it reached the frame (L3 passed with IC 1.000). That has to be checked where the data is built.
- Two datasets are two datasets, not "all time series".

**Wording for any public use** (prereg §3): verdict words exactly as printed, including "not assessable", "INSUFFICIENT" and "NOT DISTINGUISHABLE FROM ZERO". The bike positive control is reported as missed.
