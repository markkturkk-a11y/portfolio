"""
xlab.ml_eval — turn walk-forward ML predictions into a traded portfolio and
score it exactly like a rule-based system (cost on, buffered, sector risk).
Also tests ML *combined with* trend, since the interesting question is whether
the model adds anything the rules do not already have.
"""
import sys, json, glob, os
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
from xlab import core, system as sy, combo, signals
from xlab.portfolio import SECTOR

def pred_forecasts(path, smooth=0):
    p = pd.read_csv(path, parse_dates=["ts"])
    out = {}
    for sym, g in p.groupby("symbol"):
        s = g.set_index("ts")["pred"].sort_index().dropna()
        if len(s) < 500: continue
        if smooth and smooth > 1:
            s = s.ewm(span=smooth, adjust=False).mean()
        sc = s.abs().expanding(min_periods=250).mean().shift(1).replace(0, np.nan)
        out[sym] = (s / sc).clip(-2.5, 2.5).fillna(0.0)
    return out

def ml_sleeve(sym, fc, period, band=0.15, target=0.15, venue="retail", extra_rules=None,
              w_ml=1.0):
    d = core.slice_period(core.load(sym, "D1"), period)
    f = fc.reindex(d.index).fillna(0.0)
    if extra_rules:
        parts = [combo.std_forecast(d, signals.REGISTRY[n]["fn"], p) for n, p in extra_rules]
        rule_f = pd.concat(parts, axis=1).mean(axis=1)
        dm = rule_f.abs().expanding(min_periods=500).mean().shift(1).replace(0, np.nan)
        rule_f = (rule_f / dm).clip(-2.5, 2.5).fillna(0.0)
        f = (w_ml * f + (1 - w_ml) * rule_f)
        dm2 = f.abs().expanding(min_periods=250).mean().shift(1).replace(0, np.nan)
        f = (f / dm2).clip(-2.5, 2.5).fillna(0.0)
    ann = core.bars_per_year(d.index)
    ret = d["close"].pct_change().fillna(0).values
    tgt = core.vol_target(f.values, ret, ann, target=target, span=64, cap_lev=3.0)
    held = combo.buffer_positions(tgt, band)
    bt = core.backtest(d, held, core.cost_bps(sym, venue), ann=ann)
    return pd.DataFrame({"net": bt["net"], "gross": bt["gross"], "turn": bt["turnover"]}, index=d.index)

def ml_portfolio(path, period, band=0.15, extra_rules=None, w_ml=1.0, port_vol=0.15, smooth=0):
    fcs = pred_forecasts(path, smooth=smooth)
    sleeves = {}
    for sym, fc in fcs.items():
        try: sleeves[sym] = ml_sleeve(sym, fc, period, band=band, extra_rules=extra_rules, w_ml=w_ml)
        except Exception: pass
    if len(sleeves) < 2: return None
    net = pd.DataFrame({k: v["net"] for k, v in sleeves.items()}).sort_index()
    gro = pd.DataFrame({k: v["gross"] for k, v in sleeves.items()}).sort_index()
    trn = pd.DataFrame({k: v["turn"] for k, v in sleeves.items()}).sort_index()
    live = net.notna(); net, gro, trn = net.fillna(0), gro.fillna(0), trn.fillna(0)
    sec = pd.Series({c: SECTOR.get(c, "other") for c in net.columns})
    w = pd.DataFrame(0.0, index=net.index, columns=net.columns)
    for s in sec.unique():
        cols = sec[sec == s].index
        cnt = live[cols].sum(axis=1).replace(0, np.nan)
        w.loc[:, cols] = live[cols].div(cnt, axis=0).fillna(0.0).values
    nsec = live.T.groupby(sec).any().T.sum(axis=1).replace(0, np.nan)
    w = w.div(nsec, axis=0).fillna(0.0)
    pnet = (net * w).sum(axis=1); pgro = (gro * w).sum(axis=1); ptrn = (trn * w).sum(axis=1)
    ann = core.bars_per_year(pnet.index)
    if port_vol:
        rv = pnet.ewm(span=126, adjust=False).std().shift(1) * np.sqrt(ann)
        lev = (port_vol / rv.replace(0, np.nan)).clip(0, 4.0).fillna(0.0)
        lev = lev.resample("MS").first().reindex(pnet.index, method="ffill").fillna(0.0)
        pnet, pgro, ptrn = pnet * lev, pgro * lev, ptrn * lev
    return dict(net=pnet, gross=pgro, turn=ptrn, ann=ann, n_inst=net.shape[1])
