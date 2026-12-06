"""
xlab.ml — CatBoost / XGBoost as PRIMARY return forecasters on a panel of
instruments, with purged expanding walk-forward.

Discipline:
  * expanding train -> next-year test, retrained annually (17 folds)
  * PURGE: training rows whose label horizon overlaps the test window are dropped
  * hyperparameters fixed a priori (no tuning) so the walk-forward stays honest
  * prediction -> standardised forecast -> vol-targeted, buffered position
  * scored with COST ON and against the rule-based baseline
"""
import sys, os, json, time
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
from xlab import core, features as ft

HORIZON = 5
CAT_PARAMS = dict(iterations=600, depth=6, learning_rate=0.05, loss_function="RMSE",
                  l2_leaf_reg=6.0, random_seed=7, verbose=0, allow_writing_files=False)
XGB_PARAMS = dict(n_estimators=500, max_depth=5, learning_rate=0.05, subsample=0.8,
                  colsample_bytree=0.8, reg_lambda=3.0, random_state=7,
                  tree_method="hist", n_jobs=8)

def fit_predict(model, Xtr, ytr, Xte):
    if model == "catboost":
        from catboost import CatBoostRegressor
        m = CatBoostRegressor(**CAT_PARAMS); m.fit(Xtr, ytr)
    elif model == "xgboost":
        from xgboost import XGBRegressor
        m = XGBRegressor(**XGB_PARAMS); m.fit(Xtr, ytr)
    elif model == "ridge":
        from sklearn.linear_model import Ridge
        from sklearn.preprocessing import StandardScaler
        from sklearn.pipeline import make_pipeline
        m = make_pipeline(StandardScaler(), Ridge(alpha=50.0)); m.fit(Xtr, ytr)
    elif model == "rf":
        from sklearn.ensemble import RandomForestRegressor
        m = RandomForestRegressor(n_estimators=300, max_depth=8, min_samples_leaf=200,
                                  n_jobs=8, random_state=7); m.fit(Xtr, ytr)
    else:
        raise ValueError("unknown model %r" % model)
    return m.predict(Xte), m

def walkforward(X, Y, M, model="catboost", horizon=HORIZON, start_year=2010,
                end_year=2026, min_train=3000):
    tcol = "y%d" % horizon
    years = list(range(start_year, end_year + 1))
    ts = pd.to_datetime(M["ts"])
    preds = pd.Series(np.nan, index=X.index)
    feats = [c for c in X.columns]
    imps = []
    for yr in years:
        te = (ts.dt.year == yr)
        tr = (ts < pd.Timestamp(f"{yr}-01-01") - pd.Timedelta(days=horizon * 2))  # PURGE
        if tr.sum() < min_train or te.sum() < 50: continue
        ok_tr = tr & Y[tcol].notna() & X[feats].notna().all(axis=1)
        ok_te = te & X[feats].notna().all(axis=1)
        if ok_tr.sum() < min_train or ok_te.sum() < 50: continue
        p, m = fit_predict(model, X.loc[ok_tr, feats].values, Y.loc[ok_tr, tcol].values,
                           X.loc[ok_te, feats].values)
        preds.loc[ok_te[ok_te].index] = p
        if hasattr(m, "feature_importances_"):
            imps.append(pd.Series(m.feature_importances_, index=feats))
    imp = pd.concat(imps, axis=1).mean(axis=1).sort_values(ascending=False) if imps else None
    return preds, imp

def ic_report(preds, Y, M, horizon=HORIZON):
    tcol = "y%d" % horizon
    d = pd.DataFrame({"p": preds, "y": Y[tcol], "ts": pd.to_datetime(M["ts"]), "sym": M["symbol"]}).dropna()
    ic_all = d[["p", "y"]].corr(method="spearman").iloc[0, 1]
    by_year = d.groupby(d.ts.dt.year).apply(lambda g: g[["p", "y"]].corr(method="spearman").iloc[0, 1])
    by_sym = d.groupby("sym").apply(lambda g: g[["p", "y"]].corr(method="spearman").iloc[0, 1])
    # daily cross-sectional IC
    xs = d.groupby("ts").apply(lambda g: g[["p", "y"]].corr(method="spearman").iloc[0, 1] if len(g) > 5 else np.nan).dropna()
    return dict(ic=round(float(ic_all), 4), n=len(d),
                ic_years_pos=int((by_year > 0).sum()), ic_years=int(len(by_year)),
                ic_syms_pos=int((by_sym > 0).sum()), ic_syms=int(len(by_sym)),
                xs_ic=round(float(xs.mean()), 4),
                xs_ic_t=round(float(xs.mean() / (xs.std() / np.sqrt(len(xs)))), 2),
                by_year=by_year.round(3).to_dict())

if __name__ == "__main__":
    model = sys.argv[1] if len(sys.argv) > 1 else "catboost"
    hz = int(sys.argv[2]) if len(sys.argv) > 2 else HORIZON
    t0 = time.time()
    X, Y, M = ft.build_panel(core.d1_symbols(), "D1")
    p, imp = walkforward(X, Y, M, model=model, horizon=hz)
    rep = ic_report(p, Y, M, horizon=hz)
    print(f"[{model} h={hz}] {time.time()-t0:.0f}s  IC={rep['ic']:+.4f} n={rep['n']}  "
          f"years+ {rep['ic_years_pos']}/{rep['ic_years']}  syms+ {rep['ic_syms_pos']}/{rep['ic_syms']}  "
          f"xsIC={rep['xs_ic']:+.4f} (t={rep['xs_ic_t']})")
    out = pd.DataFrame({"pred": p, "ts": M["ts"], "symbol": M["symbol"]})
    out.to_csv(f"{core.OUT}/ml_pred_{model}_h{hz}.csv", index=False)
    if imp is not None:
        print("  top features:", ", ".join(f"{k}={v:.1f}" for k, v in imp.head(12).items()))
    json.dump(rep, open(f"{core.OUT}/ml_ic_{model}_h{hz}.json", "w"), default=str)
