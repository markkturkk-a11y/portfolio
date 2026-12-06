"""
xlab.portfolio — combine one rule across a whole universe with equal risk per
sector.  This is the honest unit of analysis: ONE test per (signal, params)
instead of one per (signal, params, instrument), so selection bias collapses
and cross-instrument replication becomes the evidence.
"""
import sys, os, json
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
from xlab import core, signals

SECTOR = {
    # FX
    "EURUSD":"fx","GBPUSD":"fx","USDJPY":"fx","AUDUSD":"fx","NZDUSD":"fx","USDCAD":"fx",
    "USDCHF":"fx","EURJPY":"fx","EURGBP":"fx","EURAUD":"fx","EURCHF":"fx","GBPJPY":"fx",
    "GBPAUD":"fx","AUDJPY":"fx","CADJPY":"fx","NZDJPY":"fx",
    # equity
    "SPX":"eq","NDX":"eq","DJI":"eq","DAX":"eq","FTSE":"eq","CAC":"eq","IBEX":"eq",
    "ASX":"eq","NIKKEI":"eq","HSI":"eq",
    # commodity
    "WTI":"cmd","BRENT":"cmd","NATGAS":"cmd","COPPER":"cmd","XAUUSD":"cmd","XAGUSD":"cmd",
    # bonds
    "BUND":"bond","USTBOND":"bond",
}

def instrument_returns(sym, tf, period, fn, params, target=0.15, venue="retail",
                       cap_lev=3.0, cost_on=True):
    """net bar returns of one vol-targeted instrument sleeve, reindexed later"""
    try:
        d = core.slice_period(core.load(sym, tf), period)
    except Exception:
        return None
    if len(d) < 400: return None
    raw = np.nan_to_num(np.asarray(fn(d, **params), float))
    if np.all(raw == 0): return None
    ann = core.bars_per_year(d.index)
    ret = d["close"].pct_change().fillna(0).values
    pos = core.vol_target(raw, ret, ann, target=target, span=64, cap_lev=cap_lev)
    bps = core.cost_bps(sym, venue) if cost_on else 0.0
    bt = core.backtest(d, pos, bps, ann=ann)
    return pd.DataFrame({"net": bt["net"], "gross": bt["gross"], "turn": bt["turnover"]},
                        index=d.index)

def build(universe, period, fn, params, tf="D1", target=0.15, venue="retail",
          weighting="sector", cost_on=True):
    sleeves = {}
    for sym in universe:
        r = instrument_returns(sym, tf, period, fn, params, target, venue, cost_on=cost_on)
        if r is not None: sleeves[sym] = r
    if len(sleeves) < 2: return None
    net   = pd.DataFrame({k: v["net"]   for k, v in sleeves.items()}).sort_index()
    gross = pd.DataFrame({k: v["gross"] for k, v in sleeves.items()}).sort_index()
    turn  = pd.DataFrame({k: v["turn"]  for k, v in sleeves.items()}).sort_index()
    live = net.notna()
    net, gross, turn = net.fillna(0.0), gross.fillna(0.0), turn.fillna(0.0)

    if weighting == "sector":
        sec = pd.Series({c: SECTOR.get(c, "other") for c in net.columns})
        w = pd.DataFrame(0.0, index=net.index, columns=net.columns)
        for s in sec.unique():
            cols = sec[sec == s].index
            cnt = live[cols].sum(axis=1).replace(0, np.nan)
            w.loc[:, cols] = live[cols].div(cnt, axis=0).fillna(0.0).values
        nsec = live.groupby(sec, axis=1).any().sum(axis=1).replace(0, np.nan)
        w = w.div(nsec, axis=0).fillna(0.0)
    else:
        cnt = live.sum(axis=1).replace(0, np.nan)
        w = live.div(cnt, axis=0).fillna(0.0)

    pnet   = (net * w).sum(axis=1)
    pgross = (gross * w).sum(axis=1)
    pturn  = (turn * w).sum(axis=1)
    ann = core.bars_per_year(pnet.index)
    return dict(net=pnet, gross=pgross, turn=pturn, ann=ann, n_inst=net.shape[1],
                per_inst_net=net, weights=w)

def summarize_port(P, label=""):
    net, ann = P["net"].values, P["ann"]
    yrs = len(net) / ann
    yr = P["net"].groupby(P["net"].index.year).sum()
    d = dict(label=label, sharpe=round(core.sharpe(net, ann), 3),
             sharpe_gross=round(core.sharpe(P["gross"].values, ann), 3),
             ret_yr=round(float(net.sum()) / yrs, 4),
             vol_yr=round(float(np.std(net, ddof=1) * np.sqrt(ann)), 4),
             maxdd=round(core.maxdd(net), 4),
             years=round(yrs, 1), n_inst=P["n_inst"],
             yr_hit=round(float((yr > 0).mean()), 3), pos_years=int((yr > 0).sum()),
             tot_years=int(len(yr)), turn_yr=round(float(P["turn"].sum()) / yrs, 1))
    d["calmar"] = round(d["ret_yr"] / d["maxdd"], 3) if d["maxdd"] > 0 else 0.0
    lo, hi = core.block_bootstrap_sharpe(net, ann, n_boot=600)
    d["sr_lo"], d["sr_hi"] = round(lo, 3), round(hi, 3)
    return d

# --------------------------------------------------------------- benchmarks
def benchmark(period, weights=(("SPX", 0.6), ("XAUUSD", 0.4))):
    frames = {}
    for sym, w in weights:
        d = core.slice_period(core.load(sym, "D1"), period)
        frames[sym] = d["close"].pct_change().fillna(0.0) * w
    r = pd.DataFrame(frames).dropna().sum(axis=1)
    ann = core.bars_per_year(r.index)
    yrs = len(r) / ann
    return dict(label="60/40 SPX-gold", sharpe=round(core.sharpe(r.values, ann), 3),
                ret_yr=round(float(r.sum()) / yrs, 4),
                maxdd=round(core.maxdd(r.values), 4), years=round(yrs, 1),
                series=r, ann=ann)
