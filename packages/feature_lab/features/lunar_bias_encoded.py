"""Strategy's discrete directional bias as a signed categorical: 1 new-moon/bullish,
-1 full-moon/bearish, 0 neutral. Direct transcription of
my_strategies/lunar_cycle_breakout.py:64-80 (lunar_bias, default window=0.17).
Timestamp-only -> causal, warmup=0.
"""
import pandas as pd

META = {"name": "lunar_bias_encoded", "kind": "categorical", "warmup": 0, "seed": None}

_REF = pd.Timestamp("2000-01-01 12:00:00", tz="UTC")
_SYNODIC = 29.53058868
_WINDOW = 0.17


def compute(df: pd.DataFrame) -> pd.Series:
    ts = pd.to_datetime(df["ts"], utc=True)
    days = (ts - _REF).dt.total_seconds() / 86400.0
    jd = 2451545.0 + days
    phase = ((jd - 2451550.1) % _SYNODIC) / _SYNODIC
    out = pd.Series(0.0, index=df.index)
    out[(phase <= _WINDOW) | (phase >= 1 - _WINDOW)] = 1.0
    out[(phase - 0.5).abs() <= _WINDOW] = -1.0
    return out
