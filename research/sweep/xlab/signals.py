"""
xlab.signals — the signal zoo.

Every signal is a function  f(df, **params) -> np.ndarray  giving a RAW forecast
at the close of each bar t, using ONLY information available at or before t.
Raw forecast is roughly in [-1, 1]; the harness vol-targets it afterwards.

Convention checks that matter:
  * any rolling window used as a "prior" reference must be .shift(1)-ed so the
    current bar cannot see its own high/low/close.
  * ewm/rolling in pandas include bar t, which is legal (we act at t's close).
"""
import numpy as np
import pandas as pd

def _s(x):  return pd.Series(x)
def _c(df): return df["close"].astype(float)
def _h(df): return df["high"].astype(float)
def _l(df): return df["low"].astype(float)

def _atr(df, n=14):
    h, l, c = _h(df), _l(df), _c(df)
    pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    return tr.ewm(span=n, adjust=False).mean()

def _ret(df):
    return _c(df).pct_change().fillna(0.0)

def _volu(df, span=64):
    """unit-return vol (per bar), for normalising forecasts"""
    return _ret(df).ewm(span=span, adjust=False).std().replace(0, np.nan).ffill().fillna(1e-6)

# ================================================================== A. TREND
def ewmac(df, fast=16, slow=64, cap_=2.0):
    c = _c(df)
    raw = c.ewm(span=fast, adjust=False).mean() - c.ewm(span=slow, adjust=False).mean()
    vol = (c * _volu(df, span=max(slow, 32))).replace(0, np.nan)
    f = (raw / vol)
    f = f / f.abs().expanding(min_periods=200).mean().shift(1).replace(0, np.nan)  # no-lookahead scalar
    return np.clip(f.fillna(0.0).values, -cap_, cap_) / cap_

def donchian(df, n=60, cap_=1.0):
    c, h, l = _c(df), _h(df), _l(df)
    hh = h.rolling(n).max().shift(1)
    ll = l.rolling(n).min().shift(1)
    mid = (hh + ll) / 2
    rng = (hh - ll).replace(0, np.nan)
    f = ((c - mid) / (rng / 2)).clip(-1, 1)
    return f.fillna(0.0).values

def donchian_binary(df, n=60):
    c, h, l = _c(df), _h(df), _l(df)
    hh = h.rolling(n).max().shift(1); ll = l.rolling(n).min().shift(1)
    up = (c > hh).astype(float); dn = (c < ll).astype(float)
    pos = (up - dn).replace(0, np.nan).ffill().fillna(0.0)
    return pos.values

def tsmom(df, n=120):
    c = _c(df)
    r = c / c.shift(n) - 1.0
    v = _volu(df, span=n).replace(0, np.nan) * np.sqrt(n)
    return np.clip((r / v).fillna(0.0).values, -2, 2) / 2

def macross(df, fast=20, slow=100):
    c = _c(df)
    return np.sign((c.rolling(fast).mean() - c.rolling(slow).mean()).fillna(0.0).values)

# ========================================================= B. MEAN REVERSION
def zrev(df, n=40):
    c = _c(df)
    m = c.rolling(n).mean(); s = c.rolling(n).std().replace(0, np.nan)
    z = ((c - m) / s).fillna(0.0)
    return np.clip(-z.values / 2.0, -1, 1)

def rsi_rev(df, n=14, lo=30, hi=70):
    c = _c(df); d = c.diff()
    up = d.clip(lower=0).ewm(alpha=1/n, adjust=False).mean()
    dn = (-d.clip(upper=0)).ewm(alpha=1/n, adjust=False).mean().replace(0, np.nan)
    rsi = 100 - 100 / (1 + up / dn)
    pos = pd.Series(0.0, index=c.index)
    pos[rsi < lo] = 1.0; pos[rsi > hi] = -1.0
    return pos.fillna(0.0).values

def bb_fade(df, n=40, k=2.0):
    c = _c(df); m = c.rolling(n).mean(); s = c.rolling(n).std().replace(0, np.nan)
    pos = pd.Series(0.0, index=c.index)
    pos[c < m - k * s] = 1.0; pos[c > m + k * s] = -1.0
    return pos.fillna(0.0).values

