"""Cosine encoding of lunar phase: +1 at new moon, -1 at full moon, smooth in between.

Reframes my_strategies/lunar_cycle_breakout.py's discrete window classifier as a
continuous cyclical encoding. Timestamp-only -> causal, warmup=0.
"""
import numpy as np
import pandas as pd

META = {"name": "lunar_phase_cos", "kind": "continuous", "warmup": 0, "seed": None}

_REF = pd.Timestamp("2000-01-01 12:00:00", tz="UTC")
_SYNODIC = 29.53058868


def compute(df: pd.DataFrame) -> pd.Series:
    ts = pd.to_datetime(df["ts"], utc=True)
    days = (ts - _REF).dt.total_seconds() / 86400.0
    jd = 2451545.0 + days
    phase = ((jd - 2451550.1) % _SYNODIC) / _SYNODIC
    return np.cos(2 * np.pi * phase)
