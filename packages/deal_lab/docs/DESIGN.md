# Deal Classifier (`deal_lab`) — Design

**Date:** 2026-08-03
**Status:** Revised after external review, pending implementation plan
**Author:** Mark Klementev (with Claude Code)
**Note (portfolio copy).** Results quoted in this document were measured on development data that is not part of
this repository (broker FX and metals, exchange crypto). They are kept as the record of the design decisions and
cannot be reproduced from this repository.

**Revision note.** An external review raised 18 objections; 17 were valid and are incorporated here.
Five were channels that could have manufactured a false PASS, and each is now named at the point it
was fixed rather than silently corrected: entry at the known `close_t` (§3), the adverse tie rule
under a side-free target (§3), `ΔLL` measured against a differently-constrained baseline (§5.4),
prior feature selection consuming the walk-forward history (§8.1), and a lower confidence bound on
the argmax presented as a selection correction (§6.4). The remaining objections tightened the
horizon definition, multiplicity hierarchy, nested validation, dependence modelling, cost
normalisation, deal definition and calibration gating. Three claims were overstated and are now
weakened in place: symmetry as a proved optimum (§4.3), "50% by construction" (§4.2), and the
front-loading curve as a definitive test (§4.4).

---

## 1. Purpose & context

This is **Step 2** of the two-step programme set out in the
feature-check spec of 21 July 2026 (private development document): building models on
top of features that passed Step 1's validation.

The question this pipeline answers:

> Given the current market state, and given a proposed deal geometry (take-profit,
> stop-loss, max holding time) — which event happens first: TP, SL, or neither?

Formally, we estimate `P(TP first)`, `P(SL first)`, `P(none)` from
`features_at_t + proposed_TP + proposed_SL + proposed_horizon`.

Putting deal geometry on the *input* side is the design's distinguishing choice: at inference you
rank the available deals by expected value instead of asking "is this one fixed setup good?".
Geometry enters by **table index**, not as a model feature — one fit per geometry cell (§5.7) —
so the ranking spans the whole geometry family while no model ever has to learn arithmetic.

### What we already know, and why it shapes everything

The development screening in `feature_lab` (Step 1) on broker data shaped this design: 106
candidates in three batches, 33 of which failed on every dataset (the log of its verdicts is private).

`strategies/02_ifvg/ml_classifier_dead_end/` is a prior attempt at almost exactly this
idea, and it is a documented failure. XGBoost, ~35 features, triple-barrier label
(2×ATR TP / 1.5×ATR SL / 24 bars). It reached **59.2% holdout win rate** and then
**51.4% in an actual backtest**, against a **57.6% commission breakeven** — an 8-point
transfer gap. Root cause: features using `ffill()` over full history behaved differently
on a long training file than on a short backtest slice, a distribution shift that holdout
accuracy could not detect.

Repo finding #4 is blunter still: *"ML filters on top of rule edges mostly hurt."*

Two things make this attempt structurally different:

1. `feature_lab`'s hard rules ban the `ffill`-over-full-history failure mode outright, and
   we reuse its feature modules and leakage checker rather than reimplementing features.
2. Geometry on the input side means the model is not tied to one RR, and — as §4 shows —
   the geometry question can be *removed from the target entirely*, which is what makes the
   tiny remaining effect measurable at all.

### Scope

**Research pipeline only.** The deliverable is the labelling engine, the phase-0 measurement,
the EV gate, tests and reports. Model artefacts and an inference function exist, but there is
no Nautilus strategy and no engine integration. The decision to trade any of this is made from
the results, not assumed in advance.

Explicitly deferred: the asymmetric (TP≠SL) geometry grid — see §4.4 for the condition under
which it becomes justified.

---

## 2. Package placement

A new package `deal_lab/`, sibling to `feature_lab/`, with a strictly one-way dependency:

```
deal_lab/ ──imports──> feature_lab/
                       ├── data.load_ohlcv        (h1 + m1)
                       ├── datahash               (integrity assertion)
                       ├── contract.load_feature  (the SAME feature modules)
                       └── leakage.leakage_check  (causality proof)
```

`feature_lab` never imports `deal_lab`. It remains Step 1 and knows nothing about Step 2.

Separate package rather than a subpackage because the two have different verdicts (a PASS
feature is not a PASS deal), different configs and different `runs/`. Merging them would
dilute what already works in `feature_lab`.

`catboost` is added to `deal_lab/requirements.txt` only; `feature_lab`'s dependencies are
untouched.

### Data integrity

Data is user-provided and never fetched, per `feature_lab/AGENTS.md`.
`python -m feature_lab.datahash check` must pass before any labelling or gating run, and the
resulting per-source hashes are recorded in every `results.json`.

---

## 3. The labelling engine

This is the foundation everything else rests on, and the first thing to build.

For each h1 entry bar, walk the m1 path forward over the maximum horizon and take the running
`cummax(high)` and `cummin(low)`. Both are monotone, so the first-touch minute for **any** level is
a `searchsorted` rather than a scan.

**Horizon is defined in observed h1 bars, mapped through timestamps.** `H = 48` means 48 *observed*
h1 bars, whose wall-clock span is looked up from the bar index — it is emphatically **not** 2880
minutes. On EURUSD the two differ across every weekend, holiday and DST transition; on 24/7 crypto
they usually coincide, which is exactly why a minute-arithmetic bug would pass unnoticed on crypto
and corrupt FX. Three candidate definitions exist (48 observed h1 bars / 48 elapsed clock hours /
2880 observed m1 rows) and they are different estimands; this spec uses the first. The m1 path for a
given entry runs from the entry fill to the timestamp of bar `t+H`, however many minutes that
contains, and missing minutes are absent rather than imputed. Tested in §7 (tests 15–16).

Level ladder in ATR units: `0.25 … 4.0`, step `0.025` → 151 levels.

Per symbol, written to parquet:

| Field | Type | Meaning |
|---|---|---|
| `t_up[151]` | int16 | m1 index of first touch of `fill + level×ATR_t` (fill = next m1 open, §3) |
| `t_dn[151]` | int16 | same, downward |
| `px_at_H[6]` | float32 | close price at bar `t+H` for each H in the grid |

Size: ~27k bars × 151 × 2 × 2 bytes ≈ **16 MB per symbol**. One pass, minutes of compute.

Consequences:

- the label for any `(side, TP, SL, H)` reduces to comparing three integers — the whole
  geometry family is nearly free after one labelling pass, and changing the family never
  means relabelling
- shorts are the same table with up↔dn swapped, so both sides come free
- ladder step 0.025 ATR = 0.25 pip on EURUSD, so a *first-order* spread adjustment is a **ladder
  index offset** rather than a relabel — see the quote-side caveat below, which bounds how far
  that shortcut can be trusted

**Memory constraint.** Materialising 27k × 2880 would be ~5 GB. The implementation loops
over entry bars with numpy slices of the m1 array, in chunks. Never materialise the full
path matrix.

**Entry convention — executable, not retrospective.** Features are computed from bars `0…t`
inclusive; the decision is made at the close of bar `t`; **entry is at the open of the first m1 bar
after that close**, and the barriers are placed at `fill ± k×ATR_t` — measured from the **fill
price**, never from `close_t`. The path is evaluated from the fill forward.

The earlier convention (enter at `close_t`) was an execution leak, and a directional one. All seven
admitted features need the *completed* bar `t` — `close_loc_bar`, `upper_wick_frac` and the
volume-derived `force_index` are undefined before the bar closes — yet `close_t` is a price that
stopped being available the instant it became known. Worse, the error correlates with the signal:
six of the seven features are mean-reversion with negative IC, so the strategy is "buy when the
close sits low in the bar", and filling *at* that low close assumes execution at the extreme of the
move. On EURUSD the close→next-open gap is ~0.2–0.5 pip against a total cost budget of 1.8 pips —
10–25% of the budget, systematically adverse, against a required edge of 6.9 pp (§6.2). Labelling
and any future production code use the executable convention identically; a mismatch is a silent
half-bar leak.

