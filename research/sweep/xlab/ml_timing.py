"""
xlab.ml_timing — can a model predict WHEN the trend system works?

This is meta-labelling, but at bar/portfolio level: ~180,000 labelled samples
across 34 instruments and 22 years, versus the 7,646 trades that came out
insignificant in [[ml-metalabel-and-venue-lever]].

Target : forward h-day return OF THE TREND SLEEVE ITSELF (vol-normalised)
Use    : scale each instrument's sleeve exposure by the prediction
Control: (a) unscaled sleeve, (b) a no-ML breadth/vol-regime scaler
"""
import sys, json, time
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
from xlab import core, features as ft, combo, signals, system as sy
from xlab.portfolio import SECTOR

FULL = ("2005-01-01", "2026-12-31")

def sleeve_panel(symbols, rules, band=0.20, target=0.15, horizon=20):
    """per-instrument trend sleeve returns + features + meta target"""
    Xs, Ys, Ms, Rs = [], [], [], []
    for s in symbols:
        try: d = core.slice_period(core.load(s, "D1"), FULL)
        except Exception: continue
        if len(d) < 900: continue
        ann = core.bars_per_year(d.index)
        bt = combo.run_combo(d, rules, core.cost_bps(s), target_vol=target, band=band)
        sl = pd.Series(bt["net"], index=d.index)
        X = ft.make_features(d, s)
        X["fc_abs"]  = np.abs(bt["pos"])
        X["fc_sign"] = np.sign(bt["pos"])
        X["sleeve_r20"]  = sl.rolling(20).sum()
        X["sleeve_r60"]  = sl.rolling(60).sum()
        X["sleeve_r250"] = sl.rolling(250).sum()
        X["sleeve_dd"]   = (sl.cumsum() - sl.cumsum().cummax())
        v = sl.rolling(60).std().replace(0, np.nan)
        y = (sl.shift(-horizon).rolling(horizon).sum().shift(-0) / (v * np.sqrt(horizon))).clip(-6, 6)
        fwd = sl[::-1].rolling(horizon).sum()[::-1].shift(-1)
        y = (fwd / (v * np.sqrt(horizon))).clip(-6, 6)
        Xs.append(X); Ys.append(y.rename("y"))
        Ms.append(pd.DataFrame({"symbol": s, "ts": d.index}, index=d.index))
        Rs.append(pd.DataFrame({"symbol": s, "ts": d.index, "net": sl.values,
                                "gross": bt["gross"], "turn": bt["turnover"],
                                "pos": bt["pos"]}, index=d.index))
    X = pd.concat(Xs).reset_index(drop=True); Y = pd.concat(Ys).reset_index(drop=True)
    M = pd.concat(Ms).reset_index(drop=True); R = pd.concat(Rs).reset_index(drop=True)
    for c in ["mom60", "mom250", "vol_rank"]:
        X[f"xs_{c}"] = X.groupby(M["ts"])[c].rank(pct=True) - 0.5
    X["xs_breadth"] = X.groupby(M["ts"])["mom60"].transform(lambda z: np.sign(z).mean())
    X["xs_sleeve"]  = X.groupby(M["ts"])["sleeve_r60"].transform("mean")
    return X, Y, M, R

FEATS = ["mom20","mom60","mom250","mom_acc","vol_ratio_s","vol_ratio_l","vol_rank",
         "rngpos60","rngpos250","dist_ma200","skew60","dd60","fc_abs",
         "sleeve_r20","sleeve_r60","sleeve_r250","sleeve_dd",
         "xs_mom60","xs_mom250","xs_vol_rank","xs_breadth","xs_sleeve"]

