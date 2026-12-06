"""
xlab.core — unified data / cost / metrics layer for the global strategy sweep.

Design principles (learned from 122 prior experiments in this project):
  1. Everything is BAR-LEVEL and vectorised: a strategy is a function that maps
     an OHLCV frame -> position series in [-1, 1] known at the CLOSE of bar t,
     earning the return from close(t) -> close(t+1).  No trade objects, no
     compounding-ruin artifacts, gross PnL is comparable across cost levels.
  2. Cost is charged on TURNOVER, always, from the very first test.
     (The single cheapest kill-shot; prior work ran it last.)
  3. Every number gets a bootstrap CI and a multiple-testing adjustment.
  4. Strict time splits.  Search happens on DESIGN only.  OOS is looked at once.
"""
import os, json, hashlib, warnings
import numpy as np
import pandas as pd
from scipy import stats

warnings.filterwarnings("ignore")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data")
OUT  = os.path.join(ROOT, "xlab", "out")
os.makedirs(OUT, exist_ok=True)

# ---------------------------------------------------------------- time splits
# Search/tuning may ONLY see DESIGN.  VALID is used to cull survivors.
# HOLDOUT is touched once, at the very end, and never used for selection.
DESIGN  = ("2005-01-01", "2017-12-31")
VALID   = ("2018-01-01", "2021-12-31")
HOLDOUT = ("2022-01-01", "2026-12-31")

# ------------------------------------------------------------------ cost model
# Per-SIDE cost in basis points of notional (spread/2 + commission + slippage).
# Sources: this project's own measurements (commission $82.67 RT on EURUSD 500k
# = 1.7 pips = ~1.4bps RT), Dukascopy/retail typical spreads, Bybit fee schedule.
COST_BPS_SIDE = {
    "EURUSD": 0.60, "GBPUSD": 0.85, "USDJPY": 0.75, "AUDUSD": 0.95,
    "XAUUSD": 2.00,   # retail gold CFD ~4bps round trip
    "XAGUSD": 4.00,
    # daily universe (Carver-ish retail CFD, per side)
    "SPX": 1.0, "NDX": 1.0, "DJI": 1.0, "DAX": 1.5, "FTSE": 1.5, "CAC": 1.5,
    "IBEX": 2.5, "ASX": 2.0, "NIKKEI": 2.0, "HSI": 2.5,
    "WTI": 2.0, "BRENT": 2.0, "NATGAS": 5.0, "COPPER": 3.0,
    "BUND": 0.5, "USTBOND": 0.5,
    "EURJPY": 1.0, "EURGBP": 1.2, "EURAUD": 1.5, "EURCHF": 1.2,
    "GBPJPY": 1.3, "GBPAUD": 2.0, "AUDJPY": 1.3, "CADJPY": 1.5,
    "NZDJPY": 1.8, "NZDUSD": 1.3, "USDCAD": 1.0, "USDCHF": 1.0,
}
CRYPTO_TAKER_BPS_SIDE = 5.5   # Bybit perp taker 0.055%
CRYPTO_MAKER_BPS_SIDE = 2.0
DEFAULT_COST_BPS_SIDE = 2.0

def cost_bps(symbol, venue="retail"):
    if symbol.endswith("USDT"):
        return CRYPTO_TAKER_BPS_SIDE if venue == "retail" else CRYPTO_MAKER_BPS_SIDE
    if venue == "futures":
        return {"XAUUSD": 0.30, "XAGUSD": 0.60, "EURUSD": 0.25, "USDJPY": 0.25,
                "GBPUSD": 0.30, "SPX": 0.20, "NDX": 0.20}.get(symbol, 0.5)
    return COST_BPS_SIDE.get(symbol, DEFAULT_COST_BPS_SIDE)

# ---------------------------------------------------------------------- loader
_CACHE = {}