**Intra-minute ambiguity — censored, not adversely labelled.** If both barriers are touched inside a
single m1 bar, the order is unknown. Such observations are marked **ambiguous** and **excluded from
the directional target**, with the affected fraction reported in `results.json`.

The previous rule — "resolve adversely, SL first" — is incompatible with the side-free target
(§4.2). Adverse for a long means the *down* barrier came first; adverse for a short means the *up*
barrier came first. A single side-free row cannot be both `y_up_first = 0` and `y_up_first = 1`, so a
side-dependent adverse rule cannot be attached to a side-free label without destroying the mirror
identity `y_long = 1 − y_short`. Censoring is the only assignment that stays side-free.

Conservatism is preserved where it actually matters: in the **EV layer** an ambiguous resolution is
priced as a loss for whichever side is being evaluated (§6.4). The label stays honest, the economics
stay pessimistic. Both the censored count and the EV impact of that pricing are reported.

**Quote side and spread — a declared approximation with a sensitivity test.** The available data is
mid-price OHLCV, so barrier touches are evaluated against mid `high`/`low`. Real execution is
quote-side dependent: a long enters at the ask and exits against the bid, a short the reverse, and
the spread varies by hour and regime. Treating spread as a symmetric ladder-index offset is
therefore exact only if the spread is constant, symmetric, known and a whole number of ladder steps
— none of which strictly holds.

The consequence is not merely a cost adjustment: with mid highs and lows, whether a barrier was
*executable at all* can change, and near a few-percentage-point edge that matters. This spec
therefore (a) states the approximation rather than hiding it, (b) applies a time-of-day spread
estimate instead of a single constant, and (c) runs a **quote-side sensitivity analysis**: any cell
whose EV verdict flips under a plausible bid/ask reconstruction is marked FRAGILE regardless of its
point estimate (§6.4). Labelling against true bid/ask data is the correct fix and is recorded as
the first item of future work (§11).

### Empirical geometry tables

The same pass yields, per geometry cell **and prediction decile**, the empirical `P(resolve)` and
`E[PnL | none]` (§5.2). These are computed **on training folds only** and are what §5 uses instead
of models — see §4.3.

---

## 4. Why the target is what it is

This section is the core of the design. It is written out in full because the reasoning
determines the shape of everything else.

### 4.1 Geometry dominates the label

`P(TP first)` is mostly determined by the geometry, not by market state. With
TP = 0.5×ATR and SL = 3×ATR, gambler's ruin gives `P(TP first) = 30/(5+30) = 85.7%` for a
driftless walk — true in any market, in any regime, with no predictive content whatsoever.

Market state moves this by an estimated 1–3 percentage points, consistent with
|IC| ≈ 0.02–0.06.

So a model trained on geometry-and-features together spends ~95% of its capacity learning
arithmetic. Its metrics will look excellent (AUC 0.75!) while carrying no tradeable signal,
and — crucially — **you cannot tell the two apart from the metrics**. This is exactly how
false victories are produced.

### 4.2 Symmetric barriers, conditional on resolution

Two steps remove geometry from the target completely.

**Symmetric barriers** (TP = SL = k). Gambler's ruin gives exactly 50%, so geometry no longer
explains the TP/SL split. But it still determines the `none` class through *scale*:

| Symmetric geometry | EURUSD, ATR=10p | Horizon | TP / SL / none |
|---|---|---|---|
| k = 0.25×ATR | ±2.5 p | 48 bars | 50 / 50 / **~0** |
| k = 1×ATR | ±10 p | 24 bars | 35 / 35 / **~30** |
| k = 4×ATR | ±40 p | 2 bars | 2.5 / 2.5 / **~95** |

**Condition on resolution.** Drop the `none` samples and ask binary: which of the two came
first? Now geometry is gone from the target via both routes, and the base rate is 50% under the
**structural null of directional symmetry**.

That phrasing is deliberate, and an earlier draft got it wrong by saying "exactly 50% by
construction". Symmetric barriers remove the *geometric* preference under a symmetric zero-drift
process; they do not compel the market to produce 50/50 outcomes. Drift, skew, jumps and state
dependence all move the realised base rate, and the design already concedes this by using an
empirical `p̂(k,H)` as the offset (§5.2) rather than a hard-coded `logit 0.5`. So: **0.5 is the null
the offset is shrunk toward, and the empirical rate is measured, not assumed.** The distinction
matters because "by construction" invites skipping the measurement — and a base rate that drifts
from 0.5 is itself a finding.

**Side-free formulation.** For symmetric geometry, `long(TP=k, SL=k)` uses the pair
`(up_k, dn_k)` and `short(TP=k, SL=k)` uses `(dn_k, up_k)` — mirror events, with
`y_long = 1 − y_short` exactly whenever resolved. Keeping both rows would double the sample
with perfectly anti-correlated pairs: no information gained, effective weight halved. So the
phase-0 target is stated without side:

```
y_up_first = 1 if price traversed +k×ATR before −k×ATR
```

Side is a relabelling at inference, not a measurement.

This is the most sensitive instrument the data admits **for the effect it is built to detect**: a
directional preference between symmetric barriers among resolved deals. A FAIL here is therefore
strong evidence against *that* effect, and the cheapest available way to obtain it — but it is not
evidence against every effect on the wider surface. Specifically, symmetric resolved-only labels are
blind to: finite-horizon effects that only appear when `H` binds, asymmetric-barrier effects
(§4.3–4.4), volatility-direction interaction, and any structure in the terminal return of `none`
deals. Those would need their own instruments, and a phase-0 FAIL says nothing about them.

### 4.3 Asymmetric geometry adds no gross edge

For `X_t = μt + σW_t` stopped at `τ` = first exit from `(−b, a)`, optional stopping gives
`E[X_τ] = μ·E[τ]`, and `X_τ ∈ {a, −b}`, hence:

```
gross EV = a·P(up) − b·(1−P(up)) = μ · E[τ]
```

**Gross EV depends only on drift and expected holding time.** Barrier shape enters solely
through `E[τ]`. At zero drift any asymmetry yields exactly zero
(`a·b/(a+b) − b·a/(a+b) = 0`) — it redistributes probability against payoff, nothing more.

And for a driftless walk `E[τ] = a·b/σ²`. Maximising the product `a·b` subject to a fixed
span `a + b = S` gives `a = b = S/2`:

**Symmetric barriers maximise expected holding time, and therefore gross EV, at fixed span —
to first order.**

Two caveats keep this from being an optimality proof for the problem actually being run, and the
spec previously overstated it as "the optimum":

1. **The experiment is finite-horizon.** It stops at `τ ∧ H`, with a third terminal outcome —
   positions liquidated at `H`. Wald itself survives: `τ ∧ H` is a bounded stopping time, so
   `E[X_{τ∧H}] = μ·E[τ∧H]` still holds. What fails is the *payoff decomposition*: `X_{τ∧H}` is no
   longer confined to `{a, −b}`, so the `none` term in the EV equation (§6.4) carries payoff that the
   two-barrier argument does not see. Asymmetry can in principle act through that term.
2. **`E[τ] = a·b/σ²` is the zero-drift result.** Using it to locate the optimum when the whole point
   is a nonzero `μ` is a local approximation, not an exact argument.

So symmetry is a **well-motivated first-order simplification for phase 0**, not a demonstrated
optimum. That is enough to justify the phase-0 design unchanged — the simplification is defensible
and it buys the sensitivity §4.2 needs — but it is not enough to discard asymmetry permanently.
Doing that would require finite-horizon analysis including the `none` payoff, and §4.4 is the
trigger for opening that question rather than a proof it can stay closed.

With costs:

```
EV_net = μ·ab/σ² − c        per unit time:  μ − c·σ²/(ab)
```

Costs amortise against the product `a·b`. The whole trade-off is therefore one-dimensional:
**the span must be wide enough to amortise costs, but narrow enough that the edge has not
decayed** (`feature_lab`: signal at h1–h4, dead by h24). There is no second "asymmetry"
dimension in the problem.

