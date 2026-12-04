"""Information-driven bars (López de Prado, ch. 2): a bar closes on
accumulated VOLUME or TURNOVER, not on time.

Why: time carries information unevenly. At night an hour is empty; on
news an hour holds a day's turnover. Volume bars each carry roughly the
same information, so returns are closer to normal, and serial
correlation and volatility jumps are smaller. This is a foundation for
ALL backtests, not a separate strategy.

Caveat: the canonical method builds bars from ticks. We have minute
candles, so a bar = an aggregate of minute candles up to the threshold.
A legitimate coarsening, but a coarsening.
"""
from __future__ import annotations

import numpy as np


def aggregate(ts, o, h, l, c, vol, threshold, unit="dollar"):
    """Fold small bars into information-driven bars.

    unit='volume': accumulate volume (units); 'dollar': turnover (price*volume).
    Each output bar closes on the first small candle where the accumulation
    reached the threshold; no future candles are captured.
    """
    ts = np.asarray(ts); o = np.asarray(o, float); h = np.asarray(h, float)
    l = np.asarray(l, float); c = np.asarray(c, float)
    vol = np.asarray(vol, float)
    weight = vol if unit == "volume" else c * vol

    O, H, L, C, V, T, N = [], [], [], [], [], [], []
    acc = 0.0
    i0 = 0
    for i in range(len(ts)):
        acc += weight[i]
        if acc >= threshold:
            O.append(o[i0]); H.append(h[i0:i + 1].max())
            L.append(l[i0:i + 1].min()); C.append(c[i])
            V.append(vol[i0:i + 1].sum()); T.append(ts[i])
            N.append(i - i0 + 1)
            acc = 0.0
            i0 = i + 1
    return {"ts": np.array(T), "open": np.array(O), "high": np.array(H),
            "low": np.array(L), "close": np.array(C), "vol": np.array(V),
            "n_src": np.array(N)}


def excess_kurtosis(x) -> float:
    """Excess kurtosis: 0 for a normal distribution, >0 for fat tails."""
    x = np.asarray(x, float)
    x = x[np.isfinite(x)]
    if len(x) < 4:
        return float("nan")
    m = x.mean(); sd = x.std()
    if sd == 0:
        return float("nan")
    return float(((x - m) ** 4).mean() / sd ** 4 - 3)
