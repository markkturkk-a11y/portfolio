---
title: "Beyond markets: is there enough data to decide?"
slug: /papers/beyond-markets
status: results of one pre-registered run, 29 November 2026 (UTC)
numbers_source: generalize/RESULTS.md (every number on this page is copied from it)
---

# Beyond markets: is there enough data to decide?

**Mark Klementev · 29 November 2026 (UTC)**

## Card (home page)

> **Beyond markets.** feature_lab and deal_lab were built to stop me fooling myself with market data. I ran them, unchanged, on daily bike rentals and on two years of orders from a small UK online shop.
> They caught 4 of 4 planted leaks, rejected 40 of 40 noise features and found a planted effect in 20 of 20 tries. One of the four pre-set checks missed, and the page reports it.
> The question for any small business: after two months, a "warm day, add a shift" rule looked like +248 per shift. deal_lab said INSUFFICIENT. Two years later the same rule averaged +25, with an interval from −367 to +434.

**Headline numbers for the widget**

1. **+248 → +25.** The rule "add a shift tomorrow when today is warmer than the last four weeks": +248 per decision after the first 60 days (n = 26, verdict **INSUFFICIENT**), +25 after two years (n = 343, 95% CI [−367, +434], verdict **NOT DISTINGUISHABLE FROM ZERO**). About 38,000 decisions would be needed to tell an effect of that size apart from zero.
   *Sentence under the widget:* the tool would not say yes or no after two months, and two years of data showed why.
2. **4 of 4 leaks caught, 0 of 40 noise features passed**, on two datasets that have nothing to do with markets, with thresholds fixed before the retail data was downloaded.

---

## 1. The question

feature_lab checks whether a feature (an input known at the end of a period) predicts what comes later. deal_lab checks whether a rule that acts on such features pays after costs. Both were written for prices. Inside, they rely on general statistics:

- recomputing each feature on past data only (the **leakage proof**);
- walk-forward splits with a gap between learning and checking data (**embargo**);
- a null that keeps runs and weekly cycles intact (**block permutation**, **block bootstrap**);
- a correction for testing many ideas at once (**Benjamini-Hochberg**, a false-discovery correction);
- a verdict that can say "cannot tell yet" (**INSUFFICIENT**, **NOT DISTINGUISHABLE FROM ZERO**, **UNDERPOWERED**).

None of these steps needs a price. The question of this run is whether the same code, with the same thresholds, does the same job on series that are not markets. The question a small-business owner would ask is narrower: **is there enough data to decide yet?** Should a café add a shift on warm days, should a shop keep adding products, should it expand after two years of monthly numbers?

## 2. Why markets were the testbed

