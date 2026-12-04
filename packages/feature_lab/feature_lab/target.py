from __future__ import annotations
import numpy as np, pandas as pd

def forward_return(df: pd.DataFrame, horizon: int) -> pd.Series:
    c = df["close"].astype(float)
    fwd = np.log(c.shift(-horizon) / c)
    return pd.Series(fwd.values, index=df.index, name=f"fwd_ret_{horizon}")
