from __future__ import annotations
import pandas as pd

def redundancy(feature: pd.Series, reference: pd.DataFrame) -> dict:
    if reference is None or reference.shape[1] == 0:
        return {"max_abs_corr": 0.0, "most_correlated": None}
    best_corr, best_name = 0.0, None
    for col in reference.columns:
        pair = pd.concat([feature, reference[col]], axis=1).dropna()
        if len(pair) < 30 or pair.iloc[:, 0].std() == 0 or pair.iloc[:, 1].std() == 0:
            continue
        c = abs(pair.iloc[:, 0].corr(pair.iloc[:, 1]))
        if c > best_corr:
            best_corr, best_name = float(c), str(col)
    return {"max_abs_corr": round(best_corr, 4), "most_correlated": best_name}
