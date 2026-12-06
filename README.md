# Decision Rehearsal Lab

Statistical tools that check whether data is strong enough to act on, tested on stock indices, a café question
and an online shop.

[![tests](https://github.com/markkturkk-a11y/portfolio/actions/workflows/ci.yml/badge.svg?branch=decision-rehearsal-lab)](https://github.com/markkturkk-a11y/portfolio/actions/workflows/ci.yml?query=branch%3Adecision-rehearsal-lab) [![license: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE) ![python 3.11 | 3.12](https://img.shields.io/badge/python-3.11%20%7C%203.12-blue)

> **Three projects, one per branch:**
> **Decision Rehearsal Lab** (this branch) ·
> [Trading bot system](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system) ·
> [Web apps for student startup teams](https://github.com/markkturkk-a11y/portfolio/tree/startup-web-products)

## At a glance

Decision Rehearsal Lab is a set of statistical tools that try a decision rule on past outcomes and answer one
question before anyone acts on it: is the evidence strong enough (yes, no, or "not enough data yet")? I built it
because my own trading research had fooled me more than once, with results that came
from testing on data a model had already seen or from trying so many ideas that one looked good by luck. The most
interesting result came from a café question: a staffing rule looked like a clear win after its first two months,
the tool said "not enough data yet", and with the full record its average gain could not be told apart from zero.

Before each benchmark run I wrote down what I expected, the result each test had to reach to count, and when the
run would be thrown out, and committed it before the study's data was downloaded; after the first run I added a second
one on Japanese, German and British stock indices that I had not used in development. When a model of mine showed
a 71% win rate, I gave it to an AI assistant as if it were someone else's work and asked for an audit; tested only
on data it had not seen, the model lost money. An AI coding
assistant (Claude Code) wrote most of the benchmark code, part of the code and tests of the instruments, and much
of the documentation; it is listed as co-author on 78% of commits.

![A café rule judged after 60 days, one year and two years: the mean payoff per decision with its 95% interval and the verdict under each point](docs/figures/cafe_rule.png)

*Add a shift tomorrow when today is warmer than the last four weeks? Public bike-rental counts stand in for
customers; the payoff is made up: 2 money units per extra customer, minus 300 for the shift. Data:
[`verdicts_small_vs_full.csv`](generalize/results/verdicts_small_vs_full.csv); script:
[`make_figures.py`](docs/figures/make_figures.py).*

**Key results**

- The café rule looked like a clear win at first, but with two years of records the tool still could not tell
  whether it makes or loses money ([table](#beyond-markets-the-café-question), [all numbers](generalize/RESULTS.md)).
- In a test whose rules were written down before the study's data was downloaded, no trading strategy was shown to do
  better than simply holding the index, once trading costs and the number of strategies tried were counted
  ([run 1](bench/RUN.md)). Run 2 repeated the design on three other countries' markets, where the comparison with
  holding the index was only a side check, not a test ([run 2](bench/RUN2.md)).
- One of my own findings looked like a five-fold effect only because the code could peek slightly into the future.
  Without the peek it was too small to pass the line I had set in advance
  ([`h3.csv`](bench/results/run1/run_dr_struct/h3.csv), [chart](#dealing-range-a-finding-i-retracted)).

**Start here (3 minutes):** [![Open In Colab](https://colab.research.google.com/assets/colab-badge.svg)](https://colab.research.google.com/github/markkturkk-a11y/portfolio/blob/decision-rehearsal-lab/notebooks/start_here.ipynb) ·
[the café question](#beyond-markets-the-café-question) · [a finding I retracted](#dealing-range-a-finding-i-retracted) ·
[verify a headline in about a minute](#reproduce)

**Mark Klementev** · [my activities list, with proof](docs/activities-evidence.md) ·
[who did what, including the AI](docs/credits-and-ai.md) · [glossary](docs/glossary.md) ·
research reports: [markklementev01.vercel.app](https://markklementev01.vercel.app)

## Contents

1. [Motivation](#motivation)
2. [Approach and architecture](#approach-and-architecture)
3. [Methods](#methods)
4. [Results](#results)
5. [Validation](#validation)
6. [Reproduce](#reproduce)
7. [Limitations and threats to validity](#limitations-and-threats-to-validity)
8. [What is not public, and why](#what-is-not-public-and-why)
9. [Repository map](#repository-map)
10. [Timeline](#timeline)
11. [Credits and AI](#credits-and-ai)
12. [License and how to cite](#license-and-how-to-cite)

## Motivation

Two mistakes do most of the damage in data analysis. Try enough ideas on the same data and some will look real by
luck. Let one row of future information slip into the past and a weak idea looks brilliant. Both happened to me
before Feature Lab and Decision Lab existed:

- In April 2026 an XGBoost model in my research archive turned a simulated $100,000 into about $3.1 million on the
  same period it had been fitted to. Walk-forward tests of five related configurations, where each model only sees
  earlier data, lost money in all 20 test windows.
- In July 2026 a model of mine showed a 71% win rate in a backtest that had evaluated it on shuffled, overlapping
  training data. Tested walk-forward, the win rate fell to about 30% and the strategy lost money. Two days later a
  deeper bug turned up: after `dropna`, features had been joined to prices by row position, so each one described
  the market about 20 hourly bars away from the price it traded at. That audit, which an AI assistant ran at my
  request as if the model were someone else's, is in the
  [trading bot branch](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/research/ml-audit).

The aim is narrower than it sounds: before a decision is made from data, check whether the data can support it.
Every part exists to stop one of the two mistakes above before a result reaches a decision.

Financial markets are the main test bed. They are one of the longest public records of human decisions, and every
forecast meets the real outcome within days. The same tools also ran, unchanged, on two non-market datasets:

- Markets, tested: daily data for SPY, QQQ, the S&P 500 from 1962 to 1993, the Nikkei 225, DAX and FTSE 100.
- Small business, tested on two public datasets: a café deciding whether to add a shift on warm days (UCI Bike
  Sharing rentals stand in for customers), and a shop deciding whether new products pay (UCI Online Retail II).
- Any decision with a recorded outcome, such as hiring a shift, stocking a product or choosing a course of study:
  the aim, not yet tested beyond these. The tools need a time-stamped history of decisions and outcomes, nothing
  market-specific.

## Approach and architecture

### How it works

The lab is a chain of eight parts. Parts 2, 3, 4, 6 and 7 are in this branch (shaded blue). Part 1 is split
(blue, dashed border): its public-data loader is here, and the Moscow Exchange collector is in the trading bot
branch. Parts 5 and 8 are in the trading bot branch (grey).

```mermaid
flowchart LR
    A["1 Data loaders<br/>hashed snapshots"] --> B["2 Feature Lab<br/>is the pattern real?"]
    B --> C["3 Decision Lab<br/>is there enough evidence to act?"]
    C --> E["5 Backtesting platforms<br/>replay with costs"]
    E --> F["6 Pre-registered benchmark<br/>rules fixed before data"]
    F --> H["8 Demo bots and monitoring<br/>live check"]
    D["4 leakcheck<br/>scans code for look-ahead"] -.-> B
    D -.-> E
    G["7 Dealing Range<br/>worked example"] -.-> F
    classDef here fill:#e8f0f7,stroke:#2f6f9f,color:#1f2328
    classDef other fill:#f4f4f5,stroke:#8a8f98,color:#1f2328
    classDef partial fill:#eef4f9,stroke:#2f6f9f,stroke-dasharray:4 3,color:#1f2328
    class A partial
    class B,C,D,F,G here
    class E,H other
```

| # | Part | Question it answers | Mistake it catches | Code |
|---|---|---|---|---|
| 1 | Data loaders | Is this the same data the result came from? | silently revised data; gaps stored as "done" | [`bench/fetch_yahoo.py`](bench/fetch_yahoo.py) with SHA-256 snapshots; the [Moscow Exchange collector](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/market-data/moex) in the trading branch |
| 2 | **Feature Lab** | Does this input carry real information about what comes next? | inputs that contain future data; patterns that appear by chance | [`packages/feature_lab`](packages/feature_lab) |
| 3 | **Decision Lab** | Does this decision rule pay after costs, and is there enough data to say so? | early luck; an "edge" that is really selection or drift | [`packages/deal_lab`](packages/deal_lab) |
| 4 | leakcheck | Does this code read data from the future? | look-ahead patterns in source code (a first pass for a human, not a verdict) | [`packages/leakcheck`](packages/leakcheck) |
| 5 | Backtesting platforms | What would the rule have done, with realistic costs? | engine defaults that flip a verdict | [engine defaults](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/research/engine-defaults) in the trading branch |
| 6 | Pre-registered benchmark | Does the result survive rules written before the study's data was downloaded? | tuning after seeing results | [`bench/`](bench) |
| 7 | Dealing Range case | Does a trader's chart idea survive parts 2 to 6? | my own look-ahead | [`dr/`](dr) |
| 8 | Demo bots and monitoring | Does live behaviour match the backtest? | logs that lie; live bugs no backtest shows | [operations layer](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/infra/ops) and [tick-parity check](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system/evidence/tick-parity) in the trading branch |

Feature Lab and Decision Lab are the two instruments at the core. Feature Lab judges an input (a number computed
before the decision); Decision Lab judges a decision rule by what its decisions earned. Each can return "no", and
Decision Lab can also return "not enough data yet" with an estimate of how much more data a firm answer needs.

## Methods

Terms in this section are defined in the [glossary](docs/glossary.md).

### Feature Lab

[`packages/feature_lab`](packages/feature_lab) scores a candidate feature by its rank correlation with the
outcome (rank IC; a correlation ratio for categorical features) on each chronological fold. An embargo is trimmed
at the fold edges, so overlapping outcome windows do not leak between folds. A block permutation test gives the
p-value, (k + 1) / (n + 1) over n shuffles of whole blocks. Benjamini-Hochberg controls the false discovery rate
per horizon across the features checked together. A truncation proof recomputes the feature on data cut at sampled
dates and checks that its past values do not change. The result is PASS, WARN or FAIL per horizon. Only full mode
counts: fast mode skips the permutation test and is a quick look while writing a feature. The package's own audit
lists known weaknesses in the verdict logic ([Limitations](#limitations-and-threats-to-validity)).

### Decision Lab

[`packages/deal_lab`](packages/deal_lab) judges a decision rule by its recorded outcomes after costs. For trading
rules it labels each decision by which barrier the price touches first, compares a model with and without the
candidate features on log-loss (dLL, with an identical intercept), and fills at the next path bar's open. Its main
safeguards:

- a null built from the data itself, by mirroring each bar's direction on a coin toss, so calendar, gaps and
  volatility stay real while direction becomes unpredictable;
- a power curve: a planted effect of growing size, scored with the full pass rule, so a "fail" can be told apart
  from a blind instrument;
- block bootstraps at three block lengths, with the verdict gated on the widest interval;
- Benjamini-Hochberg within pre-registered families, per symbol;
- a hold-out carved first, before anything is measured. The research slice is hash-checked on every use, and
  every opening of the hold-out is written to a lock file. This protects against accidents, not against someone
  deleting the lock on purpose;
- a count of independent directions (the participation ratio of the return-correlation eigenvalues). Twenty
  correlated tickers are not twenty replications, and a yes needs at least three effective directions.

For a plain list of outcomes, such as the café's daily payoffs, its audit mode (`deal-lab audit`) reports the mean,
the widest block-bootstrap interval, how concentrated the gains are, and the verdict. Below 30 decisions it returns
"not enough data yet". It also estimates how many decisions in total would be needed to tell the observed mean
apart from zero. The package is
still called `deal_lab` (a deal is one decision with a recorded outcome), because the frozen benchmark files refer
to it by that name.

### leakcheck

[`packages/leakcheck`](packages/leakcheck) matches ten regular-expression patterns, line by line, against Python,
MQL5 and notebook code. Each pattern stands for a known look-ahead or selection mistake, such as `shift(-1)` or a
maximum taken over test data. The patterns come from a Claude Code skill in my private research repository,
committed with the AI assistant as co-author on 19 October 2026; its checklist lists seven errors found in an audit
of that repository the day before. I packaged the patterns as a tool and evaluated them on the benchmark's injected
bugs ([`EVAL.md`](packages/leakcheck/EVAL.md)): it flagged 4 of the 8 planted cases (seven errors and one consistency
check). The misses need the meaning of the code, not its text. A hit is a line for a person to read, not a verdict.

### The pre-registered benchmark

[`bench/`](bench) holds two runs whose hypotheses, data, tests and pass lines were committed before the data was
downloaded. Each then ran once. The model ladder runs from fixed rules through ridge and logistic regression,
CatBoost, a hidden Markov model and the Chronos-2 forecasting model, and repeats the learned models on 20 columns
of pure noise. Testing uses an expanding walk-forward with yearly refits and a 20-day embargo, stationary bootstrap
intervals, Benjamini-Hochberg control, Diebold-Mariano tests with Newey-West errors, and the deflated Sharpe ratio
over 70 distinct strategy variants. The positive control (H6) is volatility forecasting with the HAR model: if the
pipeline cannot find that well-known effect, the run is void. Seven known coding errors (I1 to I7) were injected one
at a time to measure what each does to the result. Every change after a freeze is logged in
[`DEVIATIONS.md`](bench/DEVIATIONS.md).

### The café and shop study

[`generalize/`](generalize) ran both instruments, unchanged, on the two public datasets, with thresholds fixed in
[a protocol](generalize/PREREG_2026-11-30.md) committed before the shop data was downloaded. It set four checks
in advance: a feature that reads the future is caught, pure noise is rejected, a real or planted effect is found,
and with too little data the answer is "not enough data".

## Results

### The benchmark, as pre-registered

Run 1 covered SPY, QQQ and the S&P 500 from 1962 to 1993. Run 2 repeated the design on the Nikkei 225, DAX and
FTSE 100, markets I had never used in development, with its own protocol frozen before its own download.

| ID | Hypothesis, in plain words | Run 1 (US) | Run 2 (Japan, Germany, UK) |
|---|---|---|---|
| H6 | Volatility is predictable. This is the positive control: if it fails, the run is void. | **confirmed**, rank IC 0.31 to 0.54 | R2-H6: **confirmed**, 0.34 to 0.53 |
| H1 | Standard technical features carry no information five or more days ahead. | **not confirmed**: three short-term reversal features passed on SPY, and on QQQ as weak passes (counted under rule [D8](bench/DEVIATIONS.md)) | not tested |
| H2 | Dealing Range features say nothing about direction. | **not confirmed**: one Feature Lab feature (`dr_eq_position`) passed on SPY; the engine's own Dealing Range features failed at every horizon on every asset | not tested |
| H3 | A displacement flag at least doubles how often Dealing Range reversals hold. | **not confirmed** with the causal flag: ×1.49, ×1.85, ×1.63. The frozen verdict was scored with the pre-registered flag, which looks ahead, and said "confirmed" (×5.18, ×5.11, ×20.9; deviations [D4 and R11](bench/DEVIATIONS.md)) | R2-H3: **not confirmed, as predicted**: ×1.48, ×1.07, ×1.41 |
| H4 | Models do not beat naive baselines on direction. | **not confirmed**: a fixed reversal rule is significant; on SPY and QQQ no logistic or CatBoost model beat the base rate on log-loss (the HMM and Chronos-2 were not scored on log-loss; [note U1](bench/DEVIATIONS.md)) | R2-H10, closest to H4 (short-term reversal): confirmed by the frozen statistic, which a later AI review found biased ([S1](bench/DEVIATIONS.md)) |
| H5 | No strategy beats buy-and-hold after costs. | **not rejected**: over 70 strategy variants per asset, best deflated Sharpe 0.032 (SPY) and 0.009 (QQQ) against 0.95 | secondary reading only, on nominal P&L: no variant above 0.95 |
| H7 | Known coding errors fake results. | Predicted: errors I1 to I4 and I7 each fake a significant result on both assets. **Not confirmed as predicted**: I1 to I3 faked one on both, I4 only on SPY, and I7 could not be scored as planned ([R4](bench/DEVIATIONS.md)). Errors do fake results, just not in exactly the pattern written down in advance | R2-H7: **not confirmed**: one predicted fake did the opposite and destroyed a real signal on DAX; run 1 had already shown the same on a secondary series, the 1962–1993 S&P 500 (rank IC 0.105 to 0.019, [`bugs.csv`](bench/results/run1/run_bugs/bugs.csv)), and the run 2 prediction did not account for it |
| H8 | The Chronos-2 forecasting model has no clean edge. | not evaluated by the frozen code ([R3](bench/DEVIATIONS.md)); a later check on one year after the model's release: every interval includes zero | not tested |
| H9 | Momentum found on the Moscow Exchange carries over. | **not confirmed**: no positive result was significant on SPY or QQQ | not tested |

The IDs are the ones in the run records. Run 1 had nine hypotheses, all listed here; run 2 used its own IDs (R2-…)
and added one, R2-H10.

The full record, including the parts that went wrong, is in [`bench/RUN.md`](bench/RUN.md),
[`bench/RUN2.md`](bench/RUN2.md) and the change log [`bench/DEVIATIONS.md`](bench/DEVIATIONS.md).

### What one error costs

![Rank IC of a clean pipeline and the same pipeline with one injected error, on SPY](docs/figures/price_of_errors.png)

Each pair of bars is the same pipeline on the same SPY data, once clean and once with a single realistic error.
The clean pipeline finds almost nothing. Four of the five errors turn that nothing into a "signal" that passes the
significance test with a correction for multiple testing.

| Error (SPY, rank IC at 5 days) | Clean | With the error |
|---|---|---|
| I3: weekly features from a week that had not closed | 0.014 | 0.463 |
| I2: the next bar's data used at today's close | 0.016 | 0.356 |
| I1: `dropna`, then a join by row position | 0.016 | 0.100 |
| I4: an outside series one day late | 0.019 | 0.085 |
| I5: a scaler fitted on all rows (not significant) | 0.016 | 0.025 |

With I3 the simulated Sharpe ratio rose from 0.15 to 4.06, and nothing real had changed. Data:
[`fig_bugs.csv`](bench/results/run1/figdata/fig_bugs.csv), [`bugs.csv`](bench/results/run1/run_bugs/bugs.csv).

### Picking the best model on the test period

Error I7 picks the best of 48 model variants by its Sharpe ratio on the test period. On QQQ the top four were
models trained on random numbers. A naive test gave the winner a 99.97% probability of a positive Sharpe; measured
against buy-and-hold and deflated for 48 tries, that fell to 0.012
([`error_prices.md`](bench/results/run1/post/error_prices/error_prices.md), row I7; the 48 variants are in
[`i7_family.csv`](bench/results/run1/run_bugs/i7_family.csv)).

### Dealing Range: a finding I retracted

![True-flip ratio with a look-ahead flag and with a causal flag, on three US series; the causal bars carry their 95% intervals](docs/figures/dr_flips.png)

Dealing Range is a discretionary trading idea that I turned into a deterministic algorithm. During development
(18 October) its "displacement" flag already looked like a four-fold effect: flips with the flag were "true" in
20.5% of cases against 5.1% without it ([deviation R11](bench/DEVIATIONS.md)). In run 1 the same flag gave ×5.18
on SPY. The orange bars use that flag, which could use the next two bars (an imbalance centred on the bar after the
event, confirmed a bar later). The blue bars use a causal flag that I fixed before the run, with their 95%
intervals (post-hoc check P1, [`p1_h3_ratio_ci.csv`](bench/results/run1/posthoc/p1_h3_ratio_ci.csv)). None of
the blue bars reaches the pre-registered ×2 line.

| Series | Look-ahead flag | Causal flag (95% CI) |
|---|---|---|
| SPY | ×5.18 (30/139 vs 5/120) | ×1.49 (0.75 to 2.78), 14/80 vs 21/179 |
| QQQ | ×5.11 | ×1.85 (1.13 to 3.17) |
| S&P 500, 1962 to 1993 | ×20.9, resting on 1 true flip out of 78 without the flag | ×1.63 (0.65 to 3.76) |

The intervals do not exclude a doubling either; the point is that the pre-registered rule was not met once the
flag was causal. On Japan, Germany and the UK the causal ratios were ×1.07 to ×1.48. You can recompute the SPY figure by hand:
(14/80) / (21/179) = 1.49 ([`h3.csv`](bench/results/run1/run_dr_struct/h3.csv)).

### Beyond markets: the café question

Rule: add a shift tomorrow when today is warmer than the last four weeks. Payoff per decision = 2 × extra
customers − 300, in made-up money units.

| Data | Decisions | Mean payoff (made-up units) | 95% interval | Verdict |
|---|---|---|---|---|
| first 60 days | 26 | +248 | −50 to +755 | not enough data yet |
| first year | 174 | −101 | −566 to +521 | not distinguishable from zero |
| two years | 343 | +25 | −367 to +434 | not distinguishable from zero |

The early estimate looked like a clear win. Decision Lab declined to call it: 26 decisions is below its 30-decision
minimum, and the interval included zero. Warm days were clearly busier than random days (the rule's mean ranked
above all 200 random-day placebos), but the extra customers did not reliably pay for the shift. About 38,000
decisions would be needed to tell an average of +25 apart from zero.

On the shop data, 257 product launches gave a clear "positive" (+£1,088 per launch, 95% interval +£790 to
+£1,395, from real sales with a made-up 30% margin and £150 listing cost);
the first 20 launches alone gave "not enough data yet". That positive is an upper bound: products that were stocked
and never sold do not appear in the data. All numbers: [`RESULTS.md`](generalize/RESULTS.md).

| Pre-registered check | Bike rentals | Online shop |
|---|---|---|
| A feature that reads the future is caught | met: both planted look-ahead features | met |
| Pure noise is rejected | met: 0 of 20 noise features passed | met: 0 of 20 |
| A real or planted effect is found | **not met**: the positive control failed the false-discovery step | met |
| With too little data the answer is "not enough data" | met | met |

The bike data had been seen in a smoke run before the protocol was written; the shop data had not. Because the
bike positive control failed, the negative screening results on that dataset count as uninterpretable.

### What each part caught

A selection from [`docs/mistakes-log.md`](docs/mistakes-log.md), which lists how each mistake was found and what
it did to the numbers:

- Weekly features computed from a week that had not finished: rank IC 0.014 became 0.463.
- A Dealing Range flag that could use the next two bars: ×5.18 became ×1.49 once the flag was causal.
- Model selection on the test period: the best of 48 variants on QQQ was trained on random numbers.
- A test statistic in my pipeline that leaned toward finding reversal: found by an AI review after run 2 and logged
  as [deviation S1](bench/DEVIATIONS.md), without changing any frozen verdict.
- My first run 2 write-up overclaimed that reversal "replicates outside the US". An AI review after run 2 found
  the biased statistic and the overclaim, and I then rewrote the record (with the AI assistant), keeping the frozen
  verdicts.

### What the results do not mean

- "Not shown to beat buy-and-hold" is not "shown to lose". With about 25 years of data, a Sharpe difference below
  about 0.4 cannot be detected ([`RUN.md`](bench/RUN.md), H5).
- The reversal effect that survived is a long-known one; it is a calibration check, not a discovery.
- SPY and QQQ daily returns correlate 0.91, so "on both SPY and QQQ" is close to one test.
- A Feature Lab FAIL says little about effects below its detection limit, about IC 0.03 to 0.04 for a single test.

## Validation

**Controls.** Each instrument has to read zero on noise and find an effect that is there.

| Control | Where | Result |
|---|---|---|
| Positive control: volatility forecasting (HAR) | benchmark H6 | rank IC 0.31 to 0.54 (run 1), 0.34 to 0.53 (run 2), above the 0.30 bar |
| Noise models in the model ladder | benchmark H4 and I7 | no model beat the base rate; on QQQ the naive winner of 48 variants was a noise model |
| 200 noise features through Feature Lab | post-hoc calibration, 1 Nov 2026 | 0 passed the full test |
| Planted look-ahead features | café and shop study | both caught on both datasets |
| Injected coding errors I1 to I7 | benchmark H7 | four of five rank-IC errors faked a significant result on SPY |
| Planted edge vs no edge, four synthetic markets | [`quickstart.py`](packages/deal_lab/examples/quickstart.py) | no edge: FAIL; planted edge: PASS |

**Tests.** CI runs on every push ([workflow](.github/workflows/ci.yml)), on Python 3.11 and 3.12:

| Suite | Tests |
|---|---|
| leakcheck | 38 |
| Feature Lab | 72 |
| Decision Lab (with CatBoost) | 101 |
| benchmark (`bench/tests`) | 138, plus 3 skipped: 2 need the unpublished leakcheck hit list, 1 needs PyTorch |
| café and shop study | 16 |
| secret scanner (`tools/tests`) | 35 |
| **total** | **400 passed, 3 skipped** |

CI also runs ruff on the packages, the tools and the café study code, and a secret scan over every file. The benchmark tests that used the
unpublished development data run on a committed synthetic fixture.

**What the checks are not.** The AI reviews of the runs recomputed numbers from the same output files with the same
libraries, so they are not independent verification. No person other than me has checked the runs yet.

## Reproduce

Python 3.11 or 3.12 (the versions CI tests), in a fresh virtual environment, from the root of a git checkout.
`make verify` and `make figures` compare against the committed files with git.

```bash
python3.12 -m venv .venv && . .venv/bin/activate
make install       # the three packages, the benchmark requirements and ruff (editable installs)
make verify        # download public prices, rerun the Dealing Range test (H3), compare with the committed file
make verify-bugs   # rerun the bug-injection test without I7 and check IC 0.014 -> 0.463 on SPY
make figures       # redraw docs/figures from committed results; fails if a PNG changed
make test          # every pytest suite and the secret scan CI runs (lint: make lint)
```

What to expect:

- `make verify` takes about 15 seconds including the download. It prints a cell-by-cell comparison with the
  committed `h3.csv` (576 rows, all within 1e-9; SPY a: 30/139 vs 5/120, ratio 5.18; b: 14/80 vs 21/179, ratio
  1.49) and then runs [`verify_key_numbers.py`](bench/verify_key_numbers.py): 77 checks, 77 OK. `git diff` may list
  `h3.csv` and `summary.json` with changes in the last digit of some p-values; `git checkout -- bench/results`
  restores them.
- `make verify-bugs` takes about 20 seconds. I3 on SPY: ic_mean 0.013883 clean and 0.462973 with the error, Sharpe 0.147185 and 4.059278,
  within 0.2% of the committed `bugs.csv`. I7 is skipped because it needs model predictions that are not committed.
- A fresh Yahoo download has different SHA-256 hashes from [`bench/SNAPSHOT.json`](bench/SNAPSHOT.json), because
  Yahoo revises old prices a little. H3 counts flips, so it still reproduces exactly.

Single steps:

```bash
# the instruments
pip install -e packages/leakcheck -e packages/feature_lab -e packages/deal_lab pytest
python -m leakcheck --help
featurecheck demo                                   # dist_from_ema20 leak:ok, leaky_next_return leak:LEAK
python packages/deal_lab/examples/quickstart.py     # about 20 s: no edge FAIL, planted edge PASS

# the benchmark (exact run 1 library versions: pip install -r bench/requirements-run1.txt, Python 3.12)
pip install -r bench/requirements.txt
python -m pytest bench/tests generalize/test_adapter.py
python bench/fetch_yahoo.py                         # public daily data, no API key
python bench/run_dr_struct.py --run run1            # H3 in a few seconds

# the café and shop study
python generalize/fetch_data.py                     # both UCI datasets; records their SHA-256 hashes
python generalize/run_generalize.py bike generalize/data/bike out/bike --dry
```

The `--dry` run reproduces every committed café decision row: n, mean, interval and verdict. The full benchmark
run (`bench/run1.sh`) took 3.5 hours on the original Windows machine; see [`bench/README.md`](bench/README.md).
The data files are not redistributed; compare the hashes the fetchers print with
[`bench/SNAPSHOT.json`](bench/SNAPSHOT.json) and [`generalize/results/SNAPSHOT.json`](generalize/results/SNAPSHOT.json).

## Limitations and threats to validity

- **Pre-registration rests on private commit times.** Only run 2 also has an outside timestamp, from GitHub
  Actions. Four minutes before the run 1 freeze, a probe checked that the Yahoo API answered (five days of SPY, no
  statistics). The order of events is in [`docs/evidence.md`](docs/evidence.md).
- **Not fully unseen data.** Development used an S&P 500 CFD covering 2020 to 2026, so recent SPY data was not
  fully unseen. The H3, H4 and H6 conclusions also hold on SPY before 2020 (post-hoc check P6,
  [deviation R9](bench/DEVIATIONS.md)).
- **A process error.** Before run 1, I pre-registered a Dealing Range flag that development had already shown to
  look ahead ([deviation R11](bench/DEVIATIONS.md)).
- **Late calibration.** Feature Lab's noise calibration ran after run 1: 0 of 200 noise features passed, and the
  smallest reliably detected effect was about IC 0.03 to 0.04 for a single test of a predictor with little
  persistence (higher inside the full pipeline). Persistent noise passes raw p < 0.05 in 12% to 18% of cases.
- **Known issues in Feature Lab 0.1.** Its audit rates three issues high: in fast mode the sign check cannot fail
  with three folds and no significance test is run, and for categorical features the sign check cannot fail. The
  benchmark used full mode only and rule [D5](bench/DEVIATIONS.md) for categorical passes. The fixes are planned for
  the next release of Feature Lab ([`AUDIT.md`](packages/feature_lab/AUDIT.md)).
- **Decision Lab could not return a verdict in run 1** by design: one instrument per study gives one independent
  direction, and the instrument requires three.
- **The café study** used bike data already seen in a smoke run, its positive control failed on that data, and the
  shop result counts only products that sold at least once.
- **AI checks are not independent.** They recomputed numbers from the same output files.

## What is not public, and why

![Weekly commit counts of the private research history, 17 July to 1 December 2026, with the two protocol freezes marked](docs/figures/commit_history.png)

*Commits per week on all branches of the private research repository. Only weekly counts were exported
([`commit_history_weekly.csv`](docs/figures/data/commit_history_weekly.csv)); no messages, paths or authors.
A commit is a rough unit: it can be a one-line fix or a new module.*

- **The development history.** This repository was assembled in December 2026 from a private research repository:
  514 commits on 18 branches between 17 July and 1 December 2026. That history holds the original commit times
  behind the pre-registration claims, for example the run 1 protocol commit `d42c29d` and the run 2 protocol commit
  `2256d1a`. It also holds trading-bot code and broker data, which is why it stays private. Commit hashes and
  timestamps of the private history are available on request.
- **Trading strategy code, parameters and trained models.** The bots and the engineering around them are
  described in the [trading bot branch](https://github.com/markkturkk-a11y/portfolio/tree/trading-bot-system);
  the strategies themselves stay private. The Dealing Range engine in [`dr/`](dr) is published without the entry
  rules built on it.
- **Broker data.** The benchmark uses only public daily prices that a script downloads.
- **A second study, on one-second market data,** has been run once. Its code and results stay private until the
  dataset's licence is settled.

Every change made to files while copying them here is listed in
[`docs/evidence.md`](docs/evidence.md#changes-made-for-publication).

## Repository map

| Path | What is there |
|---|---|
| [`packages/feature_lab`](packages/feature_lab) | Feature Lab: the instrument, 106 candidate features (33 rejected on every development dataset are kept in `features/failed/`), a bundled demo, 72 tests |
| [`packages/deal_lab`](packages/deal_lab) | Decision Lab: the instrument, design notes, changelog, a quickstart, 101 tests |
| [`packages/leakcheck`](packages/leakcheck) | leakcheck: the scanner, its checklist, its evaluation, 38 tests |
| [`bench/`](bench) | the pre-registered benchmark: protocols, runners, results of run 1 and run 2, deviation log, 138 tests run in CI (3 more are skipped there) |
| [`dr/`](dr) | the Dealing Range engine used by the benchmark (the structure only; the entry rules built on it stay private) |
| [`generalize/`](generalize) | the café and online-shop study: protocol, adapter, results, 16 tests |
| [`notebooks/start_here.ipynb`](notebooks/start_here.ipynb) | the café question and a leakcheck demo, runnable in Colab |
| [`docs/`](docs) | [timeline](docs/timeline.md), [mistakes log](docs/mistakes-log.md), [evidence and how to verify it](docs/evidence.md), [glossary](docs/glossary.md), [credits and AI](docs/credits-and-ai.md), [activities with proof](docs/activities-evidence.md), figures |
| [`tools/`](tools) | the secret scanner that runs in CI, 35 tests |
| [`Makefile`](Makefile) | `install`, `test`, `lint`, `verify`, `verify-bugs`, `figures` |

## Timeline

| When | What |
|---|---|
| Mar to Apr 2026 | First research archive; the in-sample result that walk-forward testing undid |
| 17 Jul 2026 | New research repository |
| 21 Jul to 1 Aug 2026 | Feature Lab, built test-first from a written spec |
| 20 Aug 2026 | Decision Lab 1.0, with 40 tests |
| 18 Oct 2026 | Decision Lab 1.1 (date in its changelog; first committed 31 Oct): fixes for four leaks, found by an audit and by the tests written for its fixes; 101 tests |
| 30 to 31 Oct 2026 | Benchmark run 1: protocol frozen, data downloaded 29 seconds later, one run |
| 13 to 14 Nov 2026 | Benchmark run 2 on Japan, Germany and the UK |
| 29 Nov 2026 | Café and online-shop study, pre-registered and run |
| Dec 2026 | This public repository |

The full timeline, with what went wrong at each step: [`docs/timeline.md`](docs/timeline.md).

## Credits and AI

Research design, code and analysis: Mark Klementev, with an AI coding assistant (Claude Code), listed as
co-author on 78% of commits; it wrote most of the benchmark code. I chose the questions, the hypotheses and the
pass/fail lines, and decided what counted as a failure. The AI's checks recomputed numbers from the same output
files, so they are not independent verification. The trading strategies, including the Dealing Range rules, were
described by my older brother, a trader; I turned them into algorithms and tested them. My brother also helped write
the research site.

Who decided what, with dates and files: [`docs/credits-and-ai.md`](docs/credits-and-ai.md).

## License and how to cite

[MIT](LICENSE), © 2026 Mark Klementev. Citation metadata is in [`CITATION.cff`](CITATION.cff).

```bibtex
@software{klementev_decision_rehearsal_lab_2026,
  author = {Klementev, Mark},
  title  = {Decision Rehearsal Lab},
  year   = {2026},
  url    = {https://github.com/markkturkk-a11y/portfolio/tree/decision-rehearsal-lab},
  note   = {Feature Lab, Decision Lab (package deal\_lab), leakcheck and a pre-registered benchmark}
}
```
