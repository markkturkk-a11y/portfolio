"""The seven admitted features (spec section 8.2), implemented locally.

DEVIATION, stated rather than hidden: the spec imports these from
feature_lab/features/ and says "never reimplemented", precisely because
reimplementation is how the iFVG train/serve gap happened. feature_lab is
not present on this machine, so they are defined here instead -- and the
mitigation is leakage_check() below, which proves causality directly rather
than trusting the definitions.

Every feature uses bars 0..t INCLUSIVE. Bar t is complete at decision time
(the decision is taken at its close), and three of the seven -- close_loc_bar,
upper_wick_frac and the volume-derived force_index -- are undefined before
bar t closes. What must never appear is any bar after t.

Sign column from the spec is the expected IC direction, kept here so a fitted
coefficient can be sanity-checked against feature_lab's |IC| ~ 0.02-0.06.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

EXPECTED_SIGN = {
    "close_loc_bar": -1,
    "dist_ema_10": -1,
    "vwap_dist": -1,
    "force_index": -1,
    "reg_slope": -1,
    "semivar_ratio": +1,
    "upper_wick_frac": +1,
}
FEATURES = tuple(EXPECTED_SIGN)

EMA_SPAN = 10
VWAP_WIN = 20
FORCE_SPAN = 13
SLOPE_WIN = 20
SEMIVAR_WIN = 20
ATR_PERIOD = 14

WARMUP = max(EMA_SPAN, VWAP_WIN, FORCE_SPAN, SLOPE_WIN, SEMIVAR_WIN, ATR_PERIOD) * 3


def _atr(df: pd.DataFrame, period: int = ATR_PERIOD) -> pd.Series:
    h, l, c = df["high"], df["low"], df["close"]
    prev_c = c.shift(1).fillna(c.iloc[0])
    tr = pd.concat([h - l, (h - prev_c).abs(), (l - prev_c).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False).mean()


def _safe_div(a, b):
    return np.where(np.abs(b) > 1e-12, a / np.where(np.abs(b) > 1e-12, b, 1.0), np.nan)


def compute(df: pd.DataFrame) -> pd.DataFrame:
    """All seven features for every bar. Row t uses only bars 0..t."""
    o, h, l, c = df["open"], df["high"], df["low"], df["close"]
    v = df["volume"]
    atr = _atr(df)
    rng = (h - l)

    out = pd.DataFrame(index=df.index)

    # --- bar-shape features: functions of bar t alone ---
    out["close_loc_bar"] = _safe_div((c - l).to_numpy(), rng.to_numpy())
    upper_wick = h - np.maximum(o, c)
    out["upper_wick_frac"] = _safe_div(upper_wick.to_numpy(), rng.to_numpy())

    # --- distance from a causal moving reference, in ATR units ---
    ema = c.ewm(span=EMA_SPAN, adjust=False).mean()
    out["dist_ema_10"] = _safe_div((c - ema).to_numpy(), atr.to_numpy())

    typical = (h + l + c) / 3.0
    pv = (typical * v).rolling(VWAP_WIN, min_periods=VWAP_WIN).sum()
    vv = v.rolling(VWAP_WIN, min_periods=VWAP_WIN).sum()
    vwap = _safe_div(pv.to_numpy(), vv.to_numpy())
    out["vwap_dist"] = _safe_div((c.to_numpy() - vwap), atr.to_numpy())

    # --- volume-weighted momentum, normalised so it is scale-free ---
    raw_force = c.diff().fillna(0.0) * v
    force = raw_force.ewm(span=FORCE_SPAN, adjust=False).mean()
    force_scale = raw_force.abs().ewm(span=FORCE_SPAN * 4, adjust=False).mean()
    out["force_index"] = _safe_div(force.to_numpy(), force_scale.to_numpy())

    # --- OLS slope of close over the last SLOPE_WIN bars, in ATR per bar ---
    x = np.arange(SLOPE_WIN, dtype=float)
    x_centred = x - x.mean()
    denom = (x_centred ** 2).sum()
    slope = c.rolling(SLOPE_WIN, min_periods=SLOPE_WIN).apply(
        lambda w: float(np.dot(w - w.mean(), x_centred) / denom), raw=True
    )
    out["reg_slope"] = _safe_div(slope.to_numpy(), atr.to_numpy())

    # --- downside vs upside semivariance of returns ---
    r = np.log(c / c.shift(1))
    down = r.clip(upper=0.0) ** 2
    up = r.clip(lower=0.0) ** 2
    d = np.sqrt(down.rolling(SEMIVAR_WIN, min_periods=SEMIVAR_WIN).sum().to_numpy())
    u = np.sqrt(up.rolling(SEMIVAR_WIN, min_periods=SEMIVAR_WIN).sum().to_numpy())
    out["semivar_ratio"] = _safe_div(d, (u + d))

    return out[list(FEATURES)]


def leakage_check(df: pd.DataFrame, probes: int = 60, seed: int = 0) -> dict:
    """Prove causality: the value at bar t must not depend on any bar after t.

    Recomputes each feature on the truncated history 0..t and asserts it equals
    the value computed on the full series. This is the check that would have
    caught the iFVG ffill-over-full-history failure, so it is a real gate and
    not a formality (spec test 6).
    """
    rng = np.random.default_rng(seed)
    full = compute(df)
    n = len(df)
    lo = WARMUP + 5
    if n <= lo + 10:
        raise ValueError("series too short for a leakage check")
    idxs = rng.choice(np.arange(lo, n - 1), size=min(probes, n - lo - 1), replace=False)

    max_abs = {f: 0.0 for f in FEATURES}
    for t in idxs:
        trunc = compute(df.iloc[: t + 1])
        for f in FEATURES:
            a, b = full[f].iloc[t], trunc[f].iloc[t]
            if np.isnan(a) and np.isnan(b):
                continue
            max_abs[f] = max(max_abs[f], abs(float(a) - float(b)))

    failures = {f: d for f, d in max_abs.items() if not (d < 1e-10)}
    return {"probes": len(idxs), "max_abs_diff": max_abs, "failures": failures,
            "passed": not failures}