This is why the originally-planned 768-cell asymmetric grid is dropped. Its removal also
eliminates the design's largest selection-bias vector (§5.3).

### 4.4 The one honest argument for asymmetry, and how to test it for free

The Wald result assumes **constant** drift. A real edge is more likely front-loaded — strongest
immediately after the signal. Under decaying drift, a tight TP captures the early move while a
wide SL avoids noise stop-outs, so `TP < SL` could genuinely win.

Two reasons this does not change the plan now: it is a second-order effect, and the required-edge
table (§5.2) shows tight TP is economically dead on costs regardless.

But it is **cheaply probed with no ML at all**: from the first-touch tables, measure `E[PnL]` as a
function of holding time for the top decile of phase-0 predictions. A front-loaded edge shows up
directly on that curve. This ships as a reported plot in phase 0.

Its status is **exploratory evidence, not a definitive test** — an earlier draft called it a "free
test", which claimed too much. The curve is computed on the same folds, on the top decile selected
by the same model, with no multiplicity control and no held-out confirmation; front-loading visible
there does not establish that asymmetric barriers would add OOS EV. What it legitimately does is
decide whether the asymmetric grid is worth opening as a *separate, properly gated* extension. Absent
front-loading, the question stays closed; present, it becomes a new experiment with its own
pre-registration — never a guess, and never a shortcut past a gate.

---

## 5. Estimands, models and losses

### 5.1 Exact decomposition

```
P(TP)   = P(resolve) · P(dir)
P(SL)   = P(resolve) · (1 − P(dir))
P(none) = 1 − P(resolve)
sum     = P(resolve) + 1 − P(resolve) = 1   ✓
```

Any three-class distribution factorises this way uniquely, so nothing is lost relative to a
3-class softmax. What is gained: each factor has its own baseline and its own measurable
contribution.

The two factors are of completely different natures:

- `P(resolve)` asks whether price traverses ±k×ATR within H — a question about **amplitude**,
  i.e. a disguised volatility forecast. Volatility clusters and is genuinely predictable. This
  will work.
- `P(dir)` asks **which way** — the near-unpredictable part, where the 1–3 pp lives.

A monolithic 3-class model would show strong metrics driven entirely by the volatility factor,
while the directional edge could be exactly zero. The split makes that self-deception
impossible.

### 5.2 What each estimand is, and how it is obtained

| | **M2: direction** | `P(resolve)` | `E[PnL \| none]` |
|---|---|---|---|
| Target | `y = 1` if TP touched before SL (ambiguous rows censored, §3) | `y = 1` if either barrier touched within H | `r = (px_at_H − fill)/ATR_t` |
| Type | binary | binary | continuous, bounded to `(−SL, +TP)` |
| Sample | **resolved only** | all | **none only** |
| Obtained by | **model** (§5.3) | empirical `(k,H,decile)` table | empirical `(k,H,decile)` table |
| Baseline / anchor | `logit p̂(k,H)`, shrunk toward `logit 0.5` | — | — |

`P(resolve)` and `E[PnL | none]` are **empirical tables from the labelling engine, not models.**
Feature-conditional versions were the original phase 1; §4.3 showed they are refinements rather
than requirements. `P(resolve)` in particular is directionally neutral and so cannot create edge —
filtering on it selects volatile windows, which raises the TP *and* SL rates by the same factor
and leaves win rate unchanged.

**Geometry reaches `P(none)` by table index, never through a model.** Geometry is the dominant
driver of `P(none)` — wider `k` resolves less often, longer `H` more often — and that dependence is
arithmetic. Keeping it in a `(k, H)`-indexed table means it cannot be mislearned and never has to be
extrapolated. Nothing about geometry passes through the fitted model at all: its target has a base
rate of exactly 50% in every cell (§4.2).

**What makes an *unconditional* table admissible is the ATR scaling.** Barriers are `k × ATR_t`, not
`k` pips, so a table entry is approximately stationary across volatility regimes: 2×ATR is 12 pips in
a quiet market and 40 in a violent one, and the resolve fraction stays comparable. This is a
load-bearing assumption, so it is tested (§7, test 14) rather than asserted.

> **Measured, and REFUTED.** Test 14 has now been run on real data and it **fails on all three
> symbols**. Maximum `P(resolve)` spread across `ATR_t` terciles: EURUSD **0.4335** (12 of 36 cells
> above the 0.25 threshold), BTCUSDT **0.4035** (7 of 36), ETHUSDT **0.3107** (1 of 36). Cited to
> `deal_lab/runs/label_<symbol>_<sha6>/stationarity.csv`; see `deal_lab/LABELS.md`.
>
> For calibration, the same measurement on a synthetic constant-volatility walk gives ~0.15, and that
> residual is a property of ATR rather than of markets: `ATR_t` is a *trailing* 14-bar mean while
> resolution depends on volatility going *forward*, so a high `ATR_t` only means the backward window
> happened to be volatile and the barriers are absolutely wider. On real data the two effects oppose
> each other, because real volatility clusters and a high `ATR_t` genuinely does predict high forward
> volatility — so the real figure is not the synthetic one plus noise, it measures something else. It
> is reported on its own terms.
>
> **Consequence, which this section's own text already prescribes:** the tables must be conditioned
> on volatility. So the Part 2 estimand tables are indexed by
> **`(k, H, ATR tercile, decile of p̂)`** — the volatility dimension sits on top of the decile
> dimension added after the external review, not instead of it. An unconditional `(k, H)` table is no
> longer defensible on this data, and the paragraph above should be read as the argument for *why ATR
> scaling was worth trying*, not as an established property.

**Tables are indexed by `(k, H, ATR tercile, decile of p̂)`, not by `(k, H)` alone.** The ATR-tercile
dimension is not optional: test 14 refuted the stationarity assumption on real data (see the note
above). The decile dimension is the separate fix described below. A row-level EV needs
row-level conditional quantities; substituting marginals into it is biased in general:

```
EV(x)  ≠  r̄(k,H) · k · (2p(x) − 1)  +  (1 − r̄(k,H)) · m̄(k,H)  −  c
```

An earlier draft used the marginal tables and defended it with "`P(resolve)` is directionally
neutral, so filtering on it leaves win rate unchanged". That defence only holds under a symmetric
driftless process: in general resolution and direction are **both** functions of volatility, drift
and skew — the very quantities the features proxy — so they are dependent and the claim is false as
stated.

Two distinct errors follow, and the second is worse:

- **`P(resolve)`** enters as a *multiplier* on `(2p − 1)`, so getting it wrong is a scale error in EV.
  In a low-volatility window the true value sits below the table value, EV is overstated, and the
  system over-trades exactly where deals fail to reach TP and pay costs to exit on time. Near the EV
  threshold — and every decision in §6.2 sits there, with single-digit-pp margins — a scale error
  flips decisions.
- **`E[Δ|none]`** is worse because in high-`none` cells it *dominates* EV, and it is precisely where
  directional information would show up. At `P(none) = 0.95` almost all of EV comes from a term the
  marginal table replaces with a near-zero constant. The INSUFFICIENT rule (§6.3) does **not** protect
  against this: ~20k test samples × 5% resolved ≈ 1000, comfortably above the 500 threshold, so such
  a cell is scored on a term that was never estimated.

Conditioning both tables on the prediction decile fixes this at the level that matters for EV, using
machinery that already exists — 36 cells × 10 deciles = 360 entries per table, **zero additional
fitted models**. Deciles are assigned by the phase-0 model's own `p̂`, with the decile boundaries
taken from the **training fold** and applied unchanged to test.

This also yields a free adequacy check: **if the tables come out flat across deciles, objection #3
is empirically void** and the marginal form was fine all along. If they come out steeply sloped, the
full cross-fitted treatment (separate conditional models for `P(resolve | x)` and
`E[return at H | none, x]`) becomes justified — and is recorded as future work (§11) rather than
assumed now, because it re-creates exactly the selection surface §4.3 removed.

The OOS transfer check on the tables (§7, test 13) is reported per cell, and a cell whose realised
resolve rate falls outside the training table's block-bootstrap CI is marked FRAGILE (§6.4).