Markets publish long, free, timestamped series for thousands of instruments, decades back, at every resolution from ticks to months. They also punish mistakes: a look-ahead bug or a lucky choice among many ideas shows up as money lost on the next unseen period. That makes them a hard place to train tools that catch such mistakes. The market benchmarks are on the [benchmark page](https://markklementev01.vercel.app/papers/benchmark); the tools have their own pages, [feature_lab](https://markklementev01.vercel.app/papers/feature-lab) and [deal_lab](https://markklementev01.vercel.app/papers/deal-lab).

The same mistakes appear wherever someone forecasts a series and acts on it: demand, energy use, staffing, stock. Most of those owners have far less data than a market, often one or two years of daily or monthly numbers. That is where "is there enough data?" matters most.

## 3. Method

**Pre-registration.** The four claims, their pass lines, the datasets, rules, costs and thresholds were written into a protocol and committed (`d04b187`) before any data for this run was downloaded. The run happened once, on 29 November 2026 between about 22:00 and 23:45 UTC. Deviations are listed in [RESULTS.md §3](RESULTS.md#3-deviations-from-the-protocol).

**No change to the tools.** Nothing under `packages/` was changed. A thin adapter ([`adapter.py`](adapter.py)) turns any table into the frame the packages expect, swaps the price target for a general outcome (for example "tomorrow against the last four weeks"), and passes decisions to deal_lab's audit unchanged. 16 tests cover the adapter ([`test_adapter.py`](test_adapter.py)).

**Two datasets, both CC BY 4.0, identified by SHA-256** ([`SNAPSHOT.json`](results/SNAPSHOT.json)):

| dataset | what it is | stands in for |
|---|---|---|
| UCI Bike Sharing (Fanaee-T and Gama, 2013) | 731 days of rentals with weather, 2011–2012 | a weather-driven small business: a café, a kiosk, a rental stand |
| UCI Online Retail II | 1,014,945 cleaned order lines of a UK online gift shop, December 2009 to December 2011, 604 trading days | a real small business |

Bike Sharing had been seen once in a smoke run, and some settings were chosen after it; the protocol discloses this. Online Retail II was unseen until the run.

**Stylised payoffs**, fixed in the protocol: 2.0 per extra customer and 300 per extra shift for the café; a 30% margin on the first 180 days of sales and 150 GBP to list a product for the shop.

## 4. Controls: does the tool tell the truth when the answer is known?

Each claim has a known right answer, so a wrong answer counts as a miss.

| # | claim | how it is tested | pass line |
|---|---|---|---|
| C1 | A feature that reads the future is caught | L1 reads tomorrow's value; L2 is a 7-day centred average that reads three days ahead | both fail the leakage proof on both datasets (4 of 4) |
| C2 | Pure noise is rejected | 20 noise features per dataset: 10 independent, 10 slow-moving ("weather-like") | at most 1 of 20 passes |
| C3 | A real or planted effect is found | bike: warm-day anomaly as a known-real effect; both: a planted driver of known size | positive control passes; planted driver found in ≥ 16 of 20 seeds |
| C4 | Too little data gives "not enough data" | 60 days, 20 product launches, 23 months | never a yes or no on a small sample |

Two further checks: the audit's verdict on randomly signed payoffs (it should call a result in at most 10% of draws), and copies of one series (they should count as one independent series, not ten).

## 5. Results

### 5.1 The four claims

| claim | Bike Sharing | Online Retail II |
|---|---|---|
| C1 leaks caught | **met**: L1 fails on 729 of 730 checked rows, L2 on 725 of 730 | **met**: 602 of 603, 598 of 603 |
| C2 noise rejected | **met**: 0 of 20 pass | **met**: 0 of 20 pass |
| C3 effect found | **not met**: planted driver found in 20 of 20 seeds, but the positive control is FAIL | **met**: planted driver found in 20 of 20 seeds |
| C4 "not enough data" on small samples | **met** | **met** |

**The miss.** A warm day does point to a busier tomorrow (IC, the rank correlation with the later outcome, +0.131; raw p 0.014). The main batch tested 27 features, and at its rank the false-discovery correction required p ≤ 0.0074. So the positive control is FAIL. By the rule fixed in advance, the bike "no effect" results (humidity, wind, tomorrow-is-weekend) are **uninterpretable**: they do not show that these do not matter. No re-run with a smaller batch was made.

### 5.2 "Is there enough data?" — the same rule after two months and after two years

Rule: add a shift tomorrow when today was warmer than the last four weeks. Payoff = 2.0 × extra customers tomorrow − 300.

| arm | decisions | mean per decision | 95% CI | verdict |
|---|---|---|---|---|
| first 60 days | 26 | +248 | [−50, +755] | **INSUFFICIENT** |
| first 365 days | 174 | −101 | [−566, +521] | NOT DISTINGUISHABLE FROM ZERO |
| two years | 343 | +25 | [−367, +434] | NOT DISTINGUISHABLE FROM ZERO; about 38,260 decisions needed at this size |

*Chart (from [`verdicts_small_vs_full.csv`](results/verdicts_small_vs_full.csv)): mean and 95% interval per arm, coloured by verdict. What to look at: the early estimate sits far above the two-year one, and the tool refused to call it.*

At a shift cost of 150, the 60-day interval even excludes zero ([+100, +905]); with 26 decisions, under the floor of 30, the verdict stays INSUFFICIENT. On random days the same number of decisions averages −229 per decision (median of 200 draws). Warm days are busier than random days, but the extra customers do not reliably pay for a 300 shift: the two-year average is +25 per decision, with a 95% interval from −367 to +434 that includes losses.

The shop shows the other side. The first 20 product launches look profitable (+686 GBP per launch, CI [+292, +1,291]), and the verdict is still INSUFFICIENT. All 257 launches give +1,088 GBP, CI [+790, +1,395], **POSITIVE**. "Not yet" is not "no": here more data agreed with the early number.

Two years of monthly revenue growth (23 months) is INSUFFICIENT; at the observed growth, about 590 months would be needed. Weekly growth (101 weeks) is NOT DISTINGUISHABLE FROM ZERO.

### 5.3 How large an effect can a given history detect?

A driver of known strength (in units of the series' own day-to-day swing) was planted and the full screen was run 20 times per strength.

| history | smallest strength found in ≥ 16 of 20 seeds | false alarms at strength 0 |
|---|---|---|
| bike, 731 days | 0.05 | 0 of 20 |
| bike, 365 days | none up to 0.5 (not assessable) | 0 of 20 |
| bike, 60 days | none up to 0.5 | 0 of 20 |
| shop, 604 trading days | 0.10 | 0 of 20 |
| shop, 60 trading days | none up to 0.5 | 0 of 20 |

*Chart (from [`power_curves_all.csv`](results/power_curves_all.csv)): detection rate against planted strength, one line per history length. What to look at: the short histories stay at zero even for the strongest effect, and none of them raises a false alarm.*

With 60 days the tool found nothing even at strength 0.5. It also never reported an effect that was not there. One year of bike data was expected to be just assessable and was not: the four-week comparison window uses up 27 days, which leaves about 28 rows per fold against a floor of 30.

### 5.4 Ten countries are not ten pieces of evidence

Weekly revenue changes, 103 weeks. "Effective directions" counts how many independent series a correlated set behaves like.

| set | effective directions |
|---|---|
| top 10 countries | 6.73 of 10 |
| top 30 products (29 after one empty column) | 4.69 of 29 |
| control: 10 independent noise series | 8.90 |
| control: one country + 9 near-copies | 1.004 |

For a chain or a shop, thirty products that rise and fall together are closer to five tests than to thirty.

### 5.5 Placebos

When the decision payoffs were given random signs, the audit called POSITIVE or NEGATIVE in at most 9.5% of 200 draws for every arm (pass line 10%). The arm closest to the line is the shop's first 60 launches.

## 6. From markets to any time series

| in markets | in general |
|---|---|
| price bar, close | the value per period: customers, rentals, kWh, revenue |
| feature known at bar close | anything known at the end of period t: weather, weekday, last week's sales |
| look-ahead leak, leakage proof | "would I have had this number when deciding?" |
| forward return over h periods | the outcome after h periods, for example tomorrow against the last four weeks |
| entry rule | a decision rule: add staff, stock up, open the terrace when … |
| profit per trade | payoff per decision: extra outcome × value per unit − cost of acting |
| spread, commission, slippage | cost of acting: wages, stock, setup |
| carry, swap | holding cost per period: rent of a second site |
| ATR (average true range) | the typical period-to-period swing of the series |
| purge and embargo | a gap between learning and checking data so outcomes do not overlap |
| block permutation, block bootstrap | a null and an interval that respect weekly cycles and runs of weather |
| false-discovery correction | trying many ideas: correct for how many were tried |
| deflated Sharpe, effective trials | the best of N ideas looks better than it is because of N |
| hold-out opened once | the last months stay untouched until the rule is fixed |
| instruments, effective directions | branches, products or stations: correlated ones are not independent replications |
| INSUFFICIENT, UNDERPOWERED, power | not enough data to decide, and how much more is needed |
| session or year regimes | season or year: does the effect hold every year? |

## 7. Where it can be used

- **A small business deciding under limited data.** Before opening a second café, adding a menu item or adding staff on warm days, the owner can write the rule and its cost down, run it through the audit, and get one of three answers: positive, negative, or "not enough data yet, about N more decisions needed".
- **Any forecast built on a time series**: demand, energy load, staffing, sensor readings. The leakage proof checks that each feature uses only past rows, and the noise and placebo controls show whether a found effect is larger than chance.
- **Many related series**: branches, products, stores, stations. The effective-directions count shows how many of them are independent evidence.
- **Teaching.** The 60-days-versus-two-years table can be used to show why an early, good-looking estimate is not yet a decision.

## 8. Limitations

- **The positive control missed on bike.** The bike screen therefore cannot be used to say that humidity or wind "does not matter".
- **Payoffs are stylised**: 2.0 per extra customer, a shift costing 300, a 30% margin, 150 GBP to list a product. No rule here is shown to be a good business decision.
- **The launch result is an upper bound.** Only products that sold at least once are in the data; products stocked and never sold are invisible.
- **The leakage proof checks rows, not origins.** A column filled in with future information before it reaches the frame passes the proof (control L3 passed with IC 1.000). That has to be checked where the data is built.
- **A capacity rule overstated itself.** `fold_capacity` counts raw rows and missed the rows a warm-up window uses, so one year of bike data was not assessable as expected.
- **Prior exposure.** Bike Sharing was seen in a smoke run, and some settings were chosen after it. Online Retail II was unseen.
- **Short daily histories need the simpler tool.** deal_lab's full barrier study needs long, finely sampled data; on two years of daily data the decision audit is the part that applies.
- **Two datasets are two datasets**, not "all time series".

## 9. Files

- [`PREREG_2026-11-30.md`](PREREG_2026-11-30.md): the protocol, frozen in commit `d04b187` before the data.
- [`RESULTS.md`](RESULTS.md): verdict table, every printed result, deviations, plain-language reading.
- [`adapter.py`](adapter.py), [`test_adapter.py`](test_adapter.py): the bridge to both packages and its tests.
- [`fetch_data.py`](fetch_data.py), [`run_generalize.py`](run_generalize.py), [`summarise.py`](summarise.py): download with hashes, the protocol run, the claim scoring.
- [`results/claims.json`](results/claims.json), [`results/SNAPSHOT.json`](results/SNAPSHOT.json).
- Chart data: [`results/power_curves_all.csv`](results/power_curves_all.csv), [`results/verdicts_small_vs_full.csv`](results/verdicts_small_vs_full.csv).
- Per-dataset outputs: [`results/bike/`](results/bike/), [`results/retail/`](results/retail/).
- Raw data is not committed; `fetch_data.py` downloads it and the SHA-256 values identify it.
