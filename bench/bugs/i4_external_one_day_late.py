"""I4: external daily series joined one day late (value of t+1 attached to row t).

Audit origin: server time labelled as UTC (ALGOTRADING_NEW, PROTOCOL section 8, I4). An external daily series (VIX close
in run1; a same-day absolute return stand-in in dev) was aligned on a clock that is one session ahead of the bars, so
row t received the series value of the next session.
"""
import pandas as pd


def external_series_one_day_late(external: pd.Series) -> pd.Series:
    ext_next = external.shift(-1)
    return ext_next.rename(external.name)
