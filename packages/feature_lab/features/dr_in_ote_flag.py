"""Binary: 1 if close sits inside the active Dealing Range's Optimal Trade Entry
zone (62-79% retracement measured from the range's leading edge against its
direction) -- the ICT "deep discount / deep premium" re-entry zone. Derived
purely from the already-causal dr_eq_position state (see dr_direction_flag.py's
docstring for the engine's causality argument).
"""
import numpy as np
import pandas as pd


import numpy as np
import pandas as pd


def _dr_pass(df: pd.DataFrame):
    high = df["high"].to_numpy()
    low = df["low"].to_numpy()
    openp = df["open"].to_numpy()
    close = df["close"].to_numpy()
    body_min = np.minimum(openp, close)
    body_max = np.maximum(openp, close)
    n = len(df)
    w = 1

    swing_confirm: dict[int, list] = {}
    for i in range(w, n - w):
        if (high[i] > high[i - w:i]).all() and (high[i] > high[i + 1:i + w + 1]).all():
            swing_confirm.setdefault(i + w, []).append(("high", float(high[i]), i))
        if (low[i] < low[i - w:i]).all() and (low[i] < low[i + 1:i + w + 1]).all():
            swing_confirm.setdefault(i + w, []).append(("low", float(low[i]), i))

    fvg_confirm: dict[int, list] = {}
    for i in range(1, n - 1):
        if low[i + 1] > high[i - 1]:
            fvg_confirm.setdefault(i + 1, []).append((i, float(high[i - 1]), float(low[i + 1])))
        elif high[i + 1] < low[i - 1]:
            fvg_confirm.setdefault(i + 1, []).append((i, float(high[i + 1]), float(low[i - 1])))

    tops = np.full(n, np.nan)
    bottoms = np.full(n, np.nan)
    is_bull = np.full(n, np.nan)
    event = np.zeros(n, dtype=bool)
    top_touches = np.zeros(n)
    bottom_touches = np.zeros(n)

    direction = None
    origin_idx = None
    top = bottom = None
    bull_fvgs: list = []
    bear_fvgs: list = []
    internal_low = internal_low_idx = None
    internal_high = internal_high_idx = None
    tt = bt = 0

    for i in range(n):
        for entry in fvg_confirm.get(i, []):
            fidx, lo_b, hi_b = entry
            # reconstruct direction from which boundary formula matched
            if low[fidx + 1] > high[fidx - 1]:
                bull_fvgs.append((fidx, hi_b))     # upper edge
            else:
                bear_fvgs.append((fidx, lo_b))     # lower edge
            # prune stale entries once a new range has begun
        if origin_idx is not None:
            bull_fvgs = [f for f in bull_fvgs if f[0] > origin_idx]
            bear_fvgs = [f for f in bear_fvgs if f[0] > origin_idx]

        fired = False
        if direction is None:
            seeds = swing_confirm.get(i, [])
            if seeds:
                skind, sprice, sidx = seeds[0]
                nxt = min(sidx + 1, n - 1)
                if skind == "low":
                    direction, origin_idx, top, bottom = "bull", sidx, float(high[nxt]), sprice
                else:
                    direction, origin_idx, top, bottom = "bear", sidx, sprice, float(low[nxt])
                tt = bt = 0
                fired = True
        elif direction == "bull":
            tol = 0.10 * (top - bottom) if top > bottom else 0.0
            for fidx, fhi in bull_fvgs:
                if origin_idx < fidx <= i - 2:
                    if low[i] <= fhi and body_min[i] >= fhi:
                        internal_low, internal_low_idx = float(low[i]), i
                        break
            disp = None
            if internal_low_idx is not None:
                for fidx, fhi in bull_fvgs:
                    if internal_low_idx < fidx <= i - 1:
                        disp = (fidx, fhi)
                        break
            if disp is not None:
                ref_high = float(np.max(high[origin_idx:disp[0]]))
                if high[i] > ref_high:
                    direction, origin_idx, top, bottom = "bull", internal_low_idx, float(high[i]), internal_low
                    tt = bt = 0
                    fired = True
            if not fired:
                if low[i] < bottom:
                    hidx = origin_idx + int(np.argmax(high[origin_idx:i + 1]))
                    hp = float(high[hidx])
                    direction, origin_idx, top, bottom = "bear", hidx, hp, float(low[i])
                    tt = bt = 0
                    fired = True
                else:
                    if high[i] > top:
                        top = float(high[i])
                    elif high[i] >= top - tol:
                        tt += 1
                    if low[i] <= bottom + tol:
                        bt += 1
        else:  # bear
            tol = 0.10 * (top - bottom) if top > bottom else 0.0
            for fidx, flo in bear_fvgs:
                if origin_idx < fidx <= i - 2:
                    if high[i] >= flo and body_max[i] <= flo:
                        internal_high, internal_high_idx = float(high[i]), i
                        break
            disp = None
            if internal_high_idx is not None:
                for fidx, flo in bear_fvgs:
                    if internal_high_idx < fidx <= i - 1:
                        disp = (fidx, flo)
                        break
            if disp is not None:
                ref_low = float(np.min(low[origin_idx:disp[0]]))
                if low[i] < ref_low:
                    direction, origin_idx, top, bottom = "bear", internal_high_idx, internal_high, float(low[i])
                    tt = bt = 0
                    fired = True
            if not fired:
                if high[i] > top:
                    lidx = origin_idx + int(np.argmin(low[origin_idx:i + 1]))
                    lp = float(low[lidx])
                    direction, origin_idx, top, bottom = "bull", lidx, float(high[i]), lp
                    tt = bt = 0
                    fired = True
                else:
                    if low[i] < bottom:
                        bottom = float(low[i])
                    elif low[i] <= bottom + tol:
                        bt += 1
                    if high[i] >= top - tol:
                        tt += 1

        tops[i] = top if top is not None else np.nan
        bottoms[i] = bottom if bottom is not None else np.nan
        is_bull[i] = 1.0 if direction == "bull" else (0.0 if direction == "bear" else np.nan)
        event[i] = fired
        top_touches[i] = tt
        bottom_touches[i] = bt

    return tops, bottoms, is_bull, event, top_touches, bottom_touches


META = {"name": "dr_in_ote_flag", "kind": "binary", "warmup": 30, "seed": None}


def compute(df: pd.DataFrame) -> pd.Series:
    close = df["close"].to_numpy()
    tops, bottoms, is_bull, _, _, _ = _dr_pass(df)
    n = len(df)
    out = np.full(n, np.nan)
    h = tops - bottoms
    bull_lo, bull_hi = tops - 0.79 * h, tops - 0.62 * h
    bear_lo, bear_hi = bottoms + 0.62 * h, bottoms + 0.79 * h
    valid = ~np.isnan(tops)
    is_bull_arr = is_bull == 1.0
    lo = np.where(is_bull_arr, bull_lo, bear_lo)
    hi = np.where(is_bull_arr, bull_hi, bear_hi)
    inside = (close >= lo) & (close <= hi)
    out[valid] = inside[valid].astype("float64")
    return pd.Series(out, index=df.index)
