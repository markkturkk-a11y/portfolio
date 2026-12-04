"""Amplitude features -- built for P(resolve), not for direction.

Spec 8.5: "feature_lab's target is *signed* forward return, so an amplitude
predictor has ~zero directional IC **by construction**. FFF on variance_ratio,
efficiency_ratio, adx_14 and donchian_squeeze_ratio is therefore **not evidence
against them** for the P(resolve) factor -- the screen is structurally blind to
that ability."

So these have never actually been screened. They are the natural candidate list
the spec itself records, plus volatility seasonality, which FX genuinely has.

Every feature uses bars 0..t inclusive and is verified by the same leakage
prover as the directional set.

Expected sign is stated where theory gives one: positive means "raises the
chance of traversing +/-k*ATR within H".
"""
from __future__ import annotations

import numpy as np
import pandas as pd

EXPECTED_SIGN = {
    # volatility level and its trajectory
    "atr_ratio_fast_slow": +1,   # expanding volatility -> more traversal
    "rv_ratio_5_20": +1,
    "vol_of_vol": +1,
    "parkinson_ratio": +1,
    "gk_ratio": +1,
    # regime shape: does price travel, or chop?
    "efficiency_ratio": +1,      # directional travel per unit of path
    "adx_14": +1,
    "donchian_squeeze": -1,      # compressed range -> less traversal (until it breaks)
    "range_pctile_60": +1,
    # activity
    "volume_surge": +1,
    "volume_range_corr": +1,
    "bars_since_big_move": -1,   # quiet for long -> quiet now
    # seasonality: FX volatility genuinely varies by hour and weekday
    "hour_sin": 0, "hour_cos": 0, "dow_vol_norm": +1,
}
FEATURES = tuple(EXPECTED_SIGN)

ATR_FAST, ATR_SLOW = 5, 40
RV_FAST, RV_SLOW = 5, 20
EFF_WIN = 20
ADX_WIN = 14
DONCH_WIN, DONCH_REF = 20, 100
RANGE_PCTILE_WIN = 60
VOL_WIN = 20
BIG_MOVE_WIN = 100
WARMUP = 400


def _safe_div(a, b):
    b = np.asarray(b, dtype=float)
    return np.where(np.abs(b) > 1e-12, np.asarray(a, dtype=float) / np.where(np.abs(b) > 1e-12, b, 1.0), np.nan)


def _atr(df: pd.DataFrame, period: int) -> pd.Series:
    h, l, c = df["high"], df["low"], df["close"]
    pc = c.shift(1).fillna(c.iloc[0])    # bar 0 has no previous close: use its own
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False).mean()


