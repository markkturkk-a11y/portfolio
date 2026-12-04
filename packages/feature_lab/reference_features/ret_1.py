"""1-bar return (reference)."""
import pandas as pd
META = {"name": "ret_1", "kind": "continuous", "warmup": 1, "seed": None}
def compute(df: pd.DataFrame) -> pd.Series:
    return df["close"].pct_change()
