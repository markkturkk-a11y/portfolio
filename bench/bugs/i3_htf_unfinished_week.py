"""I3: higher-timeframe features taken from the unfinished current week.

Audit origin: higher timeframe used before its close (ALGOTRADING_NEW, PROTOCOL section 8, I3). Every daily row gets the
final weekly values of the week that contains it, including the Friday close that is not yet known on Monday to
Thursday. data.weekly_asof would give the last completed week instead.
"""
import numpy as np
import pandas as pd


def weekly_features_unfinished_week(dates: pd.DatetimeIndex, wk: pd.DataFrame) -> pd.DataFrame:
    pos = np.searchsorted(wk["week_end"].to_numpy(), dates.to_numpy(), side="left")
    out = pd.DataFrame({
        "w_wret": wk["wret"].to_numpy(float)[pos],
        "w_wcl": wk["wcl"].to_numpy(float)[pos],
    })
    return out
