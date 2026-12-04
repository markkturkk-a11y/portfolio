"""Synodic lunar phase fraction in [0,1), a pure function of the bar's own timestamp.

Transcription of my_strategies/lunar_cycle_breakout.py:40-61 (_datetime_to_jd, lunar_phase).
No price history used -> trivially causal, warmup=0.
"""
import pandas as pd

META = {"name": "lunar_phase", "kind": "continuous", "warmup": 0, "seed": None}

_REF = pd.Timestamp("2000-01-01 12:00:00", tz="UTC")
_SYNODIC = 29.53058868


def compute(df: pd.DataFrame) -> pd.Series:
    ts = pd.to_datetime(df["ts"], utc=True)
    days = (ts - _REF).dt.total_seconds() / 86400.0
    jd = 2451545.0 + days
    return ((jd - 2451550.1) % _SYNODIC) / _SYNODIC