Baseline shrinkage, with no room for tuning:

```
p̂_cell = (n_success + m·p_anchor) / (n_cell + m)
```

`m` is estimated by **method-of-moments empirical Bayes on the training fold**, from the spread of
cell frequencies around the anchor. A principled procedure, not a knob tuned to pass.

The analytic gambler's-ruin value `b/(a+b)` serves double duty as the shrinkage anchor and as a
**correctness test of the labeller** (§7, test 1).

### 5.3 The two model classes and why both

They have different jobs, not equal votes.

**Regularized logistic with offset — the measuring instrument.** A coefficient reads directly:
"one sigma of `semivar_ratio` shifts `P(up_first)` by X pp". Critically, that is
**cross-checkable against work already done**: `feature_lab` measured |IC| ≈ 0.02–0.06 for these
same features, and the implied effect must agree in order of magnitude. If the logistic reports
10× what the IC implies, something is broken. SHAP affords no such check — it is unstable across
folds and does not convert into IC-comparable units.

**CatBoost with `baseline` — the detector.** Finds what a linear form cannot: interactions,
thresholds, regime dependence. "Mean reversion works only in high volatility" is an interaction
an additive logistic captures only partially. Chosen over LightGBM for ordered boosting (reduces
target overfitting, which matters at 1–3 pp) and good defaults — the latter matters under the
"never tune to pass" rule. All seven admitted features are continuous (§8.2), so native
categorical support is not a factor in the choice.

The value is that **each disagreement pattern is diagnostic**:

| Logistic | CatBoost | Interpretation |
|---|---|---|
| `ΔLL > 0` | `ΔLL > 0` | effect robust to model class — strongest evidence |
| `≈ 0` | `ΔLL > 0` | genuine nonlinearity **or** overfitting. Ambiguous |
| `ΔLL > 0` | `≈ 0` | CatBoost overfit the train fold and lost OOS → weak linear effect; trust the logistic |
| `≈ 0` | `≈ 0` | no signal |

Row 3 is not hypothetical: at 1–3 pp a flexible model can genuinely lose to a rigid one because
variance dominates. A single model cannot distinguish that case from "no signal".

Cost: logistic on 380k × 7 is sub-second. This is free diagnostics, so the bar for including it
is low.

### 5.4 Loss

Both classes are trained on **weighted log-loss**, which is also the primary evaluation metric.

Log-loss is a strictly proper scoring rule — minimised only by the true probability. We need
**calibrated** probabilities because EV is computed from them, and a model with excellent AUC and
broken calibration produces wrong EV while AUC cannot see the problem. Threshold accuracy is used
nowhere: it is not proper and is blind to calibration.

**Logistic formulation:**

```
minimize  −Σ wᵢ [ yᵢ·log σ(oᵢ + β₀ + xᵢᵀβ) + (1−yᵢ)·log(1 − σ(oᵢ + β₀ + xᵢᵀβ)) ] + λ‖β‖²
```

- `oᵢ` — offset, **fixed, not learned**
- `β₀` — intercept, **unpenalised** (absorbs global baseline miscalibration)
- `λ` — L2, selected by nested CV **inside the training fold**

**CatBoost:** `loss_function='Logloss'`, `baseline=o` in the `Pool`, `sample_weight=w`. Early
stopping on an inner-validation slice carved **from the training fold**, never from test.

Because `o` is fixed, neither model can relearn the geometry — only the correction market state
provides. If there is no correction, they return zero and `ΔLL = 0`. That is the clean
measurement, and it is why the geometry null is structural here rather than an external check
someone might forget to run.

**`ΔLL` is reduced-versus-full, with identical intercept treatment on both sides.**

```
reduced:  σ(oᵢ + β₀)                    offset + unpenalised intercept, no features
full:     σ(oᵢ + β₀ + xᵢᵀβ)             the same, plus market-state features

ΔLL = LL_reduced − LL_full              both fitted on the same training fold,
                                        both evaluated on the same test fold
```

An earlier draft defined `ΔLL` against the raw offset `σ(o)` while the fitted model carried an
unpenalised `β₀`. That is a genuine false-positive channel, not a test-writing slip. The cell
baseline is **deliberately biased** by the empirical-Bayes shrinkage toward `logit 0.5` (§5.2); a free
intercept then removes exactly that bias; and `ΔLL` scores the removal as though market state had
supplied it. The measurement would have credited unconditional recalibration to predictive features —
in a design whose entire purpose is telling those two apart.

Comparing reduced against full closes it: both models get the same offset, the same intercept freedom
and the same calibration treatment, so the only difference between them is `xᵢᵀβ`. The same rule
applies to CatBoost — its reduced model is the offset plus a fitted scalar bias, trained with
identical weights, folds and stopping rule.

This makes test 7 well-posed too: with zero features the *full* model must reproduce the *reduced*
model exactly, hence `ΔLL = 0` — a statement about two comparable fits rather than about `σ(o)`.

### 5.5 Sample weights and confidence intervals

A label at bar `t` with horizon H overlaps the labels at `t+1 … t+H−1`. Nominal `n = 10⁵` is
fiction.

```
wᵢ = 1 / (number of labels overlapping label i's window)
```

Average uniqueness (López de Prado), applied in the loss of both model classes.

**Separately and mandatorily:** all confidence intervals come from a **block bootstrap**, never from
binomial formulas. A naive binomial CI on 10⁵ samples would read ±0.3 pp and be catastrophically
overconfident against a 1–3 pp effect.

**Block length is a sensitivity axis, not a constant.** `H_max` (48 bars) is the minimum that
addresses *mechanical* label overlap, and using it alone would still understate dependence: volatility
regimes, trends and model-error autocorrelation all persist far longer than 48 hours. Every CI is
therefore reported at three block lengths — `H_max`, one week, one month — and **the widest is the one
that gates**. A result that survives only at the shortest block is reported as such and does not pass.
A stationary bootstrap with a geometric block distribution is the fallback if the fixed-block CIs prove
unstable across those three settings.

**Symbols are clustered replications, not three independent draws.** BTCUSDT and ETHUSDT are
routinely ~0.8 correlated; treating them as two independent confirmations would mean requiring the same
crypto regime twice and calling it cross-market evidence. They count as **one cluster**. The verdict
rule in §6.3 is written in terms of FX and crypto clusters rather than a symbol count for exactly this
reason.

### 5.6 Prohibited

| Prohibited | Reason |
|---|---|
| Class rebalancing / `class_weight` | destroys calibration, and EV is computed from probabilities |
| Early stopping on the test fold | leakage |
| Selecting λ or hyperparameters on test | leakage |
| Tuning the EV threshold on test | leakage; the threshold is fixed on train |
| Accuracy / AUC as the primary metric | not proper, blind to calibration |
| Estimating baselines over full history | baselines are training-fold only |

### 5.7 How many models are trained

Three counts, easily conflated:

**One estimand is modelled.** `P(dir)` only. `P(resolve)` and `E[PnL | none]` are empirical
`(k, H, decile)` frequency tables from the labelling engine (§5.2) — nothing is fitted for them.

**Two model classes, not an ensemble.** Both learn the same target; predictions are never averaged
and the EV gate consumes one class. The logistic is the pre-registered primary statistic; CatBoost is
robustness only and cannot create a PASS (§6.3). The second exists because the disagreement pattern is
diagnostic (§5.3).

**Each class is fitted twice per cell-fold: reduced and full.** `ΔLL = LL_reduced − LL_full` requires
both sides to carry the same offset and the same intercept freedom (§5.4), so the reduced model is a
real fit, not a formula.

**One fit per (symbol, fold, cell, class).** The model is fitted **per cell**, not pooled across
geometries with `(k, H)` as features. The reason is empirical, not stylistic: `feature_lab` finds the
signal to be **horizon-dependent** — nearly all seven admitted features are PASS at h1 and FAIL at
h4/h24. A pooled fit with shared coefficients assumes the directional edge has the same functional
form at every geometry, which is precisely the hypothesis under test. Per-cell fitting can detect
"edge at H=2, none at H=48"; a pooled fit cannot. The cost — 36× smaller samples per cell, with
degenerate corners — is already handled by the INSUFFICIENT verdict (§6.3).