def strev(df, n=5):
    """short-term reversal: fade the last n-bar move"""
    c = _c(df); r = c / c.shift(n) - 1.0
    v = _volu(df, 64) * np.sqrt(n)
    return np.clip((-r / v.replace(0, np.nan)).fillna(0.0).values, -2, 2) / 2

# ================================================== C. VOL / REGIME OVERLAYS
def volbreak(df, n=20, k=1.0):
    """trade in the direction of a range expansion"""
    c, atr = _c(df), _atr(df, n)
    move = (c - c.shift(1))
    sig = np.where(move.abs() > k * atr.shift(1), np.sign(move), 0.0)
    return pd.Series(sig, index=c.index).replace(0, np.nan).ffill().fillna(0.0).values

def carry_vol(df, n=64):
    """low-vol long bias (vol risk premium proxy)"""
    v = _volu(df, n)
    rank = v.rolling(500).rank(pct=True).shift(1)
    return (0.5 - rank).fillna(0.0).values * 2

# =========================================================== D. SEASONALITY
def hour_bias(df, hours=(7,), direction=1):
    h = pd.Series(df.index.hour, index=df.index)
    return (h.isin(hours).astype(float) * direction).values

def dow_bias(df, days=(0,), direction=1):
    d = pd.Series(df.index.dayofweek, index=df.index)
    return (d.isin(days).astype(float) * direction).values

def turn_of_month(df, k=3, direction=1):
    dom = pd.Series(df.index.day, index=df.index)
    eom = pd.Series(df.index.days_in_month, index=df.index)
    on = ((dom <= k) | (dom > eom - k)).astype(float)
    return (on * direction).values

# ============================================= E. INTRADAY / SESSION (H1 only)
def _session_mask(idx, a, b):
    h = idx.hour
    return (h >= a) & (h < b) if a < b else ((h >= a) | (h < b))

def range_breakout(df, build_start=0, build_end=7, trade_start=7, trade_end=16, buf=0.0):
    """
    Generalised S04: build a range over [build_start,build_end), then take the
    first break of it during [trade_start,trade_end), flat outside.
    """
    idx = df.index
    c, h, l = _c(df).values, _h(df).values, _l(df).values
    hh = idx.hour.values
    day = idx.normalize().values
    n = len(df)
    pos = np.zeros(n)
    rng_hi = np.nan; rng_lo = np.nan; cur_day = None; cur = 0.0
    in_build = _session_mask(idx, build_start, build_end)
    in_trade = _session_mask(idx, trade_start, trade_end)
    for i in range(n):
        if day[i] != cur_day:
            cur_day = day[i]; rng_hi = np.nan; rng_lo = np.nan; cur = 0.0
        if in_build[i]:
            rng_hi = h[i] if not np.isfinite(rng_hi) else max(rng_hi, h[i])
            rng_lo = l[i] if not np.isfinite(rng_lo) else min(rng_lo, l[i])
            cur = 0.0
        elif in_trade[i] and np.isfinite(rng_hi) and rng_hi > rng_lo:
            w = (rng_hi - rng_lo) * buf
            if cur == 0.0:
                if c[i] > rng_hi + w: cur = 1.0
                elif c[i] < rng_lo - w: cur = -1.0
        else:
            cur = 0.0
        pos[i] = cur
    return pos

def range_fade(df, build_start=0, build_end=7, trade_start=7, trade_end=16, buf=0.0):
    return -range_breakout(df, build_start, build_end, trade_start, trade_end, buf)

def prevday_sweep(df, trade_start=7, trade_end=20, mode="fade"):
    """
    Liquidity sweep of the previous day's high/low, then reversion (ICT-style)
    or continuation.
    """
    d = df.copy()
    day = d.index.normalize()
    dh = d.groupby(day)["high"].max().shift(1)
    dl = d.groupby(day)["low"].min().shift(1)
    pdh = pd.Series(day, index=d.index).map(dh)
    pdl = pd.Series(day, index=d.index).map(dl)
    c = _c(d)
    sweep_hi = (_h(d) > pdh) & (c < pdh)
    sweep_lo = (_l(d) < pdl) & (c > pdl)
    s = np.where(sweep_hi, -1.0, np.where(sweep_lo, 1.0, 0.0))
    if mode == "cont": s = -s
    pos = pd.Series(s, index=d.index).replace(0, np.nan).ffill(limit=6).fillna(0.0)
    on = _session_mask(d.index, trade_start, trade_end)
    return (pos.values * on)

