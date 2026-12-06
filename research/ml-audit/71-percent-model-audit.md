# Case Study: Why a "71.2% Win-Rate" EURUSD Machine-Learning Trading Strategy Fails Out-of-Sample

> **This was my own model.** In July 2026 I handed it to an AI assistant as if it were someone else's, so that
> the review would come without favours. This report is the result. The exact trading rules and the model's
> settings are redacted, and the audit harness `walkforward_oos_test.py` stays private because it generates the
> strategy's entry stream. The figures below are those recorded in this report; the harness's printed output was
> not saved.
>
> **Editor's note, added for publication.** §1 says the features are free of look-ahead, and that holds for how
> each feature is computed. The bar-alignment bug corrected in §5 was itself a look-ahead, though: after `dropna()`
> the original simulation matched features to prices by row position, so each trade saw features from a bar about
> 20 hours later. The project's
> [mistakes log](https://github.com/markkturkk-a11y/portfolio/blob/decision-rehearsal-lab/docs/mistakes-log.md)
> records that this join bug was found two days after the first audit. All three configurations in §6 were run with
> the alignment corrected.


**A forensic analysis of data leakage and overfitting in a supervised-learning trade filter**

---

## Abstract

This report documents the failure of a EURUSD hourly (H1) trading strategy that couples a rule-based signal generator ("BASE rules") with an XGBoost classifier used as a trade filter. The system's own documentation reports a **71.2% win rate, profit factor 4.97, and a +17,601% return** ($1,000 → ~$177,000 over 4.4 years). We show that these figures are an artifact of **in-sample evaluation and data leakage**, not a genuine predictive edge. Under a strictly out-of-sample walk-forward protocol, the win rate collapses from ~77% to **~30%**, the profit factor falls below 1.0, and the account loses money. The machine-learning filter is shown to have **negative** value out-of-sample (it selects trades slightly *worse* than random), and the underlying rule strategy is itself unprofitable. We present the audit methodology, the specific methodological defects, the controlled experiment used to prove the claim false, the quantitative results, and the generalizable statistical lessons.

---

## 1. System under test

The strategy has two layers.

**Layer 1 — BASE rules (signal generation).** On each closed H1 bar, a long/short signal is emitted when a fixed combination of standard indicator conditions aligns (volume, momentum, volatility and trend; the exact rules are private). Each trade uses a fixed bracket set in multiples of the ATR, with the take-profit twice as far as the stop-loss (a 2:1 reward-to-risk *in distance*).

**Layer 2 — XGBoost filter.** A small gradient-boosted tree classifier is trained to predict whether a BASE trade will hit its take-profit. A signal is taken only if the model predicts "win." The claimed benefit: raising win rate from ~47% (BASE) to ~71% (BASE+filter).

Feature engineering (`features.py`) produces ~50 standard technical indicators (returns, EMAs, ATR, Bollinger, RSI, MACD, stochastics, volume/OBV, calendar). **These features were audited and found free of look-ahead bias** — every feature uses only trailing information (`shift(+n)`, rolling, exponential means). The failure is therefore *not* a feature-construction bug; it is a train/test-protocol failure. (The way the original simulation joined features to prices was a separate look-ahead; see the editor's note at the top and §5.)

---

## 2. The reported claim

| Metric | BASE only | BASE + XGBoost |
|---|---|---|
| Final balance (4.4 yr, $1k start) | $86,414 | **$177,006** |
| Return | +8,541% | **+17,601%** |
| Win rate | 47.3% | **71.2%** |
| Profit factor | 1.98 | **4.97** |
| Max drawdown | 3.3% | **0.6%** |
| "Out-of-sample" WR (post-Nov 2024) | 49.5% | **69.4%** |

Simulation assumptions as stated in the source: **zero fees**, 0.3-pip spread, and dynamic position sizing that compounds with the account balance.

---

## 3. Audit methodology (how the claim was investigated)

The investigation followed a structured forensic process. Each step is generalizable to any ML-backtest audit.

1. **Prior / base-rate check.** A profit factor near 5 with a 71% win rate at 2:1 reward:risk is far outside the plausible range for retail FX. Extraordinary performance is, at base rate, far more likely to be a measurement error than a genuine discovery. The working hypothesis became: *the result is an artifact; find the mechanism.*

2. **Trace the metric to its generating code.** Documentation was disregarded; the exact code path that computes the headline numbers was located (`train_eur_xgb.py` for the model, `eur_longterm_compare.py` for the reported metrics).

3. **Run the standard failure-mode checklist** on that code path: (a) look-ahead in features, (b) train/test split integrity, (c) in-sample evaluation, (d) out-of-sample boundary correctness, (e) cost realism. See §4.

4. **Corroborate with independent artifacts.** The project's own validation output (`eur_xgb_validation_report.json`) was inspected and found to already contain direct evidence of overfitting.

5. **Convert the hypothesis to a falsifiable prediction.** *If* the win rate reflects memorization, *then* on data the model has never seen, win rate must revert toward the base rate and profit must disappear; *if* it reflects real edge, win rate must persist above baseline across many out-of-sample periods.

6. **Design a controlled experiment** that changes only the train/test discipline while holding features, labels, hyperparameters, and trade simulation constant, including a **positive control** that reproduces the inflated figure to prove the test harness is correct. See §5.

7. **Execute, then read the effect size and cross-fold consistency**, not merely the averages. See §6.

---

## 4. Root causes of failure

Five defects were identified. The first three are decisive; they cause the model to be graded, directly or indirectly, on data it was trained on.

### 4.1 Random (shuffled) train/test split instead of temporal — data leakage
`train_eur_xgb.py:97` uses `train_test_split(..., random_state=42, stratify=y)`, a **shuffled** split, while the documentation explicitly claims a *temporal* split. Financial time series are highly autocorrelated: adjacent bars (and the overlapping trades derived from them) are near-duplicates. A shuffled split scatters these near-duplicates across both train and test, so the test set contains rows almost identical to training rows. The reported test accuracy is therefore inflated by **leakage of neighbouring observations**.

### 4.2 In-sample evaluation — the model is graded on its own training data
This is the dominant defect. `eur_longterm_compare.py` loads the saved model and backtests it **over the entire history it was trained on**. Because ~80% of the evaluated trades were in the training set, the model is largely recalling labels it has memorized rather than predicting unseen outcomes. A high win rate here measures *fit*, not *generalization*.

### 4.3 The "out-of-sample" check is not out-of-sample
`eur_longterm_compare.py:194` slices trades at 2024-11-01 and labels the later slice "out-of-sample." But the model was trained on a random 80% spanning **all** dates, *including* post-Nov-2024. The later slice is therefore still in-sample. The reported "69.4% OOS" is not an out-of-sample statistic and provides no evidence of generalization.

### 4.4 Unrealistic costs and compounding
The simulation is explicitly **zero-fee** with a very tight 0.3-pip spread and no swap. Real EURUSD trading incurs spread + commission + overnight financing. Separately, dynamic position sizing that compounds with balance converts any per-trade edge — real or spurious — into a headline percentage return that is extremely sensitive to the (spurious) win rate and to trade ordering. The +17,601% figure is thus doubly inflated: a fabricated per-trade edge, amplified by compounding.

### 4.5 Independent confirmation from the project's own validation file
`eur_xgb_validation_report.json` records:

```
train_accuracy = 0.999   (99.9% — the model memorizes the training set)
test_accuracy  = 0.797
overfit_gap    = 0.202   (a 20-percentage-point train/test gap)
```

A 99.9% training accuracy on ~1,150 samples is the signature of memorization. The 20-point overfit gap was recorded but never acted upon. (Even the 79.7% "test" figure is optimistic, because it derives from the shuffled split of §4.1.)

---

## 5. Controlled experiment

To prove causation rather than assert it, a single independent variable — the train/test discipline — was varied while all else was held constant (identical `features.py` features, identical take-profit/stop-loss labels, identical XGBoost hyperparameters, identical forward-scan trade simulation). A bar-alignment bug in the original simulation (it indexed the raw price frame with indices from the NaN-dropped feature frame) was corrected by simulating on the aligned frame.

Three configurations:

- **Config A — positive control (their method).** Random 80/20 split; evaluate the model on *all* entries (in-sample). Expected to reproduce ~70%. Its purpose is to prove the harness is correct: if A reproduces the inflated number and B does not, the difference is attributable *solely* to the change in protocol.
- **Config B — honest walk-forward.** Expanding-window, forward-only evaluation. Data are divided into six-month test windows after a four-year warm-up. For each window beginning at time *T*, the model is trained **only on trades that fully resolved before *T*** and then predicts the window's trades. The resolution-based cutoff is a **label embargo**: because a trade's win/loss label is determined by future bars up to its exit, training only on trades resolved before *T* prevents any label from peeking into or across the test window. Zero-fee, to isolate the effect of removing leakage.
- **Config C — walk-forward + realistic costs.** As B, plus a per-trade cost of 0.45 pips (median spread from the data, 0.20 pip, + 0.15 pip commission + 0.10 pip slippage).

Dataset: EURUSD H1, 2009-08-10 → 2025-09-26 (~100,000 bars). BASE produced **5,317 non-overlapping trades** (3-bar cooldown). Win rate is defined as TP / (TP + SL), matching the original. Twenty-five forward folds were evaluated (2013–2025). The harness is `walkforward_oos_test.py` (private, see the note at the top).

---

## 6. Results

### 6.1 Headline comparison

| Configuration | Win rate | Profit factor | Expectancy | Final ($1k start) |
|---|---|---|---|---|
| **A — in-sample (their method)** | **76.8%** | 7.04 | +35.99 pips | **$460,426** |
| **B — walk-forward OOS (zero-fee)** | **29.8%** | 0.89 | −1.76 pips | **−$208** |
| **C — walk-forward OOS + costs** | **29.8%** | 0.86 | −2.21 pips | **−$501** |

- **In-sample → out-of-sample win-rate inflation: +47.0 percentage points.**
- The positive control (A) reproduced — and exceeded — the documented 71.2%, confirming the harness is correct and that the inflation is entirely a protocol effect. (A exceeds 71.2% because the 16-year dataset gives the model more to memorize than the original 4.4-year file.)

### 6.2 Does the ML filter add value out-of-sample?

| OOS metric (Config B) | BASE (take every signal) | BASE + XGBoost filter |
|---|---|---|
| Trades | 3,987 | 1,358 |
| Win rate | 31.7% | **29.8%** |
| Profit factor | 0.95 | **0.89** |
| Expectancy | −0.83 pips | **−1.76 pips** |

The filter's out-of-sample edge over taking every trade is **−1.9 percentage points**: it removes ~66% of trades but the survivors win *less* often than the unfiltered population. The model has learned noise, not signal.

### 6.3 Cross-fold consistency

Across all 25 six-month forward folds (2013–2025), the filtered out-of-sample win rate ranged **13.3%–42.3%** (mostly ~30%), with profit factor below 1.0 in the majority of folds. No fold — including the recent 2021–2025 windows — approached 50%, let alone 71%. The failure is structural and regime-independent, not a single unlucky period.

### 6.4 The underlying strategy has no edge to begin with

BASE alone wins 31.7% at a 2:1 reward:risk. The geometric breakeven win rate for a 2:1 bracket is 1 / (2 + 1) = **33.3%**. At 31.7% < 33.3%, the base strategy has **negative expectancy before any costs** (−0.83 pips/trade). No filter can convert a structurally negative-expectancy signal stream into a profitable one unless the filter carries genuine predictive information — and §6.2 shows it does not.

---

## 7. Why it fails: statistical explanation

**Memorization vs. generalization.** A gradient-boosted tree model of this kind has ample capacity to fit ~1,150 training points almost exactly (99.9% train accuracy). When such a model is then evaluated on those same points — or on shuffled near-duplicates of them — it *recalls* labels rather than *predicting* them. The 47-point gap between in-sample (76.8%) and out-of-sample (29.8%) win rate is precisely the memorization component. Only the out-of-sample figure estimates future performance.

**Autocorrelation makes shuffled splits leaky.** In i.i.d. tabular data a random split is valid. Financial bars violate the i.i.d. assumption strongly: successive observations are highly correlated, and overlapping trades share bars. A shuffled split therefore places near-identical siblings on both sides of the train/test boundary, so "test" performance measures interpolation between memorized neighbours, not extrapolation to new market conditions. Temporal splitting with an embargo is required.

**Multiple implicit comparisons.** Several model variants and thresholds exist in the project. Selecting the configuration with the best (in-sample) result, without penalty for the search, is a multiple-comparisons problem that further inflates the apparent edge.

**Base-rate reasoning.** The naïve win rate for a 2:1-distance bracket on a near-random walk is ~33%. Observing 71% should immediately prompt the question "relative to what null?" The correct null (base rate ~30–33%) reveals that the claimed 71% is not a plausible edge but a diagnostic of leakage.

**Compounding masks fragility.** With compounding, a spurious per-trade edge produces a spectacular equity curve whose final value is dominated by a few early "wins" and by trade ordering. The headline +17,601% is not a robust statistic; it is a highly leveraged function of the fabricated win rate.

---

## 8. Generalizable methodology — a checklist for detecting fake backtests

1. **Distrust the summary; audit the code that computes it.**
2. **Establish the null / base rate** for the metric (here, ~33% win rate) before judging any result.
3. **Verify the split is temporal, not shuffled**, for any time-series model.
4. **Confirm the evaluation set was never seen in training** — including via near-duplicate leakage.
5. **Apply an embargo** so that labels dependent on future data cannot cross the train/test boundary.
6. **Use walk-forward (expanding or rolling) evaluation** and inspect **per-fold consistency**, not just the average.
7. **Include realistic costs** (spread + commission + financing) and a holding-time cap.
8. **Separate the effect of compounding** from the per-trade edge; judge the edge on expectancy, not on final balance.
9. **Build a positive control** that reproduces the suspicious number, to prove your audit harness is itself correct.
10. **Report the in-sample vs out-of-sample gap explicitly** — it is the single most informative overfitting diagnostic.

---

## 9. Reproducibility

- **Audit harness:** `walkforward_oos_test.py` (private: it contains the strategy's entry rules).
- **Interpreter:** any Python with `pandas`, `numpy`, `scikit-learn`, `xgboost` (verified with xgboost 3.3.0).
- **Data:** EURUSD H1 CSV, columns `time,open,high,low,close,tick_volume,spread,...` (`tick_volume` mapped to `volume`).
- **Run:** `python walkforward_oos_test.py`. The script prints Config A (positive control), the 25 per-fold out-of-sample results, and Configs B and C, followed by the in-sample-vs-OOS verdict. That printed output was not saved; the figures in §6 are the ones recorded in this report.

---

## 10. Limitations of this audit

- The audit used a 16-year EURUSD H1 series; the original claim used a shorter ~4.4-year file. The two BASE win rates differ (31.7% vs. 47.3%), plausibly due to period and to the corrected bar-alignment. However, the walk-forward folds covering 2021–2025 also fail (win rate 25–34%, PF < 1), so the negative conclusion is not an artifact of using an older period.
- The equity simulation permits the balance to go negative (no margin-call stop); it is illustrative of sign and magnitude, not a broker-accurate account model. This does not affect the win-rate, profit-factor, or expectancy conclusions.
- The correction of the bar-alignment bug means Config A does not reproduce the original's digits exactly; it reproduces the *phenomenon* (an inflated ~77% in-sample win rate), which is what the positive control requires.

---

## 11. Conclusion

The reported 71.2% win rate and +17,601% return are **not real statistics**. They arise from evaluating a high-capacity classifier on data it was trained on, compounded by a shuffled (leaky) train/test split, a mislabeled "out-of-sample" check, and zero-cost compounding. Under a correct walk-forward protocol with a label embargo, the win rate reverts to **~30%**, the machine-learning filter shows **negative** out-of-sample value, and the strategy — whose underlying rules are themselves below breakeven — **loses money**. The case is a textbook illustration that, in financial machine learning, **the train/test protocol, not the model, determines whether a reported edge is real**, and that the in-sample-versus-out-of-sample gap is the decisive diagnostic.
