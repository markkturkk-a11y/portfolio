"""Fast, causal use of the DR-Entry dealing range (drlib/dr_entry.py from branch dr-entry-research).

compute_dealing_ranges_fast: the same single pass as dr_entry.compute_dealing_ranges, but the imbalance lists are scanned
from the first imbalance with idx > origin_idx (bisect) instead of from the start of history. Same order -> same "first match".
No min_candles post-filter by default: that filter drops a range when the NEXT event comes within 2 bars, i.e. it uses the future.

causal_state(df): per bar i, values KNOWN AT THE CLOSE of bar i:
    dir   +1 bull / -1 bear / 0 before the first range  (direction of the range alive after bar i)
    event  0 none / 1 market shift / 2 flip            (event that happened ON bar i)
NOTE: drlib.dr_entry.htf_direction paints each range from its ANCHOR bar (start_idx), which lies before the event that created
the range -> lookahead. Not used here.
"""
from bisect import bisect_right

import numpy as np
import pandas as pd

from drlib.dr_entry import DealingRange, DealingRangeResult, find_imbalances, find_swings


def compute_dealing_ranges_fast(df, *, swing_window=2, min_fvg=0.0):
    highs = df["high"].to_numpy(); lows = df["low"].to_numpy()
    n = len(df)
    swings = find_swings(df, window=swing_window)
    imbalances = find_imbalances(df, min_size=min_fvg)
    swing_confirm = {}
    for s in swings:
        swing_confirm.setdefault(s.idx + swing_window, []).append(s)
    fvg_confirm = {}
    for im in imbalances:
        fvg_confirm.setdefault(im.confirm_idx, []).append(im)
    ranges, shifts, flips = [], [], []
    st = dict(dr=None, il=None, ili=None, ih=None, ihi=None)
    bull, bear = [], []
    bull_idx, bear_idx = [], []

    def open_range(direction, anchor_idx, top, bottom, reason, event_bar, disp=None):
        if st["dr"] is not None:
            st["dr"].end_idx = event_bar
        st["dr"] = DealingRange(direction, int(anchor_idx), int(anchor_idx), float(top), float(bottom), born_reason=reason,
                                event_idx=int(event_bar) if reason != "swing" else None, disp=disp)
        ranges.append(st["dr"])
        st["il"] = st["ili"] = st["ih"] = st["ihi"] = None

    for i in range(n):
        for im in fvg_confirm.get(i, []):
            if im.direction == "bull":
                bull.append(im); bull_idx.append(im.idx)
            else:
                bear.append(im); bear_idx.append(im.idx)
        dr = st["dr"]
        if dr is None:
            seeds = swing_confirm.get(i, [])
            if not seeds:
                continue
            s = seeds[0]; nxt = min(s.idx + 1, n - 1)
            if s.kind == "low":
                open_range("bull", s.idx, highs[nxt], s.price, "swing", i)
            else:
                open_range("bear", s.idx, s.price, lows[nxt], "swing", i)
            continue
        if dr.direction == "bull":
            k0 = bisect_right(bull_idx, dr.origin_idx)
            for k in range(k0, len(bull)):
                fv = bull[k]
                if fv.idx <= i - 2 and lows[i] <= fv.upper:
                    if st["il"] is None or lows[i] < st["il"]:
                        st["il"], st["ili"] = float(lows[i]), i
                    break
            disp = None
            if st["ili"] is not None:
                for k in range(bisect_right(bull_idx, st["ili"]), len(bull)):
                    if bull[k].idx <= i - 1:
                        disp = bull[k]; break
            if disp is not None:
                ref_high = float(np.max(highs[dr.origin_idx:disp.idx]))
                if highs[i] > ref_high:
                    dr.top = ref_high; shifts.append(i)
                    open_range("bull", st["ili"], highs[i], st["il"], "market_shift", i, disp)
                    continue
            if lows[i] < dr.bottom:
                j = int(np.argmax(highs[dr.origin_idx:i + 1])) + dr.origin_idx
                flips.append(i)
                open_range("bear", j, highs[j], lows[i], "flip", i)
                continue
            if highs[i] > dr.top:
                dr.top = float(highs[i]); dr.expansions.append((i, dr.top))
        else:
            k0 = bisect_right(bear_idx, dr.origin_idx)
            for k in range(k0, len(bear)):
                fv = bear[k]
                if fv.idx <= i - 2 and highs[i] >= fv.lower:
                    if st["ih"] is None or highs[i] > st["ih"]:
                        st["ih"], st["ihi"] = float(highs[i]), i
                    break
            disp = None
            if st["ihi"] is not None:
                for k in range(bisect_right(bear_idx, st["ihi"]), len(bear)):
                    if bear[k].idx <= i - 1:
                        disp = bear[k]; break
            if disp is not None:
                ref_low = float(np.min(lows[dr.origin_idx:disp.idx]))
                if lows[i] < ref_low:
                    dr.bottom = ref_low; shifts.append(i)
                    open_range("bear", st["ihi"], st["ih"], lows[i], "market_shift", i, disp)
                    continue
            if highs[i] > dr.top:
                j = int(np.argmin(lows[dr.origin_idx:i + 1])) + dr.origin_idx
                flips.append(i)
                open_range("bull", j, highs[i], lows[j], "flip", i)
                continue
            if lows[i] < dr.bottom:
                dr.bottom = float(lows[i]); dr.expansions.append((i, dr.bottom))
    if st["dr"] is not None and st["dr"].end_idx is None:
        st["dr"].end_idx = n - 1
    return DealingRangeResult(swings, imbalances, ranges, shifts, flips)


def causal_state(df, swing_window=2):
    """dir / event / top / bottom known at the close of every bar (see module doc)."""
    res = compute_dealing_ranges_fast(df, swing_window=swing_window)
    n = len(df)
    d = np.zeros(n, np.int8); ev = np.zeros(n, np.int8)
    births = []
    for k, r in enumerate(res.ranges):
        b = r.event_idx if r.event_idx is not None else None
        if b is None:                                   # seed: born when its swing was confirmed (anchor + window)
            b = r.start_idx + swing_window
        births.append((b, r))
    for k, (b, r) in enumerate(births):
        e = births[k + 1][0] if k + 1 < len(births) else n
        d[b:e] = 1 if r.direction == "bull" else -1
        if r.born_reason == "market_shift":
            ev[b] = 1
        elif r.born_reason == "flip":
            ev[b] = 2
    return pd.DataFrame(dict(dr_dir=d, dr_event=ev), index=df.index), res
