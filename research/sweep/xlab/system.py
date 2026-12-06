"""
xlab.system — a complete multi-rule, multi-instrument trading system.

Per instrument: combine all rules into ONE netted forecast -> vol target ->
no-trade buffer -> single position, traded once.  Across instruments: equal
risk per sector.  Then lever the whole book to a portfolio vol target using a
past-only vol estimate.  Cost charged on the FINAL position changes only.
"""
import sys, json
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
from xlab import core, signals, combo
from xlab.portfolio import SECTOR

def instrument_sleeve(sym, tf, period, rules, weights=None, target=0.15,
                      band=0.10, venue="retail", cap_lev=3.0):
    try:
        d = core.slice_period(core.load(sym, tf), period)
    except Exception:
        return None
    if len(d) < 700: return None
    bps = core.cost_bps(sym, venue)
    bt = combo.run_combo(d, rules, bps, target_vol=target, band=band,
                         cap_lev=cap_lev, weights=weights)
    return pd.DataFrame({"net": bt["net"], "gross": bt["gross"], "turn": bt["turnover"],
                         "pos": bt["pos"]}, index=d.index)

def build_system(universe, tf, period, rules, weights=None, target=0.15, band=0.10,
                 venue="retail", port_vol=None, lev_cap=4.0):
    sleeves = {}
    for s in universe:
        r = instrument_sleeve(s, tf, period, rules, weights, target, band, venue)
        if r is not None: sleeves[s] = r
    if len(sleeves) < 2: return None
    net = pd.DataFrame({k: v["net"] for k, v in sleeves.items()}).sort_index()
    gro = pd.DataFrame({k: v["gross"] for k, v in sleeves.items()}).sort_index()
    trn = pd.DataFrame({k: v["turn"] for k, v in sleeves.items()}).sort_index()
    live = net.notna()
    net, gro, trn = net.fillna(0.0), gro.fillna(0.0), trn.fillna(0.0)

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

    lev = pd.Series(1.0, index=pnet.index)
    if port_vol:
        rv = pnet.ewm(span=126, adjust=False).std().shift(1) * np.sqrt(ann)
        lev = (port_vol / rv.replace(0, np.nan)).clip(0, lev_cap).fillna(0.0)
        # only re-lever monthly to avoid manufacturing turnover
        lev = lev.resample("MS").first().reindex(pnet.index, method="ffill").fillna(0.0)
        pnet, pgro, ptrn = pnet * lev, pgro * lev, ptrn * lev
    return dict(net=pnet, gross=pgro, turn=ptrn, ann=ann, n_inst=net.shape[1],
                per_inst=net, lev=lev, weights=w)

def stats(P, label=""):
    net, ann = P["net"].values, P["ann"]
    yrs = len(net) / ann
    yr = P["net"].groupby(P["net"].index.year).sum()
    lo, hi = core.block_bootstrap_sharpe(net, ann, n_boot=800)
    return dict(label=label, sharpe=round(core.sharpe(net, ann), 3),
                sr_lo=round(lo, 3), sr_hi=round(hi, 3),
                sr_gross=round(core.sharpe(P["gross"].values, ann), 3),
                ret_yr=round(float(net.sum()) / yrs, 4),
                vol_yr=round(float(np.std(net, ddof=1) * np.sqrt(ann)), 4),
                maxdd=round(core.maxdd(net), 4),
                calmar=round((float(net.sum()) / yrs) / max(core.maxdd(net), 1e-9), 3),
                yr_hit=round(float((yr > 0).mean()), 3),
                pos_years=int((yr > 0).sum()), tot_years=int(len(yr)),
                turn_yr=round(float(P["turn"].sum()) / yrs, 1), years=round(yrs, 1))

TREND_RULES = [("donchian_b", {"n": 150}), ("donchian_b", {"n": 250}),
               ("donchian_b", {"n": 400}), ("donchian_b", {"n": 600}),
               ("ewmac", {"fast": 32, "slow": 128}), ("ewmac", {"fast": 64, "slow": 256}),
               ("ewmac", {"fast": 96, "slow": 384}),
               ("tsmom", {"n": 240}), ("tsmom", {"n": 480}), ("tsmom", {"n": 1200}),
               ("macross", {"fast": 50, "slow": 200}), ("macross", {"fast": 100, "slow": 400}),
               ("donchian", {"n": 400}), ("donchian", {"n": 600})]
