# Dealing Range engine

A "dealing range" is a discretionary trading idea: the price range a market is trading in, bounded by its last
swing high and swing low, that traders redraw by eye when the market breaks out of it. This folder turns that
idea into a deterministic algorithm, so that it can be tested like any other feature.

[Back to the main page](../README.md)

## How it works

- `drlib/dr_structure.py` and `drlib/dr_entry.py` build a state machine over fractal swing points and three-candle
  imbalances (fair-value gaps), using highs and lows only. Every new range starts from an event: a **market
  shift**, which continues the current direction, or a **flip**, which reverses it.
- `drfast.py` is the causal version used by the benchmark. For each bar it reports only what was known at the
  close of that bar: the direction of the live range and the event, if any, that happened on that bar.

The trading rules behind the idea were described by my older brother, a trader. I turned them into this algorithm
and tested it. The entry rules built on these ranges (where the order goes, its stop and its target) stay
private: `dr_entry.py` keeps the name it had in the research repository, but here it holds only the structure
engine.

## What testing found

- Three look-ahead leaks in my own code: a direction "painted" back from the anchor bar of a range, a filter that
  dropped a range when the next event came within two bars, and a displacement flag that accepted an imbalance
  confirmed two bars after the event. `drfast.py` avoids the first two, and its docstring records them (the helper
  that painted the direction belonged to the entry rules and is not published). The benchmark scored the third
  twice, with that flag and with a causal one ([deviation D4](../bench/DEVIATIONS.md)).
- A fourth leak is not fixed: equal highs and lows are grouped over the whole sample (`_equal_level_groups` in
  `dr_structure.py`, used by `compute_reversal_levels()` and `liquidity_context()`). The benchmark calls neither
  function.
- In the pre-registered benchmark, the engine's own Dealing Range features showed no detectable information about
  direction: every one failed Feature Lab's test on every asset and horizon. The test cannot reliably see effects
  below about IC 0.03 to 0.04.
- During development, flips with displacement looked about four times as often "true" as flips without it
  (20.5% against 5.1%, [deviation R11](../bench/DEVIATIONS.md)). Most of that was look-ahead: on SPY the leaky
  flag gave ×5.18 and the causal one ×1.49, below the pre-registered ×2. On Japan, Germany and the UK the causal
  ratios were ×1.07 to ×1.48.

Details: [`bench/RUN.md`](../bench/RUN.md) (H2, H3), [`bench/RUN2.md`](../bench/RUN2.md),
[`h3.csv`](../bench/results/run1/run_dr_struct/h3.csv).