def wf_timing(X, Y, M, kind="catboost", horizon=20, start=2010, end=2026):
    from xlab.ml2 import fitp
    feats = [f for f in FEATS if f in X.columns]
    ts = pd.to_datetime(M["ts"]); preds = pd.Series(np.nan, index=X.index); imps=[]
    for yr in range(start, end + 1):
        te = ts.dt.year == yr
        tr = ts < pd.Timestamp(f"{yr}-01-01") - pd.Timedelta(days=horizon * 3)
        ok_tr = tr & Y.notna() & X[feats].notna().all(axis=1)
        ok_te = te & X[feats].notna().all(axis=1)
        if ok_tr.sum() < 4000 or ok_te.sum() < 50: continue
        p, m = fitp(kind, X.loc[ok_tr, feats].values, Y.loc[ok_tr].values, X.loc[ok_te, feats].values)
        preds.loc[ok_te[ok_te].index] = p
        if hasattr(m, "feature_importances_"): imps.append(pd.Series(m.feature_importances_, index=feats))
    imp = pd.concat(imps,axis=1).mean(axis=1).sort_values(ascending=False) if imps else None
    return preds, imp

def scaled_portfolio(R, scaler, port_vol=0.15):
    """R has per-row net/turn; scaler is a per-row multiplier on exposure"""
    R = R.copy(); R["sc"] = scaler
    net = R.pivot_table(index="ts", columns="symbol", values="net", aggfunc="first")
    trn = R.pivot_table(index="ts", columns="symbol", values="turn", aggfunc="first")
    sc  = R.pivot_table(index="ts", columns="symbol", values="sc", aggfunc="first").reindex_like(net)
    sc  = sc.fillna(1.0)
    live = net.notna(); net = net.fillna(0)*sc; trn = trn.fillna(0)*sc
    sec = pd.Series({c: SECTOR.get(c,"other") for c in net.columns})
    w = pd.DataFrame(0.0, index=net.index, columns=net.columns)
    for s in sec.unique():
        cols = sec[sec==s].index; cnt = live[cols].sum(axis=1).replace(0,np.nan)
        w.loc[:,cols] = live[cols].div(cnt,axis=0).fillna(0.0).values
    nsec = live.T.groupby(sec).any().T.sum(axis=1).replace(0,np.nan)
    w = w.div(nsec,axis=0).fillna(0.0)
    pnet = (net*w).sum(axis=1); ptrn = (trn*w).sum(axis=1)
    ann = core.bars_per_year(pnet.index)
    rv = pnet.ewm(span=126,adjust=False).std().shift(1)*np.sqrt(ann)
    lev = (port_vol/rv.replace(0,np.nan)).clip(0,4.0).fillna(0.0)
    lev = lev.resample("MS").first().reindex(pnet.index,method="ffill").fillna(0.0)
    pnet, ptrn = pnet*lev, ptrn*lev
    return dict(net=pnet, gross=pnet, turn=ptrn, ann=ann, n_inst=net.shape[1])

if __name__ == "__main__":
    kind = sys.argv[1] if len(sys.argv)>1 else "catboost"
    hz   = int(sys.argv[2]) if len(sys.argv)>2 else 20
    t0=time.time()
    X,Y,M,R = sleeve_panel(core.d1_symbols(), sy.TREND_RULES, horizon=hz)
    p,imp = wf_timing(X,Y,M,kind=kind,horizon=hz)
    d = pd.DataFrame({"p":p,"y":Y,"ts":pd.to_datetime(M["ts"])}).dropna()
    ic = d[["p","y"]].corr(method="spearman").iloc[0,1]
    by = d.groupby(d.ts.dt.year).apply(lambda g: g[["p","y"]].corr(method="spearman").iloc[0,1])
    print(f"[timing {kind} h{hz}] {time.time()-t0:.0f}s  IC={ic:+.4f}  yrs+ {(by>0).sum()}/{len(by)}  n={len(d)}")
    if imp is not None: print("  top:", ", ".join(f"{k}={v:.1f}" for k,v in imp.head(10).items()))
    out = pd.DataFrame({"pred":p,"ts":M["ts"],"symbol":M["symbol"]})
    out.to_csv(f"{core.OUT}/mltiming_{kind}_h{hz}.csv", index=False)
    R.to_csv(f"{core.OUT}/trend_sleeves.csv", index=False)
