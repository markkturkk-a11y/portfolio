"""Targets and tradable returns (PROTOCOL.md sections 2 and 4). Every target at row i uses rows AFTER i only."""
from __future__ import annotations

import numpy as np
import pandas as pd

LN2x4 = 4 * np.log(2)


def fwd_logret(df: pd.DataFrame, h: int) -> pd.Series:
    """log(close[i+h] / close[i]); NaN for the last h rows."""
    c = df["close"].to_numpy(float)
    out = np.full(len(c), np.nan)
    out[:-h] = np.log(c[h:] / c[:-h])
    return pd.Series(out, index=df.index, name=f"ret{h}")


def fwd_sign(df: pd.DataFrame, h: int) -> pd.Series:
    r = fwd_logret(df, h)
    return pd.Series(np.where(r.isna(), np.nan, (r > 0).astype(float)), index=df.index, name=f"up{h}")


def parkinson_var(df: pd.DataFrame) -> pd.Series:
    """Range-based variance of each session: (ln H/L)^2 / (4 ln 2). Known at the close of that session."""
    return pd.Series(np.log(df["high"].to_numpy(float) / df["low"].to_numpy(float)) ** 2 / LN2x4, index=df.index, name="pvar")


def fwd_logvol(df: pd.DataFrame, h: int, floor: float = 1e-12) -> pd.Series:
    """log of mean Parkinson variance over sessions i+1 .. i+h; NaN for the last h rows."""
    pv = parkinson_var(df).to_numpy()
    cs = np.r_[0.0, np.cumsum(pv)]
    n = len(pv); out = np.full(n, np.nan)
    i = np.arange(n - h)
    out[: n - h] = np.log(np.maximum((cs[i + h + 1] - cs[i + 1]) / h, floor))
    return pd.Series(out, index=df.index, name=f"lvol{h}")


def trade_returns(df: pd.DataFrame, mode: str = "next_open") -> pd.Series:
    """Return earned on day i+1 by a position decided at the close of row i.
    next_open : filled at open[i+1], held to open[i+2]  -> log(open[i+2] / open[i+1])
    next_close: filled at close[i+1], held to close[i+2] -> log(close[i+2] / close[i+1])   (^GSPC era, DEVIATIONS D2)"""
    col = {"next_open": "open", "next_close": "close"}[mode]
    p = df[col].to_numpy(float)
    out = np.full(len(p), np.nan)
    out[:-2] = np.log(p[2:] / p[1:-1])
    return pd.Series(out, index=df.index, name=f"tr_{mode}")


def strategy_pnl(pos, trade_ret, cost_bp: float = 2.0) -> pd.Series:
    """Net log return per row: pos[i] * trade_ret[i] − cost on |pos[i] − pos[i−1]| (pos[−1] = 0).
    NaN positions are treated as flat (0)."""
    p = np.nan_to_num(np.asarray(pos, float))
    tr = np.asarray(trade_ret, float)
    turn = np.abs(np.diff(np.r_[0.0, p]))
    net = p * tr - cost_bp * 1e-4 * turn
    return pd.Series(np.where(np.isfinite(tr), net, np.nan), index=getattr(trade_ret, "index", None), name="pnl")