| Symbol | cells × folds | cell-folds |
|---|---|---:|
| EURUSD | 36 × 11 | 396 |
| BTCUSDT | 36 × 1 | 36 |
| ETHUSDT | 36 × 1 | 36 |
| | **total** | **468** |

`468 cell-folds × 2 classes × 2 (reduced + full) =` **1872 fits**, less the INSUFFICIENT cells, which
are not fitted at all. Plus the confirmation run: the one pre-registered cell, refitted once per symbol
on the pre-hold-out data — 3 cell-fits × 2 × 2 = 12. Logistic on ~3k rows × 7 features is milliseconds;
phase 0 is tens of minutes, dominated by CatBoost.

**λ is selected once per (symbol, fold) and reused across all 36 cells**, on purged inner folds
(§6.1). Thirty-six independent λ searches on small samples would be another selection-noise vector of
exactly the kind this design removes elsewhere. Same rule for CatBoost hyperparameters: fixed defaults,
never per-cell.

**Deployable artefacts: zero.** Phase 0 produces a measurement — the `ΔLL(k, H)` surface — not a
model to run. Deployment is out of scope (§11).

---

## 6. Validation, gates and EV

### 6.1 Walk-forward — rolling, not expanding

This is the direct iFVG lesson. That project trained on 13 years and backtested on 2–3, and its
own postmortem recommends validating on slices **length-matched** to realistically available
history.

```
train 12 mo  ─┬─ purge 48 bars ─┬─ test 3 mo ─┐
              │                 │             │
       last 48 bars of        48-bar gap    step = 3 mo
       train dropped          (embargo)   (test windows do not overlap)
```

| Symbol | Walk-forward history | Folds | Confirmation hold-out |
|---|---|---:|---|
| EURUSD | 2022-01-02 → 2025-10-26 | 11 | 2025-10-27 → 2026-04-27 |
| BTCUSDT | 2024-07-21 → 2026-01-20 | **1** | 2026-01-21 → 2026-07-21 |
| ETHUSDT | 2024-07-21 → 2026-01-20 | **1** | 2026-01-21 → 2026-07-21 |

**13 non-overlapping test windows**, measured on the real data rather than assumed. Crypto gets one
fold each — that is what the data allows; folds are not manufactured and the count is reported.

An earlier draft of this table said 2 for each crypto symbol, giving 15. That was arithmetic error,
not a data change: the crypto series begins at **14:00**, not midnight, so the research span ends
2026-01-20 23:00 and a second fold would need data through 2026-01-21 14:00 — short by exactly 15
hours. The cutoff was deliberately **not** moved to recover the fold. Choosing a boundary to obtain a
target fold count is indistinguishable in effect from tuning, whatever the intent, and crypto's role
here is already bounded: §5.5 counts BTC and ETH as one cluster, and the measured power (§7, test 1a
notes) leaves crypto able to contradict but not to confirm. One fold makes that starker; it does not
change any conclusion that was available at two.

**The confirmation hold-out.** The final ~6 months of every symbol are removed before any labelling,
fitting, cell selection or reporting, and are touched **exactly once** — at the end, for the single
pre-registered geometry cell and side chosen on walk-forward data (§6.4). No iteration, no second
look, no "let's also check the runner-up". If the confirmation contradicts the walk-forward result,
the confirmation is what gets published.

This one device answers two separate objections, which is why it is worth its cost:

1. **Prior selection has already consumed the walk-forward history.** The seven admitted features were
   chosen by `feature_lab` on these same symbols over overlapping periods (§8). Walk-forward fitting
   cannot undo selection that happened before the folds existed, so phase-0 `ΔLL` is honestly
   *conditional on a feature set selected on overlapping history* — and is reported with that
   qualification attached. The hold-out is the only part of the data on which that conditioning does
   not apply.
2. **Winner's curse.** A 95% lower bound computed on the argmax of 72 estimates is still
   selection-biased (§6.4). Evaluating one frozen choice on untouched data is the cleanest available
   correction.

**The cost, stated plainly: crypto loses its ability to confirm anything.** What limits a block
bootstrap is effective blocks, not raw samples — EURUSD retains 11 folds × ~1560 bars / 48 ≈ 357
blocks, while crypto drops to 2 × ~2160 / 48 ≈ 90. A quarter of the effective sample means roughly
double the detectable effect size. Requiring FDR significance on crypto would therefore manufacture
FAILs from missing power rather than from missing effect, so §6.3 does not require it: crypto
replicates by **sign**, EURUSD carries the statistical weight, and the realised power of each cluster
is reported next to its verdict. A crypto result that merely fails to contradict is recorded as
exactly that.

**Purged nested inner validation.** The outer split has purge and embargo; the *inner* split needs
them too, and an earlier draft omitted this. λ selection and CatBoost early stopping run on inner
folds carved from the training fold, and because labels overlap for up to 48 bars an ordinary inner
split leaks overlapping outcomes between inner-train and inner-validation. Inner folds are therefore
time-ordered with the same 48 + 48 purge and embargo. Refitted **inside each inner split**, never
once outside it: feature scaling, cell baselines and the shrinkage parameter `m`, the decile
boundaries, the calibration map, hyperparameters and the stopping iteration.

**Purge:** the last 48 bars of each training window are dropped, since their labels cross the
boundary. **Embargo:** a further 48-bar gap. 96 bars of isolation out of ~8760 — a negligible
price.

Three symbols are three independent replications; cross-market consistency is the strongest
evidence available, exactly as `FEATURES.md` uses it.

### 6.2 Required edge — the number that frames everything

From the EV equation, breakeven requires:

```
required edge (pp) = 100 × costs / (2 × P(resolve) × TP)
```

EURUSD at ATR(14) = 10 pips, costs = 0.7 bp/side commission (≈1.5 pips round trip, consistent
with the $151/1M figure in the root README) + ~0.3 pip spread ≈ **1.8 pips**:

| Geometry | TP (pips) | P(resolve)* | Required `P(dir)` | Required edge |
|---|---:|---:|---:|---:|
| 1×ATR | 10 | 0.70 | 62.9% | **+12.9 pp** |
| 2×ATR | 20 | 0.65 | 56.9% | +6.9 pp |
| 3×ATR | 30 | 0.60 | 55.0% | +5.0 pp |
| 4×ATR | 40 | 0.50 | 54.5% | +4.5 pp |

\* illustrative; the labelling engine computes the real values.

**The table above is orientation only — costs are applied per observation.** EV is denominated in ATR
units while commissions and spreads are quoted in pips and basis points, and `ATR_t` varies by an
order of magnitude across the sample. Dividing one representative cost by one representative ATR is
therefore not equivalent to charging each opportunity its own cost. The implementation computes
`cost_t / ATR_t` per row from the contemporaneous price, the time-of-day spread estimate, the
commission schedule and the instrument specification. For crypto that cost also includes **funding**
and any short-side borrow, which are asymmetric between long and short — so the §6.4 claim that "costs
are identical for both sides" holds for FX and is *not* assumed for crypto, where the two sides are
priced separately.

Crypto is worse, not better: BTCUSDT round trip ≈11 bp against ATR(h1) ≈ 50 bp gives ≈**+15.7 pp**
required at 1×ATR, ≈+5.5 pp at 4×ATR.

Three consequences:

- **The narrow end of the envelope is economically dead.** 12.9 pp required at 1×ATR on EURUSD,
  15.7 pp on BTCUSDT, rising to ≈38 pp at 0.25×ATR. Against |IC| ≈ 0.02–0.06 that is not "hard", it
  is excluded. This independently reproduces the 57.6% breakeven figure from the iFVG postmortem.
- **Economics pushes toward wide spans** (4–5 pp is at least plausible).
- But **`feature_lab` says signal lives at short horizons**, and a wide span on a short horizon means
  high `P(none)`, which lowers `P(resolve)` and pushes the required edge back up.

