"""
xlab.combo — forecast combination + trade buffering.

The central idea this project never tested:
  * COMBINATION: average many standardised forecasts into ONE position, then
    trade that once.  Opposing signals net out internally and never pay spread.
    Turnover of the mean is far below the mean of turnovers.
  * BUFFERING (Carver): hold the position inside a no-trade band around target;
    only trade to the band edge.  Removes the high-frequency churn that carries
    almost no information but all of the cost.
Neither weakens the signal the way widening a stop does.
"""
import sys
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
from xlab import core, signals

def std_forecast(df, fn, params, min_periods=500):
    """standardise a raw forecast to mean-abs 1 using ONLY past data"""
    f = pd.Series(np.nan_to_num(np.asarray(fn(df, **params), float)), index=df.index)
    scale = f.abs().expanding(min_periods=min_periods).mean().shift(1)
    out = (f / scale.replace(0, np.nan)).clip(-2.5, 2.5)
    return out.fillna(0.0)

def combine(df, rules, weights=None):
    """rules: list of (name, params). Returns combined standardised forecast."""
    F = []
    for name, p in rules:
        v = signals.REGISTRY[name]
        F.append(std_forecast(df, v["fn"], p))
    M = pd.concat(F, axis=1)
    if weights is None:
        c = M.mean(axis=1)
    else:
        w = np.asarray(weights, float); w = w / np.abs(w).sum()
        c = (M * w).sum(axis=1)
    # diversification multiplier: restore scale lost to averaging (past-only)
    dm = c.abs().expanding(min_periods=500).mean().shift(1).replace(0, np.nan)
    return (c / dm).clip(-2.5, 2.5).fillna(0.0), M

def buffer_positions(target, band=0.10):
    """
    Carver no-trade buffer. band is a fraction of the average absolute target.
    Only trade when target leaves the band around the currently-held position.
    """
    t = np.asarray(target, float)
    scale = np.nanmean(np.abs(t)) if np.nanmean(np.abs(t)) > 0 else 1.0
    b = band * scale
    held = np.zeros_like(t)
    cur = 0.0
    for i in range(len(t)):
        if t[i] > cur + b:   cur = t[i] - b
        elif t[i] < cur - b: cur = t[i] + b
        held[i] = cur
    return held

def run_combo(df, rules, bps, target_vol=0.15, band=0.10, cap_lev=3.0, weights=None):
    f, M = combine(df, rules, weights)
    ann = core.bars_per_year(df.index)
    ret = df["close"].pct_change().fillna(0).values
    tgt = core.vol_target(f.values, ret, ann, target=target_vol, span=64, cap_lev=cap_lev)
    held = buffer_positions(tgt, band) if band > 0 else tgt
    bt = core.backtest(df, held, bps, ann=ann)
    bt["raw_target"] = tgt
    bt["per_rule"] = M
    return bt
