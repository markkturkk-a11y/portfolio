"""Size of the most recently confirmed FVG gap relative to the trailing average
bar range -- "is the last impulse energetic or noise" (ICT displacement quality).
Adapted from my_indicators/entry_model_sniper.py:179-181 (causal rolling
avg_range, min_periods=1) and :355-357 (gap / avg_range).
"""
import pandas as pd

META = {"name": "displacement_ratio", "kind": "continuous", "warmup": 20, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    high, low = df["high"], df["low"]
    avg_range = (high - low).rolling(20, min_periods=1).mean()
    bull = low > high.shift(2)
    bear = high < low.shift(2)
    gap_bull = low - high.shift(2)
    gap_bear = low.shift(2) - high
    val = pd.Series(float("nan"), index=df.index)
    val[bull] = gap_bull[bull] / avg_range[bull].replace(0, float("nan"))
    val[bear] = gap_bear[bear] / avg_range[bear].replace(0, float("nan"))
    out = val.ffill()
    out.iloc[:2] = float("nan")
    return out