That tension — *costs demand wide targets, signal exists only at short horizons* — is the central
question of the project. The labelling engine produces the whole surface at once, so we **look**
rather than guess.

It also follows that **the edge must be measured as a function of selectivity** (by decile), not as
one aggregate. 4–5 pp on average is implausible; 4–5 pp in the top decile is not. A selector built
on that will trade rarely, and that is expected.

### 6.3 Phase-0 gate — criterion fixed before the run

Phase-0 grid spans the full chosen envelope: `k ∈ {0.25, 0.5, 1, 2, 3, 4} × H ∈ {2, 4, 8, 16, 24, 48}`
= **36 cells** per symbol. Labels for all of them already exist from the single labelling pass, so
breadth is free.

**Two pre-registered FDR families.** Benjamini-Hochberg at α = 0.05 is applied *within* each family
separately:

| Family | Cells | Why separate |
|---|---|---|
| **Primary** | `k ∈ {2, 3, 4}` × all H | the economically plausible region (§6.2: 4.5–6.9 pp required) |
| **Exploratory** | `k ∈ {0.25, 0.5, 1}` × all H | required edge 13–38 pp — reported, but a discovery here is not tradeable |

Pooling all 36 into one family would spend power on cells that cannot pay costs even if the effect
is real. Splitting is pre-registration, not an ad-hoc cut: both families are declared before the run
and both are reported in full. Note the corollary — a PASS in the exploratory family alone means
"the effect is real but not tradeable at these costs", which is a genuine scientific result and an
explicit no-trade outcome.

**Degenerate corners.** A cell with fewer than 500 resolved samples aggregated across test windows
is marked **INSUFFICIENT**, reported, and excluded from its FDR family rather than counted as a
FAIL. This handles corners like `k=4, H=2`, which almost never resolve. Exclusions are listed in
`results.json` — a silently dropped cell would read as coverage we do not have.

**The hypothesis hierarchy, stated exactly.** An earlier draft applied BH to geometry cells while
also searching over two model classes, three symbols, two families and ten deciles, which left the
PASS rule without a well-defined familywise interpretation. The hierarchy is now explicit:

| Level | Rule |
|---|---|
| **Primary statistic** | **one** per `(symbol, k, H)`: block-bootstrap `ΔLL` of the **regularized logistic**, one-sided |
| **Model class** | CatBoost is **robustness, not a discovery path**. Its `ΔLL` is reported per §5.3 and can downgrade a verdict to WARN; it can never create a PASS on its own |
| **FDR** | BH at α = 0.05 within each pre-registered family, within the FX cluster; crypto is not FDR-tested (no power, see §6.1) |
| **Deciles** | reported diagnostics only. No decile-level p-value enters any BH procedure |
| **Symbols** | clusters, not replicates (§5.5): FX = {EURUSD}, crypto = {BTCUSDT, ETHUSDT} |

The logistic is pre-registered as primary because §5.3 already assigns it the role of measuring
instrument — its coefficients are cross-checkable against `feature_lab`'s IC, and CatBoost's are not.
Nominating it removes an entire discovery path at the cost of some power against pure interactions,
which is the right trade when the failure mode being defended against is a false PASS. A
CatBoost-only finding is a WARN and a reason to design a new experiment, not a result.

| Verdict | Condition |
|---|---|
| **PASS** | FX: primary statistic FDR-significant with `ΔLL > 0` in the **primary** family, and fold sign consistency ≥ 0.66 across its 11 folds. Crypto: `ΔLL > 0` in sign on **both** symbols (significance not required). CatBoost `ΔLL > 0` in sign |
| **WARN** | FX significant but crypto sign negative or split, OR CatBoost disagrees in sign (§5.3 rows 2–3), OR sign consistency < 0.66, OR significance only in the **exploratory** family |
| **FAIL** | no FDR-significant positive primary `ΔLL` in either family |

Crypto's role is deliberately weak — it can contradict but not confirm — and the **realised power of
each cluster is printed beside its verdict**, so "crypto agreed" is never read as independent
corroboration of a strength it cannot supply.

**FAIL stops the work.** The EV gate is not run, the confirmation hold-out is never touched, and the
negative result is written up. That is the entire purpose of making phase 0 cheap.

**WARN proceeds** with the caveat recorded explicitly, so a CatBoost-only or FX-only finding is
neither discarded nor presented as solid.

Economics is **reported but does not gate** phase 0: the required edge (§6.2) is printed beside the
measured edge so the "effect is real but too small" case is visible immediately. Phase 0's bar is
statistical, not economic.

### 6.4 EV gate

The same 36 symmetric cells. For a **long** at symmetric width k:

```
EV_long = P(resolve)·k·(2p − 1) + P(none)·E[Δ|none] − costs
```

where `p = P(up_first | resolved)` from the phase-0 model, and both `P(resolve)` and
`E[Δ|none] = E[(px_at_H − fill)/ATR]` are read from the **decile-conditioned** tables at
`(k, H, decile of p̂)` — see §5.2 for why the marginal form is biased here. The **short** is obtained
by the mirror substitution `p → 1−p` and `E[Δ|none] → −E[Δ|none]`:

```
EV_short = P(resolve)·k·(1 − 2p) − P(none)·E[Δ|none] − costs
```

This is where the side-free phase-0 target (§4.2) is cashed in: one model, both sides, no extra
estimation. For FX, costs are identical on both sides, so at most one of the two can be positive; for
crypto they are **not** (funding and borrow are asymmetric, §6.2), so both sides are priced separately
and the mutual-exclusivity shortcut is not used.

**Ambiguous resolutions are priced as losses here.** Same-minute double touches are censored out of
the directional label (§3) but are not free: in the EV layer each is charged as a loss for whichever
side is being evaluated. This is where the adverse convention belongs — it is a cost assumption, and
cost assumptions live in the validation layer. Their EV impact is reported separately so the
conservatism is visible rather than baked in silently.

Costs live **only in this layer** and are applied analytically, so re-pricing never means
relabelling. Baseline: EURUSD 0.7 bp/side + a time-of-day spread estimate (~0.3 pip average); crypto
5.5 bp/side + 1 bp + funding. Stress tier: **2×**. All charged per observation as `cost_t / ATR_t`,
per §6.2.

**What counts as a deal.** The ≥30-deals criterion is meaningless without this, and an earlier draft
left it undefined. The selection policy is deterministic and fixed on training data only:

| Question | Rule |
|---|---|
| Threshold | the EV threshold is the smallest value that yields ≥30 deals per window **on the training fold**, then frozen for test |
| Which cell fires | at each timestamp at most **one** deal: the single highest-EV `(k, H, side)` above threshold |
| Overlapping positions | **no overlap.** While a deal is open, later signals are skipped and counted as suppressed |
| Reversals | not permitted — an opposing signal does not flip an open position, it is skipped |
| Reporting | raw opportunities, deals taken, and deals suppressed by the overlap rule are reported separately |

Thirty overlapping hourly signals are not thirty independent deals, and the no-overlap rule is what
makes the count mean what it says. Effective independent trades are also reported alongside the raw
count.

**Calibration is gated, not merely plotted.** EV is computed from probabilities, so miscalibration
translates directly into wrong EV — and average log-loss can improve while the top decile, the only
region actually traded, stays badly calibrated. A calibration map (isotonic) is fitted **inside each
training fold**, inside the purged inner split, and applied unchanged to test. Gates:

| Gate | Condition |
|---|---|
| Global calibration | test ECE within its block-bootstrap CI of the training ECE |
| **Tail calibration** | in the traded decile, realised frequency inside the CI of predicted mean |
| EV calibration | realised PnL per deal inside the CI of predicted EV |

A cell failing tail calibration is FRAGILE at best, whatever its point EV.

