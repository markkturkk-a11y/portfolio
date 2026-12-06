# Look-ahead and overfitting checklist

Seven error classes that show up repeatedly in trading code: live bots, backtests, labelling for machine
learning, feature engineering, and "what happened after the signal" research. Each section gives the pattern,
why it is wrong, the correct form, and how to check it. The scanner (`python -m leakcheck`) finds candidate
lines for these; a person or agent still has to judge each one.

Working order:

1. Run the scanner over the code: `python -m leakcheck <path>`. It only finds suspicious places; the decision is yours.
2. Go through this checklist over the code you write or review, not only over the scanner's findings.
3. For any new signal or feature calculation, add a truncation test (section 8).
4. In your report, list which items were checked and what was found. Do not call a backtest result
   reliable without this check.

---

## 1. Decisions on a bar that is not closed yet

**Pattern:** `copy_rates_from_pos(sym, tf, 0, n)` followed by `df.iloc[-1]`. The last bar is still forming.
In a backtest the same rules run on closed bars, so live and backtest are different strategies.

**Correct:**

```python
rates = mt5.copy_rates_from_pos(sym, tf, 1, n)   # start=1: skip the current, unfinished bar
# or drop the last bar if it has not closed yet
if df.index[-1] + tf_delta > server_now:
    df = df.iloc[:-1]
# act only once per newly closed bar
if df.index[-1] == last_processed:
    return
last_processed = df.index[-1]
```

**Check:** the live logic is called with the same bars as the backtest; on historical data the live
function's signal equals the backtest's signal.

## 2. Pauses counted in loop iterations instead of bars

**Pattern:** `pause -= 1` inside `while True: ...; time.sleep(60)`. On M5 or H1 a "3-bar pause" becomes
3 minutes. Restarts and lags change it again.

**Correct:** store a time, not an iteration counter.

```python
pause_until = bar_time + n_bars * tf_delta
if closed_bar_time < pause_until:
    return
```

Alternatively, decrement the counter only when a new closed bar appears.

## 3. Broker server time treated as UTC

**Pattern:** `pd.to_datetime(rates["time"], unit="s", utc=True)`. MetaTrader 5 returns the broker's server
time (often UTC+2 or UTC+3 with daylight-saving changes), not UTC. Session windows shift by hours, and a
"signal is no older than X" filter lets stale signals through.

**Correct:**

```python
t = pd.to_datetime(rates["time"], unit="s")                 # naive server time
offset_h = round((mt5.symbol_info_tick(sym).time - time.time()) / 3600)
t_utc = (t - pd.Timedelta(hours=offset_h)).dt.tz_localize("UTC")
```

Compare freshness with the time of the last tick (`symbol_info_tick().time`), not with the local wall clock
(`datetime.utcnow()`). For history, the offset changes with the broker's daylight-saving dates; take it from
the broker's table, not a constant. For exchange data, state the time zone of the source explicitly and do
not mix it with UTC.

## 4. Higher timeframe used before it closes

**Pattern:** `resample("1h")` plus `merge` / `merge_asof` / `ffill` on 1-minute data without a shift. The H1
bar labelled 10:00 has its high, low and close known only at 11:00, but it is visible on the M1 row at 10:01.
The same happens with ranges or swings whose boundaries are drawn from the start of the range rather than from
the moment they were confirmed.

**Correct:** label the higher-timeframe bar with its closing time.

```python
htf = df.resample("1h", label="left", closed="left").agg(AGG)
htf.index = htf.index + pd.Timedelta("1h")          # available from the close onwards
m1 = pd.merge_asof(m1, htf, left_index=True, right_index=True, direction="backward")
```

A swing, level or range gets the time of its **confirmation** (the bar on which the confirming condition was
first true), and may be used only from that bar on.

Note: a forward fill of a value that was already known at each row is causal and fine. The problem is a
forward fill or join that carries a value from a period that had not finished yet.

## 5. Hold-out used for selection

**Pattern:** a threshold, model, ensemble member or parameter is chosen by its result on the test set; the
hold-out has been looked at several times; the multiple-testing correction (for example Benjamini-Hochberg)
is applied only within one run, although many runs were made.

**Correct:**

- Fix the hold-out start date in the config in advance, and assert it in every research script
  (`assert data.index.max() < HOLDOUT_START`).
- Make all choices by cross-validation or walk-forward inside the research period only.
- Run the hold-out once, for the final candidate. Record the result as it is, even if it is bad. After that
  the period is no longer a hold-out.
- Keep a log of every configuration tried. Compute the multiplicity correction over the whole family of
  trials, not over the last run.
- Once a hold-out has been used for a decision, mark it as spent in the project notes.

## 6. Take-profit on the entry bar, or optimistic order of stop and target

**Pattern:** entry at the close of the signal bar, but the stop and target check starts on that same bar (its
high and low happened before the entry). If one bar touches both the stop and the target, the target is credited.
The same error appears in machine-learning labels (triple-barrier labelling).

**Correct:**

- Entry price: the close of the signal bar or the open of the next bar. Exits are checked from the **next** bar on.
- If both barriers are touched on one bar, count the stop (or resolve the order with a lower timeframe or
  ticks). In labelling, mark such rows as ambiguous and exclude them.
- Run strategy backtests in an event-driven backtester (for example NautilusTrader); use pandas for analysis.

## 7. Sample selected by execution or outcome

**Pattern:** "what happened after the signal", training, or statistics computed only on trades that were
filled (a limit order that got executed, a filter that let the trade through). Filling depends on the future
price path: a buy limit fills more often when the price moves against you.

**Correct:** take all signals, including the unfilled and rejected ones. For unfilled signals, compute a
counterfactual outcome. Compare the distributions of filled and unfilled signals. The "was filled" flag must
not be used as a feature or as a sample filter without an explicit caveat.

## 8. Universal truncation test (required for new signals and features)

A result computed at time t must not change when data after t is removed.

```python
full = compute(df)
for cut in rng.choice(np.arange(warmup, len(df)), 20, replace=False):
    part = compute(df.iloc[:cut + 1])
    pd.testing.assert_frame_equal(part.iloc[-50:], full.iloc[cut - 49:cut + 1])
```

This catches sections 1 and 4, and any `shift(-k)`, `center=True`, normalisation over the whole sample,
or `bfill`.

---

## Report checklist

- [ ] Decisions use only closed bars (live and backtest identically)
- [ ] Pauses and cooldowns are measured in bars or in time, not in loop iterations
- [ ] The time zone of the data is stated and converted (broker server time is not UTC)
- [ ] Higher timeframes and levels are available only from their close or confirmation time
- [ ] The hold-out took no part in selection; the number of attempts is accounted for
- [ ] Exits are checked from the next bar; a stop-and-target conflict on one bar counts as a stop
- [ ] The sample is not selected by execution or by outcome
- [ ] The truncation test passes