def _read_csv(path):
    df = pd.read_csv(path)
    tcol = df.columns[0]
    df[tcol] = pd.to_datetime(df[tcol])
    df = df.rename(columns={tcol: "ts"}).set_index("ts")
    df.columns = [c.lower() for c in df.columns]
    df = df[["open", "high", "low", "close"] + (["volume"] if "volume" in df.columns else [])]
    df = df[~df.index.duplicated(keep="first")].sort_index()
    df = df[(df[["open","high","low","close"]] > 0).all(axis=1)]
    return df

def load(symbol, tf="H1"):
    """tf in {H1, D1, 1h, 15m}"""
    key = (symbol, tf)
    if key in _CACHE:
        return _CACHE[key]
    if tf == "H1":
        p = f"{DATA}/{symbol}_H1_dukascopy_2005-2026.csv"
    elif tf == "D1":
        p = f"{DATA}/universe_d1/{symbol}.csv"
    else:
        p = f"{DATA}/bybit/{symbol}_{tf}.csv"
    df = _read_csv(p)
    _CACHE[key] = df
    return df

def h1_symbols():   return ["EURUSD","GBPUSD","USDJPY","AUDUSD","XAUUSD","XAGUSD"]
def d1_symbols():   return sorted(x[:-4] for x in os.listdir(f"{DATA}/universe_d1") if x.endswith(".csv"))
def crypto_symbols():
    s = sorted({f.split("_")[0] for f in os.listdir(f"{DATA}/bybit") if f.endswith("_1h.csv")})
    return s

def slice_period(df, period):
    a, b = period
    return df.loc[a:b]

# ---------------------------------------------------------------- PnL engine
def backtest(df, pos, bps_side, ann=None, slip_mult=1.0):
    """
    pos: position (fraction of notional, signed) known at close of bar t.
    Returns dict of bar-level pnl series (net & gross) and turnover.
    Cost = |pos_t - pos_{t-1}| * bps_side * slip_mult.
    """
    px  = df["close"].values.astype(float)
    ret = np.zeros_like(px); ret[1:] = px[1:] / px[:-1] - 1.0
    p   = np.asarray(pos, dtype=float)
    p   = np.nan_to_num(p, nan=0.0)
    gross = np.zeros_like(px)
    gross[1:] = p[:-1] * ret[1:]                       # pos at t earns t->t+1
    dp = np.zeros_like(px); dp[0] = abs(p[0]); dp[1:] = np.abs(np.diff(p))
    cost = dp * (bps_side * slip_mult) / 1e4
    net = gross - cost
    if ann is None:
        ann = bars_per_year(df.index)
    return dict(gross=gross, net=net, cost=cost, turnover=dp, ann=ann, index=df.index, ret=ret, pos=p)

def bars_per_year(idx):
    if len(idx) < 3: return 252.0
    span_days = (idx[-1] - idx[0]).total_seconds() / 86400.0
    return len(idx) / max(span_days / 365.25, 1e-9)

# ------------------------------------------------------------------- metrics
def sharpe(x, ann):
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    if len(x) < 20 or x.std(ddof=1) == 0: return 0.0
    return float(x.mean() / x.std(ddof=1) * np.sqrt(ann))

def maxdd(x):
    eq = np.cumsum(np.asarray(x, float))
    peak = np.maximum.accumulate(eq)
    return float((peak - eq).max())

def summarize(bt, label=""):
    net, gross, ann = bt["net"], bt["gross"], bt["ann"]
    yrs = len(net) / ann
    d = dict(
        label=label, n=len(net), years=round(yrs, 2),
        sharpe=round(sharpe(net, ann), 3),
        sharpe_gross=round(sharpe(gross, ann), 3),
        ret_yr=round(float(net.sum()) / max(yrs, 1e-9), 4),
        vol_yr=round(float(np.std(net, ddof=1) * np.sqrt(ann)), 4),
        maxdd=round(maxdd(net), 4),
        cost_yr=round(float(bt["cost"].sum()) / max(yrs, 1e-9), 4),
        turn_yr=round(float(bt["turnover"].sum()) / max(yrs, 1e-9), 1),
        expo=round(float(np.mean(np.abs(bt["pos"]))), 3),
    )
    d["calmar"] = round(d["ret_yr"] / d["maxdd"], 3) if d["maxdd"] > 0 else 0.0
    d["cost_frac"] = round(d["cost_yr"] / abs(d["ret_yr"] + d["cost_yr"] + 1e-12), 3)
    return d