| Cell verdict | Condition |
|---|---|
| **PASS** | OOS EV > 0 at baseline costs **and** at 2×; EV > 0 in ≥66% of folds; ≥30 deals per test window; tail calibration passes; EV verdict stable under the quote-side reconstruction (§3) |
| **FRAGILE** | EV > 0 at baseline, ≤0 at 2× — **or** the realised resolve rate falls outside the training table's block-bootstrap CI (§7, test 13) — **or** tail calibration fails — **or** the verdict flips under quote-side reconstruction |
| **FAIL** | otherwise |

Cross-symbol agreement is **not** required here: FX and crypto legitimately differ in economics.
Reporting is per symbol.

**Selection-bias correction — by frozen choice, not by a lower bound.** An earlier draft published the
95% lower confidence bound of the best cell and printed the number of cells scanned. That is not a
correction: an ordinary LCB computed *on the selected winner* is still selection-biased, and disclosing
the search size does not remove the bias. The procedure is now:

1. **Select on training data only.** The cell and side are chosen by EV computed on training folds. The
   choice is written to `results.json` **before** test EV is computed.
2. **Evaluate the frozen choice out-of-sample** across the walk-forward test windows. This estimate is
   unbiased for the pre-committed choice because no selection happened on it.
3. **Report the full surface with a simultaneous band**, so the exploratory scan is still visible without
   its maximum being read as an estimate. The maximum statistic is additionally bootstrapped to quantify
   how much of the best cell's apparent edge is selection noise.
4. **Confirm once on the hold-out** (§6.1). The pre-registered cell, one evaluation, no iteration.

The maximum of 72 estimates (36 cells × 2 sides) is biased upward; this repo has already published a
best-of-122 experiments once. Dropping the 768-cell grid (§4.3) shrank the exposure by more than an
order of magnitude, and steps 1–4 are what actually close it.

---

## 7. Tests

One test matters more than the rest.

**Test 8 — calibrating the instrument.** On synthetic data with **no conditional signal**, the
out-of-sample `ΔLL` distribution must centre at ≤0. This asks whether the instrument reads zero on
nothing. Given this repo's history, it must pass **before** any run on real data — otherwise a
positive result means nothing.

| # | Test |
|---|---|
| 1a | **symmetric barriers, finite `H`:** on a symmetric driftless synthetic walk, `P(up_first \| resolved by H) = 0.5` for every `H`. Exact by symmetry, so this is the strongest correctness check available for what phase 0 actually runs |
| 1b | **asymmetric barriers:** `P(up_first \| resolved) → b/(a+b)` only as `H → ∞`; the test asserts *convergence* across increasing `H`, plus agreement with a trusted simulation at finite `H` |
| 2 | deterministic monotone path → known first-touch index |
| 3 | mirror symmetry: negating the path swaps `t_up`/`t_dn` exactly |
| 4 | intra-minute ambiguity: both barriers touched → sample marked ambiguous, excluded from the directional target, counted in the reported fraction, and charged as a loss in the EV layer |
| 5 | purge/embargo: property test over random fold boundaries — no training label reaches the test window |
| 6 | feature causality: `feature_lab.leakage.leakage_check` on each of the 7 (reused, not reimplemented) |
| 7 | offset correctness: with zero features the **full** model reproduces the **reduced** model exactly, hence `ΔLL = 0`; noise features → `ΔLL ≈ 0`. Stated against the reduced model, not against `σ(o)`, per §5.4 |
| 8 | **`ΔLL` null distribution centres at ≤0 on synthetic no-signal data** |
| 9 | overlap weights on a small hand-checkable case |
| 10 | block bootstrap CI coverage on a synthetic null: nominal 95% ≈ 95% |
| 11 | identity `P(TP) + P(SL) + P(none) = 1` |
| 12 | determinism: same seed → identical results |
| 13 | **`P(resolve)` table transfers OOS**: per cell, the realised test-window resolve rate lies inside the training table's block-bootstrap CI. EV is computed from this table, so a table that does not transfer makes EV meaningless |
| 14 | **ATR scaling does its job**: the `P(resolve)` table is comparable across `ATR_t` terciles. If it is not, barriers in ATR units are not the stationary parameterisation §5.2 assumes, and the table must be conditioned on volatility. **RUN, AND FAILED on all three symbols** — 0.4335 / 0.4035 / 0.3107 against a 0.25 threshold, so the tables are conditioned on volatility (§5.2) |
| 15 | **horizon mapping via calendar**: `H` bars resolves to the timestamp of bar `t+H`, verified across weekends, holidays and DST transitions. A synthetic FX calendar with a known gap asserts that `H=48` never silently becomes 2880 minutes |
| 16 | **m1 hygiene**: missing minutes, duplicate bars and h1/m1 aggregation consistency (resampled m1 must reproduce the h1 bar). Gaps are absent, never imputed |
| 17 | **entry convention is executable**: barriers derive from the fill price at the next m1 open, and no feature input uses any bar after `t`. A fixture where `close_t` differs materially from the next open must produce different labels under the two conventions — the test fails if they coincide, which would mean the convention is not actually applied |
| 18 | **hold-out discipline**: the confirmation window is unreadable until the pre-registered cell is written to `results.json`. Enforced in code — an attempt to load it earlier raises |
| 19 | **train-only artefacts**: decile boundaries, calibration map, cell tables, shrinkage `m` and λ are all fitted inside the training fold; a property test asserts each is byte-identical when the test fold is permuted |

---

## 8. Features

### 8.1 Admission rule

A feature is admitted only if, in `feature_lab` full-mode runs, it is:

1. **non-FAIL (PASS or WARN) on ≥2 of the 3 datasets**, and
2. **consistent in IC sign across all datasets where it is non-FAIL**.

This deliberately mirrors the phase-0 verdict rule (§6.3): both demand cross-market evidence rather
than a single-dataset result. Using a looser bar for feature admission than for the verdict would let
evidence in through a door the gate is built to guard.

**This selection has already consumed the walk-forward history, and that is stated rather than
hidden.** These seven were chosen by `feature_lab` on the same three symbols over periods that overlap
the walk-forward folds. No amount of purging inside those folds can undo a selection that happened
before they existed, so at the research-programme level the walk-forward result is **not** fully
out-of-sample. Two consequences follow, both binding:

1. Phase-0 `ΔLL` is reported as *conditional on a feature set selected on overlapping history*. The
   qualification travels with the number, not in a footnote.
2. The confirmation hold-out (§6.1) is the only data on which that conditioning does not apply, which
   is the main reason it is worth its cost in folds.

Re-running feature selection inside each outer training fold would be the fully clean alternative. It
is rejected for this pipeline because `feature_lab`'s gate is a multi-day full-mode procedure per
feature per dataset, not something that can run 15 times inside a walk-forward loop — and a cheaper
approximation of it would no longer be the gate the admission rule refers to. Recorded as future work
(§11).

No feature is admitted on theoretical grounds while failing this rule. That closes the specific
path by which this repo previously produced a 68-feature model on 44 samples, and it is a direct
application of `AGENTS.md`'s *"a FAIL is a FAIL — form a NEW hypothesis"*.

**Cluster deduplication** applies on top: `FEATURES.md` is emphatic that most survivors are one
signal in different wrappers — roughly 8 effective dimensions dressed as 35+ columns — so
admitting all of them would widen the overfit surface exactly where sample overlap already
inflates effective n, and make SHAP unreadable.

### 8.2 The seven

Each of these met the §8.1 rule on the development data. The per-dataset verdicts are in the
private development log and are not reproduced here.

| Feature | Sign | Rationale |
|---|:--:|---|
| `close_loc_bar` | − | strongest-effect representative of the mean-reversion cluster |
| `dist_ema_10` | − | mean reversion, different construction |
| `vwap_dist` | − | volume-based |
| `force_index` | − | volume-based, different construction |
| `reg_slope` | − | slope/trend, construction distinct from all of the above |
| `semivar_ratio` | **+** | orthogonal to the mean-reversion cluster |
| `upper_wick_frac` | **+** | orthogonal to the mean-reversion cluster |

### 8.3 Excluded, and why

| Feature | Reason |
|---|---|
| `atr_ratio` | non-FAIL on one dataset only, **and** its IC sign differs between FX and crypto |
| `volume_ratio` | same, mirrored |
| `hour` | non-FAIL on one dataset only; intraday seasonality is a different phenomenon in 24/7 crypto markets |

