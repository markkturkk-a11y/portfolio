# Instructions for agents using deal_lab

You are being pointed at this package because someone wants to know whether a
trading edge is real. Your job is **not** to find one. Your job is to produce a
verdict that survives scrutiny, including a verdict of "no".

A FAIL written up honestly is a successful outcome here. A PASS obtained by
loosening a gate is worth less than the FAIL it replaced, because it spends the
credibility that makes the next PASS meaningful.

## The order is not negotiable

```python
st = Study(datasets, workdir="runs")
st.carve_holdout(months=12)     # 1. before anything is measured
st.correlation_structure()      # 2. how many independent instruments, really
st.calibrate()                  # 3. GATE
cells = st.phase0()             # 4. measure
st.controls()                   # 5. what survives drift and selection
st.verdict(cells)
```

**Carving the hold-out after looking at results is the same as not having one.**
`confirmation()` raises until a cell is pre-registered, and pre-registration
happens exactly once. Do not work around it.

**Never skip step 3.** Without the power curve a FAIL is indistinguishable from
a blind instrument, and without the per-cell null a nominal p-value can misfire
badly — measured at 17% false positives against a nominal 5%, and up to 50% in
some cells. Since 1.1 the code enforces it: `phase0()` raises
`CalibrationRequired`. `allow_uncalibrated=True` exists for exploration and
yields the verdict UNCALIBRATED — never report such a run as a result.

**Know your timestamps.** `ts` is the bar OPEN, with a timezone. Naive times
need `tz=`; close-stamped files need `stamp="close"`. Heed every `DataWarning`
from the alignment check: a one-bar shift between the frames is a leak.

## Rules that have teeth

**Re-calibrate whenever the target or the market changes.** Power is not a
property of the code. Moving from FX to equities shifted the detectable effect
by 4×; moving from a directional to an amplitude target invalidates the numbers
entirely.

**Never tune to pass.** If a threshold, family definition or control is changed
after seeing a result, that result is void. Record the change and re-run.

**Count independent directions, not tickers.** `correlation_structure()` gives
the effective number. Twenty names on one market measured 5.0. A verdict rule
counting tickers overstates evidence fourfold. (`verdict()` runs it if you did
not.)

**Calibrate on the market you study.** `calibrate()` uses sign-flipped copies of
the research data by default. When symbols differ in calendar or volatility,
use `per_symbol=True`; a warning tells you when the bar layouts differ.

**Hand controls to BOTH models.** A control that only the full model sees is a
feature, not a control. `phase0(controls=...)` does this correctly; if you add
your own, preserve the property.

**Interpret a negative `dLL` carefully.** It does not prove absence. With a
small true effect the full model loses to the baseline because variance
dominates — this was measured directly, at injected effects that genuinely
existed.

## Traps that have already caught someone

**A synthetic null must be geometric.** An arithmetic random walk drifts by
`sigma * sqrt(n)` and, at realistic bar counts, crosses zero — which silently
degenerates every price-ratio feature and produces a nonsense null. `power.py`
uses a geometric walk for this reason.

**For an AMPLITUDE target, iid volatility is NOT a null.** Barriers are
`k * ATR_t` with ATR a *trailing* estimate while resolution depends on
volatility going *forward*, so a wide ATR genuinely predicts non-resolution.
Only *constant* volatility is a true amplitude null.

**Conditioning on "resolved" is a collider.** The features partly forecast
amplitude, so selecting resolved rows selects on a feature-correlated event.
Use `controls="resolve_propensity"`. On real data this accounted for **51%** of
an apparent effect.

**A frozen baseline cannot follow a moving base rate**, and the feature model
gets credit for tracking it. Use `offset_mode="rolling"`. Worth another **28%**.

**Percentage shares of a negative total are meaningless.** "The best trade
supplied −41% of the result" is arithmetically valid and useless. Report the
level without those trades instead.

**Pretrained models leak through weights, not inputs.** A causality checker
validates the input window and will pass a foundation model that memorised your
test period. Split on the model's release date and compare halves.

## Reporting

State the verdict, the power context, and the caveats in the same breath:

> FAIL. No cell replicated across ≥3 effective directions. Power context: at
> k=1/H=8 this configuration detects an injected effect of 0.05 with 80% power;
> at k=2/H=24 it detects nothing up to 0.20, so a FAIL there means "nothing of
> detectable size **here**", not "nothing".

Never report a point estimate without its interval. Never report a maximum over
many trials without the selection threshold — `power.expected_max_sharpe(n, sd)`
gives the Sharpe that pure search would produce from `n` variants.

Never quote a percentage improvement computed against a negative or near-zero
base.

## When you find something

Do not announce it. Do this instead:

1. Run `controls()` and report what survives.
2. Check whether the effect is stronger where the instrument is *more*
   sensitive. A real effect must be. If it is concentrated where power is
   lowest, it is probably an artefact of that region.
3. Check that it is not a known effect wearing a disguise — session
   seasonality, market beta, a trend in the base rate.
4. Only then pre-register the cell and open the hold-out. Once.
