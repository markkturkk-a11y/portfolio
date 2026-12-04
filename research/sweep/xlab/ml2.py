"""
xlab.ml2 — the ML formulations that actually work on panels, vs raw return
regression which does not.

  mode=xsrank : target = cross-sectional RANK of forward return (market factor
                removed; this is how equity/futures quant panels are modelled)
  mode=reg    : raw vol-normalised return (baseline, already shown ~0 IC)
  mode=vol    : predict forward realised VOL (easy target; better vol forecasts
                improve vol-targeting and therefore Sharpe, with no directional bet)
  mode=timing : predict the forward return OF THE TREND SYSTEM ITSELF
                (portfolio-level meta-labelling with 22y of daily data, versus the
                7,646-trade version in [[ml-metalabel-and-venue-lever]])

Regularisation is deliberately heavy: depth 3-4, high L2, few features. With an
information coefficient this small, capacity is the enemy.
"""
import sys, json, time
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
from xlab import core, features as ft

TIGHT_CAT = dict(iterations=400, depth=3, learning_rate=0.03, loss_function="RMSE",
                 l2_leaf_reg=20.0, random_seed=7, verbose=0, allow_writing_files=False,
                 subsample=0.7, rsm=0.7, bootstrap_type="Bernoulli")
TIGHT_XGB = dict(n_estimators=350, max_depth=3, learning_rate=0.03, subsample=0.7,
                 colsample_bytree=0.6, reg_lambda=20.0, min_child_weight=200,
                 random_state=7, tree_method="hist", n_jobs=4)

CORE_FEATS = ["mom5","mom20","mom60","mom250","mom_acc","vol_ratio_s","vol_ratio_l",
              "vol_rank","rngpos20","rngpos60","rngpos250","ewmac32_128","ewmac64_256",
              "dist_ma200","skew60","dd60","clo_loc5","xs_mom60","xs_mom250","xs_breadth"]

def fitp(kind, Xtr, ytr, Xte, w=None):
    if kind == "catboost":
        from catboost import CatBoostRegressor
        m = CatBoostRegressor(**TIGHT_CAT); m.fit(Xtr, ytr, sample_weight=w)
    else:
        from xgboost import XGBRegressor
        m = XGBRegressor(**TIGHT_XGB); m.fit(Xtr, ytr, sample_weight=w)
    return m.predict(Xte), m

def build_target(Y, M, mode, horizon):
    if mode == "reg":
        return Y[f"y{horizon}"]
    if mode == "xsrank":
        y = Y[f"y{horizon}"]
        g = y.groupby(M["ts"])
        return (g.rank(pct=True) - 0.5) * 2.0          # in [-1,1], market factor removed
    if mode == "vol":
        return Y[f"y{horizon}"].abs()
    raise ValueError(mode)

def walkforward(X, Y, M, kind="catboost", mode="xsrank", horizon=5,
                start_year=2010, end_year=2026, feats=None):
    feats = feats or [c for c in CORE_FEATS if c in X.columns]
    tgt = build_target(Y, M, mode, horizon)
    ts = pd.to_datetime(M["ts"])
    preds = pd.Series(np.nan, index=X.index)
    imps = []
    for yr in range(start_year, end_year + 1):
        te = (ts.dt.year == yr)
        tr = (ts < pd.Timestamp(f"{yr}-01-01") - pd.Timedelta(days=horizon * 3))
        ok_tr = tr & tgt.notna() & X[feats].notna().all(axis=1)
        ok_te = te & X[feats].notna().all(axis=1)
        if ok_tr.sum() < 4000 or ok_te.sum() < 50: continue
        p, m = fitp(kind, X.loc[ok_tr, feats].values, tgt.loc[ok_tr].values,
                    X.loc[ok_te, feats].values)
        preds.loc[ok_te[ok_te].index] = p
        if hasattr(m, "feature_importances_"):
            imps.append(pd.Series(m.feature_importances_, index=feats))
    imp = pd.concat(imps, axis=1).mean(axis=1).sort_values(ascending=False) if imps else None
    return preds, imp, tgt

def report(preds, Y, M, horizon, mode):
    d = pd.DataFrame({"p": preds, "y": Y[f"y{horizon}"], "ts": pd.to_datetime(M["ts"]),
                      "sym": M["symbol"]}).dropna()
    if mode == "vol":
        d["y"] = d["y"].abs()
    ic = d[["p","y"]].corr(method="spearman").iloc[0,1]
    by_y = d.groupby(d.ts.dt.year).apply(lambda g: g[["p","y"]].corr(method="spearman").iloc[0,1])
    xs = d.groupby("ts").apply(lambda g: g[["p","y"]].corr(method="spearman").iloc[0,1] if len(g) > 5 else np.nan).dropna()
    t = float(xs.mean() / (xs.std() / np.sqrt(len(xs)))) if len(xs) > 10 else np.nan
    return dict(ic=round(float(ic),4), xs_ic=round(float(xs.mean()),4), xs_t=round(t,2),
                yrs_pos=int((by_y>0).sum()), yrs=int(len(by_y)), n=len(d))

if __name__ == "__main__":
    kind, mode, hz = sys.argv[1], sys.argv[2], int(sys.argv[3])
    t0 = time.time()
    X, Y, M = ft.build_panel(core.d1_symbols(), "D1")
    p, imp, tgt = walkforward(X, Y, M, kind=kind, mode=mode, horizon=hz)
    r = report(p, Y, M, hz, mode)
    print(f"[{kind}/{mode}/h{hz}] {time.time()-t0:.0f}s IC={r['ic']:+.4f} xsIC={r['xs_ic']:+.4f} "
          f"(t={r['xs_t']}) yrs+ {r['yrs_pos']}/{r['yrs']} n={r['n']}")
    if imp is not None: print("  top:", ", ".join(f"{k}={v:.1f}" for k,v in imp.head(8).items()))
    pd.DataFrame({"pred": p, "ts": M["ts"], "symbol": M["symbol"]}).to_csv(
        f"{core.OUT}/ml2_{kind}_{mode}_h{hz}.csv", index=False)
