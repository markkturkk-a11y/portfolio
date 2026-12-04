"""
xlab.riskmanage — instead of trying to BEAT the passive portfolio, improve it.

The passive 60/40 benchmark is naive: fixed weights, no risk management. Three
well-established, non-datamined overlays, each tested with cost:
  1. vol targeting        - scale exposure by trailing realised vol
  2. ML-vol targeting     - scale by the CatBoost vol forecast (IC +0.115, t=21.5)
  3. trend de-risking     - cut exposure when the asset's own long trend is down
All are causal, monthly-rebalanced (to keep turnover and cost honest), and
leverage-capped.
"""
import sys
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
from xlab import core

ASSETS = (("SPX", 0.6), ("XAUUSD", 0.4))
COSTB  = {"SPX": 1.0, "XAUUSD": 2.0, "NDX": 1.0, "USTBOND": 0.5, "DAX": 1.5}

def asset_frame(period, assets=ASSETS):
    px, rets = {}, {}
    for s, w in assets:
        d = core.slice_period(core.load(s, "D1"), period)
        px[s] = d["close"]; rets[s] = d["close"].pct_change()
    R = pd.DataFrame(rets).dropna()
    P = pd.DataFrame(px).reindex(R.index)
    return R, P

def apply_scaler(R, weights, scaler, costs, rebal="MS"):
    """scaler: DataFrame of per-asset exposure multipliers (causal). Monthly rebal."""
    W = pd.DataFrame({s: w for s, w in weights}, index=R.index) * scaler
    W = W.resample(rebal).first().reindex(R.index, method="ffill").fillna(0.0)
    gross = (W.shift(1).fillna(0.0) * R).sum(axis=1)
    dW = W.diff().abs().fillna(W.abs())
    cost = sum(dW[s] * costs.get(s, 2.0) / 1e4 for s in W.columns)
    return gross - cost, W

def realised_vol_scaler(R, target=0.10, span=60, cap=2.0):
    v = R.ewm(span=span, adjust=False).std().shift(1) * np.sqrt(252)
    return (target / v.replace(0, np.nan)).clip(0, cap).fillna(1.0)

def ml_vol_scaler(R, pred_path, target=0.10, cap=2.0, smooth=10):
    p = pd.read_csv(pred_path, parse_dates=["ts"])
    out = {}
    for s in R.columns:
        g = p[p.symbol == s].set_index("ts")["pred"].sort_index()
        if len(g) < 300:
            out[s] = pd.Series(1.0, index=R.index); continue
        g = g.ewm(span=smooth, adjust=False).mean().reindex(R.index).ffill()
        # prediction is |vol-normalised fwd return|; convert to a vol proxy and rescale
        base = R[s].ewm(span=60, adjust=False).std().shift(1) * np.sqrt(252)
        rel = (g / g.expanding(min_periods=250).mean().shift(1)).clip(0.4, 2.5)
        vhat = (base * rel).replace(0, np.nan)
        out[s] = (target / vhat).clip(0, cap).fillna(1.0)
    return pd.DataFrame(out).reindex(R.index).fillna(1.0)

def trend_scaler(R, P, n=200, floor=0.0):
    on = (P > P.rolling(n).mean()).astype(float).shift(1)
    return (floor + (1 - floor) * on).fillna(1.0)

def stats(x, ann=252.0, label=""):
    yrs = len(x) / ann
    yr = x.groupby(x.index.year).sum()
    lo, hi = core.block_bootstrap_sharpe(x.values, ann, n_boot=800)
    return dict(label=label, sharpe=round(core.sharpe(x.values, ann), 3),
                lo=round(lo, 3), hi=round(hi, 3),
                ret=round(float(x.sum()) / yrs, 4),
                vol=round(float(x.std() * np.sqrt(ann)), 4),
                dd=round(core.maxdd(x.values), 4),
                calmar=round((float(x.sum()) / yrs) / max(core.maxdd(x.values), 1e-9), 2),
                yrs_pos=int((yr > 0).sum()), yrs=int(len(yr)))
