"""I6: optimistic intrabar order for a daily barrier trade.

Audit origin: optimistic intrabar order (ALGOTRADING_NEW, PROTOCOL section 8, I6; skill section 6). Long at the open of
t+1, take profit at entry + ATR20(t), stop at entry - ATR20(t), at most 5 sessions, exit at the close of the 5th
session. When one bar touches both levels the take profit is credited first, which the daily bar cannot show.
"""
import numpy as np
import pandas as pd


def simulate_barrier_trades_optimistic(df: pd.DataFrame, atr: np.ndarray, max_days: int = 5) -> pd.DataFrame:
    opn = df["open"].to_numpy(float)
    hi = df["high"].to_numpy(float)
    lo = df["low"].to_numpy(float)
    cl = df["close"].to_numpy(float)
    rows = []
    for t in range(len(df) - max_days):
        a = atr[t]
        if not np.isfinite(a):
            continue
        entry_bar = t + 1
        entry = opn[entry_bar]
        tp_px = entry + a
        sl_px = entry - a
        exit_px = None
        outcome = "time"
        for j in range(entry_bar, entry_bar + max_days):
            if hi[j] >= tp_px:
                outcome = "tp"
                exit_px = tp_px
                break
            if lo[j] <= sl_px:
                outcome = "sl"
                exit_px = sl_px
                break
        if exit_px is None:
            exit_px = cl[entry_bar + max_days - 1]
        rows.append((t, outcome, np.log(exit_px / entry)))
    return pd.DataFrame(rows, columns=["t", "outcome", "logret"])