def compute(df: pd.DataFrame) -> pd.DataFrame:
    o, h, l, c, v = df["open"], df["high"], df["low"], df["close"], df["volume"]
    out = pd.DataFrame(index=df.index)

    # ---- volatility level and trajectory -------------------------------
    atr_f, atr_s = _atr(df, ATR_FAST), _atr(df, ATR_SLOW)
    out["atr_ratio_fast_slow"] = _safe_div(atr_f.to_numpy(), atr_s.to_numpy())

    r = np.log(c / c.shift(1))
    rv_f = r.rolling(RV_FAST, min_periods=RV_FAST).std()
    rv_s = r.rolling(RV_SLOW, min_periods=RV_SLOW).std()
    out["rv_ratio_5_20"] = _safe_div(rv_f.to_numpy(), rv_s.to_numpy())
    out["vol_of_vol"] = _safe_div(
        rv_f.rolling(VOL_WIN, min_periods=VOL_WIN).std().to_numpy(),
        rv_f.rolling(VOL_WIN, min_periods=VOL_WIN).mean().to_numpy())

    # Parkinson and Garman-Klass range estimators, normalised by close-to-close
    park = np.sqrt((np.log(_safe_div(h.to_numpy(), l.to_numpy())) ** 2) / (4 * np.log(2)))
    park_s = pd.Series(park, index=df.index).rolling(RV_SLOW, min_periods=RV_SLOW).mean()
    out["parkinson_ratio"] = _safe_div(park_s.to_numpy(), rv_s.to_numpy())

    hl = np.log(_safe_div(h.to_numpy(), l.to_numpy())) ** 2
    co = np.log(_safe_div(c.to_numpy(), o.to_numpy())) ** 2
    gk = np.sqrt(np.maximum(0.5 * hl - (2 * np.log(2) - 1) * co, 0.0))
    gk_s = pd.Series(gk, index=df.index).rolling(RV_SLOW, min_periods=RV_SLOW).mean()
    out["gk_ratio"] = _safe_div(gk_s.to_numpy(), rv_s.to_numpy())

    # ---- travel vs chop -------------------------------------------------
    net = (c - c.shift(EFF_WIN)).abs()
    path = c.diff().abs().rolling(EFF_WIN, min_periods=EFF_WIN).sum()
    out["efficiency_ratio"] = _safe_div(net.to_numpy(), path.to_numpy())

    up_move = h.diff()
    dn_move = -l.diff()
    plus_dm = np.where((up_move > dn_move) & (up_move > 0), up_move, 0.0)
    minus_dm = np.where((dn_move > up_move) & (dn_move > 0), dn_move, 0.0)
    atr_adx = _atr(df, ADX_WIN)
    pdi = 100 * pd.Series(plus_dm, index=df.index).ewm(alpha=1/ADX_WIN, adjust=False).mean() / atr_adx.replace(0, np.nan)
    mdi = 100 * pd.Series(minus_dm, index=df.index).ewm(alpha=1/ADX_WIN, adjust=False).mean() / atr_adx.replace(0, np.nan)
    dx = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
    out["adx_14"] = dx.ewm(alpha=1/ADX_WIN, adjust=False).mean().to_numpy()

    don = h.rolling(DONCH_WIN, min_periods=DONCH_WIN).max() - l.rolling(DONCH_WIN, min_periods=DONCH_WIN).min()
    don_ref = h.rolling(DONCH_REF, min_periods=DONCH_REF).max() - l.rolling(DONCH_REF, min_periods=DONCH_REF).min()
    out["donchian_squeeze"] = _safe_div(don.to_numpy(), don_ref.to_numpy())

    rng = (h - l)
    out["range_pctile_60"] = rng.rolling(RANGE_PCTILE_WIN, min_periods=RANGE_PCTILE_WIN).rank(pct=True).to_numpy()

    # ---- activity -------------------------------------------------------
    out["volume_surge"] = _safe_div(
        v.to_numpy(), v.rolling(VOL_WIN, min_periods=VOL_WIN).mean().to_numpy())
    out["volume_range_corr"] = (
        rng.rolling(VOL_WIN, min_periods=VOL_WIN).corr(v).to_numpy())

    big = (rng > rng.rolling(BIG_MOVE_WIN, min_periods=BIG_MOVE_WIN).quantile(0.9)).astype(float)
    idx = pd.Series(np.arange(len(df)), index=df.index)
    last_big = idx.where(big > 0).ffill()
    out["bars_since_big_move"] = np.log1p((idx - last_big).fillna(BIG_MOVE_WIN).to_numpy())

    # ---- seasonality ----------------------------------------------------
    hour = df["ts"].dt.hour.to_numpy()
    out["hour_sin"] = np.sin(2 * np.pi * hour / 24.0)
    out["hour_cos"] = np.cos(2 * np.pi * hour / 24.0)

    # weekday volatility relative to the trailing mean, computed causally
    dow = df["ts"].dt.day_of_week.to_numpy()
    rng_np = rng.to_numpy()
    base = rng.rolling(500, min_periods=100).mean().to_numpy()
    rel = _safe_div(rng_np, base)
    dow_feat = np.full(len(df), np.nan)
    rel_s = pd.Series(rel, index=df.index)
    for d in range(7):
        m = dow == d
        if m.sum() > 30:
            # expanding mean of this weekday's relative range, shifted so bar t
            # never sees its own value
            s = rel_s.where(m).shift(1).expanding(min_periods=10).mean()
            dow_feat[m] = s.to_numpy()[m]
    out["dow_vol_norm"] = dow_feat

    return out[list(FEATURES)]


def leakage_check(df: pd.DataFrame, probes: int = 30, seed: int = 0) -> dict:
    """Same causality prover as the directional set: the value at bar t must be
    identical when recomputed on the truncated history 0..t."""
    rng_ = np.random.default_rng(seed)
    full = compute(df)
    n = len(df)
    lo = WARMUP + 20
    if n <= lo + 10:
        raise ValueError("series too short")
    idxs = rng_.choice(np.arange(lo, n - 1), size=min(probes, n - lo - 1), replace=False)

    max_abs = {f: 0.0 for f in FEATURES}
    for t in idxs:
        trunc = compute(df.iloc[: t + 1])
        for f in FEATURES:
            a, b = full[f].iloc[t], trunc[f].iloc[t]
            if (isinstance(a, float) and np.isnan(a)) and (isinstance(b, float) and np.isnan(b)):
                continue
            if np.isnan(a) and np.isnan(b):
                continue
            max_abs[f] = max(max_abs[f], abs(float(a) - float(b)))

    failures = {f: d for f, d in max_abs.items() if not (d < 1e-9)}
    return {"probes": len(idxs), "max_abs_diff": max_abs,
            "failures": failures, "passed": not failures}
