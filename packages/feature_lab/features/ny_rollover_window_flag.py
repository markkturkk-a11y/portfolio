"""Binary: bar falls in the 22:00-22:04 UTC NY-close rollover spread-widening window.

From my_strategies/directional_ml_breakout.py:70-75 (also reverse_triangle_chronos.py,
smc_breakout.py). Purely a function of the bar's own timestamp -> causal.
"""
import pandas as pd

META = {"name": "ny_rollover_window_flag", "kind": "binary", "warmup": 0, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    ts = pd.to_datetime(df["ts"], utc=True)
    return ((ts.dt.hour == 22) & (ts.dt.minute < 5)).astype("float64")
