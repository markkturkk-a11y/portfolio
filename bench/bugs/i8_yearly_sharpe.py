"""I8: Sharpe computed from calendar-year returns, without annualisation.

Audit origin: London Breakout (ALGOTRADING_NEW; PROTOCOL section 8, I8). The Sharpe is taken as mean / std of the yearly
P&L totals and reported as if it were an annualised daily Sharpe.

Scale note: for an i.i.d. daily P&L, mean(yearly sums) / std(yearly sums) is about sqrt(252) * mean / std of the daily
P&L, i.e. the daily annualised Sharpe. The formula therefore has no scale error in expectation; only the sampling noise
of a few years separates the two numbers. The London error is a labelling error (a yearly figure read as a daily one),
which this function does not reproduce; run_bugs.py reports the comparison as a consistency check, not a test.
"""
import numpy as np
import pandas as pd


def sharpe_from_yearly_returns(pnl: np.ndarray, dates: pd.DatetimeIndex) -> float:
    s = pd.Series(np.asarray(pnl, float), index=pd.DatetimeIndex(dates))
    yearly = s.groupby(s.index.year).sum()
    return float(yearly.mean() / yearly.std(ddof=1))
