"""
xlab.features — causal feature panel for financial ML.

Every column at row t uses only bars <= t.  Verified by the same truncation
audit used on the signals.  Targets are forward-looking and are ONLY used as
labels, with purging + embargo in the CV so no label overlaps a training row.
"""
import sys
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
import numpy as np, pandas as pd
from xlab import core

MOM_H  = [1, 2, 3, 5, 10, 20, 40, 60, 120, 250]
VOL_H  = [5, 20, 60, 250]
RNG_H  = [10, 20, 60, 120, 250]

def make_features(df, sym=None):
    c = df["close"].astype(float); h = df["high"].astype(float); l = df["low"].astype(float)
    o = df["open"].astype(float)
    r = c.pct_change()
    X = pd.DataFrame(index=df.index)
    v20 = r.ewm(span=20, adjust=False).std().replace(0, np.nan)
    v60 = r.ewm(span=60, adjust=False).std().replace(0, np.nan)

    # --- momentum, vol-normalised (the scale-free form)
    for n in MOM_H:
        X[f"mom{n}"] = ((c / c.shift(n) - 1.0) / (v60 * np.sqrt(n))).clip(-6, 6)
    # --- momentum acceleration / curvature
    X["mom_acc"]  = X["mom20"] - X["mom60"]
    X["mom_acc2"] = X["mom5"]  - X["mom20"]
    # --- volatility state
    for n in VOL_H:
        X[f"vol{n}"] = r.rolling(n).std()
    X["vol_ratio_s"] = (X["vol5"] / X["vol60"]).clip(0, 8)
    X["vol_ratio_l"] = (X["vol20"] / X["vol250"]).clip(0, 8)
    X["vol_rank"]    = v20.rolling(500, min_periods=120).rank(pct=True)
    X["vol_of_vol"]  = v20.pct_change(20).clip(-3, 3)
    # --- range position (donchian %)
    for n in RNG_H:
        hh = h.rolling(n).max().shift(1); ll = l.rolling(n).min().shift(1)
        X[f"rngpos{n}"] = ((c - ll) / (hh - ll).replace(0, np.nan)).clip(0, 1) - 0.5
    # --- trend structure
    for f, s in [(16, 64), (32, 128), (64, 256)]:
        e = (c.ewm(span=f, adjust=False).mean() - c.ewm(span=s, adjust=False).mean()) / (c * v60)
        X[f"ewmac{f}_{s}"] = e.clip(-6, 6)
    X["dist_ma200"] = ((c / c.rolling(200).mean() - 1) / (v60 * np.sqrt(200))).clip(-6, 6)
    # --- higher moments & microstructure
    X["skew60"]  = r.rolling(60).skew()
    X["kurt60"]  = r.rolling(60).kurt().clip(-3, 20)
    X["ac1"]     = r.rolling(60).apply(lambda x: pd.Series(x).autocorr(1), raw=False)
    X["hl_ratio"]= ((h - l) / c).rolling(20).mean()
    X["gap"]     = ((o - c.shift(1)) / (c * v20)).clip(-6, 6)
    X["clo_loc"] = ((c - l) / (h - l).replace(0, np.nan) - 0.5)
    X["clo_loc5"]= X["clo_loc"].rolling(5).mean()
    # --- drawdown / recovery state
    peak = c.cummax(); X["dd_state"] = (c / peak - 1.0).clip(-1, 0)
    X["dd60"] = (c / c.rolling(60).max() - 1.0).clip(-1, 0)
    # --- calendar
    X["dow"]   = df.index.dayofweek
    X["month"] = df.index.month
    X["dom"]   = df.index.day
    if "volume" in df.columns:
        vv = df["volume"].astype(float).replace(0, np.nan)
        X["vol_z"] = ((vv - vv.rolling(60).mean()) / vv.rolling(60).std()).clip(-5, 5)
        X["vol_trend"] = (vv.rolling(5).mean() / vv.rolling(60).mean()).clip(0, 5)
    return X

def make_targets(df, horizons=(1, 5, 10, 20)):
    c = df["close"].astype(float); r = c.pct_change()
    v60 = r.ewm(span=60, adjust=False).std().replace(0, np.nan)
    Y = pd.DataFrame(index=df.index)
    for hh in horizons:
        fwd = c.shift(-hh) / c - 1.0
        Y[f"y{hh}"] = (fwd / (v60 * np.sqrt(hh))).clip(-6, 6)   # vol-normalised
        Y[f"yraw{hh}"] = fwd
    return Y

def build_panel(symbols, tf="D1", period=("2005-01-01", "2026-12-31"), xs=True):
    """Stacked panel with cross-sectional ranks added across instruments."""
    Xs, Ys, metas = [], [], []
    for s in symbols:
        try: d = core.slice_period(core.load(s, tf), period)
        except Exception: continue
        if len(d) < 800: continue
        X = make_features(d, s); Y = make_targets(d)
        m = pd.DataFrame({"symbol": s, "ts": d.index, "close": d["close"].values}, index=d.index)
        Xs.append(X); Ys.append(Y); metas.append(m)
    X = pd.concat(Xs); Y = pd.concat(Ys); M = pd.concat(metas)
    X = X.reset_index(drop=True); Y = Y.reset_index(drop=True); M = M.reset_index(drop=True)
    if xs:
        for col in ["mom20", "mom60", "mom250", "vol_rank", "rngpos60"]:
            X[f"xs_{col}"] = X.groupby(M["ts"])[col].rank(pct=True) - 0.5
        X["xs_breadth"] = X.groupby(M["ts"])["mom60"].transform(lambda z: np.sign(z).mean())
    return X, Y, M