# ------------------------------------------------- statistical significance
def block_bootstrap_sharpe(x, ann, n_boot=1000, block=None, seed=0):
    """Stationary-block bootstrap CI on the Sharpe ratio."""
    x = np.asarray(x, float); x = x[np.isfinite(x)]
    n = len(x)
    if n < 50: return (np.nan, np.nan)
    if block is None: block = max(5, int(np.sqrt(n)))
    rng = np.random.default_rng(seed)
    nb = int(np.ceil(n / block))
    starts = rng.integers(0, n - block, size=(n_boot, nb))
    idx = (starts[:, :, None] + np.arange(block)[None, None, :]).reshape(n_boot, -1)[:, :n]
    s = x[idx]
    mu = s.mean(axis=1); sd = s.std(axis=1, ddof=1)
    sr = np.where(sd > 0, mu / np.maximum(sd, 1e-18) * np.sqrt(ann), 0.0)
    return (float(np.percentile(sr, 2.5)), float(np.percentile(sr, 97.5)))

def psr(sr_hat, n, skew, kurt, sr_bench=0.0):
    """Probabilistic Sharpe Ratio (Bailey & Lopez de Prado). sr in per-bar units."""
    denom = np.sqrt(max(1 - skew * sr_hat + (kurt - 1) / 4.0 * sr_hat ** 2, 1e-12))
    z = (sr_hat - sr_bench) * np.sqrt(max(n - 1, 1)) / denom
    return float(stats.norm.cdf(z))

def deflated_sharpe(returns, ann, n_trials, sr_trials_std=None):
    """
    DSR: probability the observed Sharpe is real given n_trials were searched.
    returns: bar-level net returns of the SELECTED strategy.
    """
    x = np.asarray(returns, float); x = x[np.isfinite(x)]
    n = len(x)
    if n < 50: return dict(dsr=np.nan, sr_ann=np.nan, sr0_ann=np.nan)
    mu, sd = x.mean(), x.std(ddof=1)
    if sd == 0: return dict(dsr=np.nan, sr_ann=0.0, sr0_ann=np.nan)
    sr_bar = mu / sd
    sk = float(stats.skew(x)); ku = float(stats.kurtosis(x, fisher=False))
    # expected max Sharpe under the null across n_trials independent trials
    if sr_trials_std is None:
        sr_trials_std = 1.0 / np.sqrt(n)     # null sd of per-bar SR estimate
    e = np.euler_gamma
    N = max(int(n_trials), 2)
    z1 = stats.norm.ppf(1 - 1.0 / N); z2 = stats.norm.ppf(1 - 1.0 / (N * np.e))
    sr0 = sr_trials_std * ((1 - e) * z1 + e * z2)
    return dict(dsr=psr(sr_bar, n, sk, ku, sr_bench=sr0),
                sr_ann=float(sr_bar * np.sqrt(ann)),
                sr0_ann=float(sr0 * np.sqrt(ann)),
                skew=round(sk, 2), kurt=round(ku, 2))

# ----------------------------------------------------------------- utilities
def ewma(x, span):
    return pd.Series(x).ewm(span=span, adjust=False).mean().values

def vol_est(ret, span=32, ann=252.0, floor=1e-6):
    v = pd.Series(ret).ewm(span=span, adjust=False).std().values * np.sqrt(ann)
    return np.maximum(np.nan_to_num(v, nan=floor), floor)

def cap(x, lim=2.0):
    return np.clip(x, -lim, lim)

def vol_target(raw_pos, ret, ann, target=0.15, span=32, cap_lev=3.0):
    """Scale a raw signal in [-1,1] to a constant-vol position. Uses only past data."""
    v = vol_est(ret, span=span, ann=ann)
    v = pd.Series(v).shift(1).bfill().values
    lev = np.clip(target / np.maximum(v, 1e-6), 0, cap_lev)
    return raw_pos * lev

def to_frame(rows):
    return pd.DataFrame(rows)