`atr_ratio` and `volume_ratio` were candidates for a "regime context" slot — features with weak
univariate IC that could matter as interaction partners, on the reasoning `FEATURES.md` itself
gives (*"SHAP ≠ one-dimensional IC ... they matter as regime context"*). They are excluded because they fail
the admission rule on both counts, not just the first. Should a regime-context slot ever be
reintroduced, it must be pre-declared before the run and validated by ablation (OOS `ΔLL` with and
without), so that the theory becomes a measurement rather than an assumption.

Imported as modules from `feature_lab/features/` — never reimplemented. This is the specific
discipline that closes the iFVG train/serve gap. Early bars are dropped per `max(warmup)`.

### 8.4 The feature space looks exhausted for direction

Across three batches, 106 candidates have been gated. The survivors collapse to roughly 8 effective
dimensions, and **nothing orthogonal has been found since `semivar_ratio`**.

Batch 3 is the sharpest evidence. It ported a full causal SMC/ICT engine — causal swings, 3-candle
FVGs, market shift/flip, OTE zone, Dealing Range — verified line-by-line against `dealing_range.py`
and leakage-proofed on 5000 samples. The structures are real and causal, but on this data they
showed no detectable h1 directional information. Daily and weekly bars gave the same picture (with
the caveat that w1's n=226 makes a FAIL there a statement about power, not about signal).

**This raises the prior that phase 0 returns FAIL**, and that expectation is recorded here
deliberately. It is not a reason to change course: the pipeline is designed to make that outcome
cheap, early and honest. It is a reason not to treat a FAIL as surprising, and not to go looking
for a looser gate when it arrives.

### 8.5 `feature_lab` cannot screen amplitude features

`feature_lab`'s target is *signed* forward return, so an amplitude predictor has ≈zero directional
IC **by construction**. A FAIL on `variance_ratio`, `efficiency_ratio`, `adx_14` and
`donchian_squeeze_ratio` is therefore **not evidence against them** for the `P(resolve)` factor —
the screen is structurally blind to that ability.

This does not affect the current design, where `P(resolve)` is an empirical `(k,H,decile)` table (§5.2). It
matters if that table later shows conditional structure worth modelling: those features are the
natural candidate list, and they would need a new screen with an amplitude target, since
`feature_lab` has none. Recorded so nobody reads their FAIL as a verdict on amplitude.

---

## 9. Run artefacts and CLI

Mirrors `feature_lab`. `deal_lab/runs/<phase>_<symbol>_<hash>/results.json`:

```
data hashes from data.lock.json  ·  git commit  ·  seeds  ·  config
per-fold metrics  ·  verdict + reasons
intra-minute ambiguity fraction
effective n vs nominal n
number of cells scanned
```

```bash
dealcheck holdout --symbol EURUSD              # carve + lock the confirmation window (run first)
dealcheck label   --symbol EURUSD              # build first-touch tables
dealcheck phase0  --symbol EURUSD --mode full  # go / no-go
dealcheck ev      --symbol EURUSD --mode full  # EV gate over the 36 cells × 2 sides
dealcheck confirm --symbol EURUSD              # the pre-registered cell, once; refuses to re-run
```

`confirm` refuses to run unless a pre-registered cell is already recorded, and refuses to run twice
against the same hold-out — the discipline is enforced in code, not by intention (§7, test 18).

Config is YAML with `fast`/`full` tiers as in `feature_lab`. `fast` is indicative and
**never authoritative**; only `full` produces a verdict.

### Reported metrics

| Metric | What it shows |
|---|---|
| **`ΔLL = LL_reduced − LL_full`** (nats/sample, OOS) | **primary**: how much market state adds, with the intercept held identical on both sides (§5.4) |
| Brier score vs baseline | second proper rule, more robust to extreme probabilities |
| Reliability curve + ECE | calibration, on which EV correctness depends |
| Edge in pp by prediction decile | the tradeable quantity; average edge is useless, the selectivity curve is not |
| `E[PnL]` vs holding time, top decile | the front-loading test of §4.4 |
| Logistic ↔ CatBoost agreement | overfit detector per §5.3 |
| Monotonicity audit | a sign flip in `∂P(TP)/∂TP` means an incoherent surface |
| `P(resolve)` table calibration: train value vs realised, per cell | EV is a linear function of this table; a scale error here is a scale error in every EV (§5.2) |
| Table slope across deciles, for both tables | flat ⇒ the marginal form was adequate and objection #3 is void; steep ⇒ full cross-fitting is justified (§5.2) |
| Ambiguous (same-minute double touch) fraction, and its EV impact | the censoring rate, and what the adverse pricing costs (§3, §6.4) |
| Deals: raw opportunities / taken / suppressed by overlap / effective independent | makes the ≥30 criterion mean what it says (§6.4) |
| Realised power per cluster, beside each verdict | crypto can contradict but not confirm; this stops "crypto agreed" reading as corroboration (§6.1) |
| CI at three block lengths (`H_max`, 1 week, 1 month) | the widest gates; a result surviving only at the shortest is reported as such (§5.5) |
| Quote-side sensitivity: verdict under bid/ask reconstruction | mid-price labelling is a declared approximation (§3) |

All per fold and per symbol separately.

---

## 10. Order of work

```
0. Carve the confirmation hold-out, lock it   test 18            ← do this FIRST
1. Labelling engine + empirical tables        tests 1–4, 11–17
2. Instrument calibration on synthetic        tests 7, 8         ← GATE
3. Phase 0: directional model, 36 cells       tests 5, 6, 9, 10, 19  ← GATE (PASS/WARN/FAIL)
4. EV gate: 36 cells × 2 sides, costs 1× and 2×, cell+side frozen on train
5. Confirmation: the one pre-registered cell on the hold-out    ← ONE evaluation
6. Report
```

Step 0 comes first and is not a formality: carving the hold-out *after* looking at anything is the same
as not having one. Steps 2 and 3 are real gates, not checkpoints. On FAIL the work stops, the hold-out
is never opened, and the negative result is written up — which is a successful outcome for this
pipeline, not a failed one.

Step 5 runs at most once. If it contradicts step 4, the confirmation result is what gets published.

**Compute.** Labelling measured at ~4 s and ~4.6 MiB per symbol (both well under the original ~1–3 min / ~16 MB estimate: the int16 first-touch arrays are long runs of the NO_TOUCH sentinel and compress hard). Phase 0 ~380k rows × 7 features × 13 folds
× 2 model classes — minutes. All within a laptop.

---

## 11. Out of scope

- Nautilus strategy and tick-level backtest. Note that a PASS here is **necessary but not
  sufficient**: root README finding #2 records the two engines disagreeing radically (the same S04
  rules score Sharpe 1.77 on the bar engine and 0.56–0.95 on tick-level Nautilus), so nothing is
  believable until it survives a tick-level run.
- **Labelling against true bid/ask quotes.** The highest-value item here. Mid-price labelling with a
  time-of-day spread estimate is a declared approximation (§3), and quote-side reconstruction only
  bounds the error rather than removing it. Real quote data would make barrier executability exact.
- The asymmetric TP≠SL grid — deferred, with §4.4 giving the empirical condition that would justify
  it, and §4.3 noting that the finite-horizon `none` payoff is the part the symmetry argument does not
  cover.
- **Full cross-fitted conditional components** — separate models for `P(resolve | x, k, H)` and
  `E[return at H | none, x, k, H]`. Decile-conditioned tables come first (§5.2); the reported
  decile slope decides whether the models are justified. Note that adding them re-creates the
  selection surface §4.3 removed, so it needs its own pre-registration.
- **Feature selection re-run inside each outer training fold**, which is the fully clean answer to the
  prior-selection problem of §8.1. Infeasible against `feature_lab`'s full-mode gate at 13 folds; the
  confirmation hold-out is the affordable substitute.
- Position sizing, portfolio construction, cross-symbol correlation.
- Any live or paper trading.