def gap_fade(df, k=0.5):
    """fade the overnight/weekend gap on the first bar of a new day"""
    day = df.index.normalize()
    newday = pd.Series(day, index=df.index).ne(pd.Series(day, index=df.index).shift(1))
    c = _c(df); o = df["open"].astype(float)
    atr = _atr(df, 24).shift(1)
    gap = (o - c.shift(1)) / atr.replace(0, np.nan)
    s = np.where(newday & (gap.abs() > k), -np.sign(gap), 0.0)
    return pd.Series(s, index=df.index).replace(0, np.nan).ffill(limit=8).fillna(0.0).values

# ================================================================= REGISTRY
REGISTRY = {}
def reg(name, fn, grid, tags):
    REGISTRY[name] = dict(fn=fn, grid=grid, tags=tags)

reg("ewmac",       ewmac,       [dict(fast=f, slow=s) for f, s in
                                 [(4,16),(8,32),(16,64),(32,128),(64,256),(2,8),(12,48),(24,96),(48,192),(96,384)]], ["trend"])
reg("donchian",    donchian,    [dict(n=n) for n in [10,20,40,60,100,150,250,400,600]], ["trend"])
reg("donchian_b",  donchian_binary,[dict(n=n) for n in [10,20,40,60,100,150,250,400,600]], ["trend"])
reg("tsmom",       tsmom,       [dict(n=n) for n in [12,24,48,120,240,480,720,1200]], ["trend"])
reg("macross",     macross,     [dict(fast=f, slow=s) for f, s in
                                 [(5,20),(10,50),(20,100),(50,200),(100,400)]], ["trend"])
reg("zrev",        zrev,        [dict(n=n) for n in [10,20,40,80,160,320]], ["revert"])
reg("rsi_rev",     rsi_rev,     [dict(n=n, lo=lo, hi=100-lo) for n in [7,14,28] for lo in [20,25,30]], ["revert"])
reg("bb_fade",     bb_fade,     [dict(n=n, k=k) for n in [20,40,80,160] for k in [1.5,2.0,2.5]], ["revert"])
reg("strev",       strev,       [dict(n=n) for n in [1,2,3,5,10,20]], ["revert"])
reg("volbreak",    volbreak,    [dict(n=n, k=k) for n in [10,20,40] for k in [0.8,1.2,1.8]], ["vol"])
reg("carry_vol",   carry_vol,   [dict(n=n) for n in [32,64,128]], ["vol"])
reg("turn_month",  turn_of_month,[dict(k=k, direction=d) for k in [2,3,5] for d in [1,-1]], ["season"])
reg("dow",         dow_bias,    [dict(days=(d,), direction=s) for d in range(5) for s in [1,-1]], ["season"])
reg("hour",        hour_bias,   [dict(hours=(h,), direction=s) for h in range(0,24,1) for s in [1,-1]], ["season","h1"])
reg("rbreak",      range_breakout,[dict(build_start=bs, build_end=be, trade_start=be, trade_end=te, buf=b)
                                   for bs, be in [(0,7),(0,8),(22,7),(1,7),(0,6),(13,19)]
                                   for te in [12,16,20]
                                   for b in [0.0,0.1,0.25]], ["intraday","h1"])
reg("rfade",       range_fade,  [dict(build_start=bs, build_end=be, trade_start=be, trade_end=te, buf=b)
                                 for bs, be in [(0,7),(0,8),(22,7)]
                                 for te in [12,16,20] for b in [0.0,0.1]], ["intraday","h1"])
reg("pdsweep",     prevday_sweep,[dict(trade_start=ts, trade_end=te, mode=m)
                                  for ts, te in [(0,24),(7,20),(7,16),(13,22)]
                                  for m in ["fade","cont"]], ["intraday","h1"])
reg("gapfade",     gap_fade,    [dict(k=k) for k in [0.25,0.5,1.0,1.5]], ["intraday","h1"])

def n_configs(tag_filter=None):
    t = 0
    for k, v in REGISTRY.items():
        if tag_filter and tag_filter not in v["tags"]: continue
        t += len(v["grid"])
    return t
