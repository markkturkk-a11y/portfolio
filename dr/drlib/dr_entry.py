"""Dealing Range structure engine: swings, imbalances, ranges, market shifts and flips.

Structure is read on candle highs and lows only (never opens or closes), with no
classic indicators and no statistics. Objects are built in one pass over the bars,
and each is confirmed using only bars available up to its confirming bar. One
exception: the ``min_candles`` filter of ``compute_dealing_ranges`` (on by default,
``min_candles=2``) drops a range when the next event comes within ``min_candles``
bars, which uses later bars. ``drfast.causal_state``, the version the benchmark
uses, does not apply it.

Pipeline
--------
    OHLC  ->  swings + imbalances  ->  dealing ranges (bull/bear boxes)
          ->  events: MARKET SHIFT (continuation) / FLIP (reversal)

The module keeps the name it had in the research repository, where it also held an
entry model built on these events. That entry model is not part of this repository.

Quick use
---------
    from drlib.dr_entry import compute_dealing_ranges
    res = compute_dealing_ranges(df)   # df: open/high/low/close, DatetimeIndex
    res.ranges, res.shifts, res.flips
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import pandas as pd

Direction = Literal["bull", "bear"]


# =========================================================================== #
# 1. Structural primitives
# =========================================================================== #
@dataclass
class Swing:
    idx: int
    price: float
    kind: Literal["high", "low"]


@dataclass
class Imbalance:
    """3-candle imbalance (FVG), named by its MIDDLE candle.

    bull: low[i+1] > high[i-1]  -> zone [high[i-1], low[i+1]]
    bear: high[i+1] < low[i-1]  -> zone [high[i+1], low[i-1]]
    Known (confirmed) at i+1.
    """
    idx: int
    confirm_idx: int
    lower: float
    upper: float
    direction: Direction

    @property
    def mid(self) -> float:
        return (self.lower + self.upper) / 2.0


@dataclass
class DealingRange:
    direction: Direction
    start_idx: int              # anchor candle = box left edge & defining extreme
    origin_idx: int
    top: float
    bottom: float
    end_idx: int | None = None
    born_reason: str = "swing"  # 'swing' | 'market_shift' | 'flip'
    event_idx: int | None = None   # bar that created the range (shift / flip)
    disp: Imbalance | None = None  # market_shift: displacement imbalance
    expansions: list[tuple[int, float]] = field(default_factory=list)

    @property
    def eq(self) -> float:
        return (self.top + self.bottom) / 2.0


@dataclass
class DealingRangeResult:
    swings: list[Swing]
    imbalances: list[Imbalance]
    ranges: list[DealingRange]
    shifts: list[int]
    flips: list[int]


def find_swings(df: pd.DataFrame, window: int = 2) -> list[Swing]:
    """Fractal swing: high strictly above the `window` highs on each side (mirror
    for low). Confirmed `window` bars later."""
    highs = df["high"].to_numpy(); lows = df["low"].to_numpy()
    n = len(df); out: list[Swing] = []
    for i in range(window, n - window):
        if (highs[i] > highs[i - window:i]).all() and (highs[i] > highs[i + 1:i + window + 1]).all():
            out.append(Swing(i, float(highs[i]), "high"))
        if (lows[i] < lows[i - window:i]).all() and (lows[i] < lows[i + 1:i + window + 1]).all():
            out.append(Swing(i, float(lows[i]), "low"))
    return out


def find_imbalances(df: pd.DataFrame, min_size: float = 0.0) -> list[Imbalance]:
    highs = df["high"].to_numpy(); lows = df["low"].to_numpy()
    n = len(df); out: list[Imbalance] = []
    for i in range(1, n - 1):
        if lows[i + 1] > highs[i - 1] and (lows[i + 1] - highs[i - 1]) >= min_size:
            out.append(Imbalance(i, i + 1, float(highs[i - 1]), float(lows[i + 1]), "bull"))
        elif highs[i + 1] < lows[i - 1] and (lows[i - 1] - highs[i + 1]) >= min_size:
            out.append(Imbalance(i, i + 1, float(highs[i + 1]), float(lows[i - 1]), "bear"))
    return out


# =========================================================================== #
# 2. Dealing Range (highs/lows only)
# =========================================================================== #
def compute_dealing_ranges(
    df: pd.DataFrame, *, swing_window: int = 2, min_fvg: float = 0.0, min_candles: int = 2
) -> DealingRangeResult:
    """Single causal pass.

    Seed: first confirmed swing opens the first range (low -> bull, high -> bear).
    Expansion: a range only grows in its own direction.
    Re-delivery: a candle whose WICK reaches a prior same-direction imbalance
        (formed after the range origin) marks the pullback; the pullback EXTREME
        (running max/min of such candles) is the internal-liquidity anchor.
    Market shift: after the anchor, a NEW same-direction imbalance forms and
        price breaks the reference border (the extreme reached before that
        displacement) -> new same-direction range anchored at the pullback
        extreme; the old range's border freezes at the reference level.
    Flip: price breaks the far border -> opposite range anchored at the old
        range's extreme.
    """
    highs = df["high"].to_numpy(); lows = df["low"].to_numpy()
    n = len(df)
    swings = find_swings(df, window=swing_window)
    imbalances = find_imbalances(df, min_size=min_fvg)

    swing_confirm: dict[int, list[Swing]] = {}
    for s in swings:
        swing_confirm.setdefault(s.idx + swing_window, []).append(s)
    fvg_confirm: dict[int, list[Imbalance]] = {}
    for im in imbalances:
        fvg_confirm.setdefault(im.confirm_idx, []).append(im)

    ranges: list[DealingRange] = []; shifts: list[int] = []; flips: list[int] = []
    dr: DealingRange | None = None
    bull_fvgs: list[Imbalance] = []; bear_fvgs: list[Imbalance] = []
    int_low = int_low_idx = int_high = int_high_idx = None

    def open_range(direction, anchor_idx, top, bottom, reason, event_bar, disp=None):
        nonlocal dr, int_low, int_low_idx, int_high, int_high_idx
        if dr is not None:
            dr.end_idx = event_bar
        dr = DealingRange(direction, int(anchor_idx), int(anchor_idx), float(top), float(bottom),
                          born_reason=reason,
                          event_idx=int(event_bar) if reason != "swing" else None, disp=disp)
        ranges.append(dr)
        int_low = int_low_idx = int_high = int_high_idx = None

    for i in range(n):
        for im in fvg_confirm.get(i, []):
            (bull_fvgs if im.direction == "bull" else bear_fvgs).append(im)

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
            for fv in bull_fvgs:                       # re-delivery (wick only)
                if dr.origin_idx < fv.idx <= i - 2 and lows[i] <= fv.upper:
                    if int_low is None or lows[i] < int_low:
                        int_low, int_low_idx = float(lows[i]), i
                    break
            disp = None
            if int_low_idx is not None:
                for fv in bull_fvgs:
                    if int_low_idx < fv.idx <= i - 1:
                        disp = fv; break
            if disp is not None:
                ref_high = float(np.max(highs[dr.origin_idx:disp.idx]))
                if highs[i] > ref_high:                # MARKET SHIFT (bull continues)
                    dr.top = ref_high
                    shifts.append(i)
                    open_range("bull", int_low_idx, highs[i], int_low, "market_shift", i, disp)
                    continue
            if lows[i] < dr.bottom:                    # FLIP -> bear
                j = int(np.argmax(highs[dr.origin_idx:i + 1])) + dr.origin_idx
                flips.append(i)
                open_range("bear", j, highs[j], lows[i], "flip", i)
                continue
            if highs[i] > dr.top:
                dr.top = float(highs[i]); dr.expansions.append((i, dr.top))
        else:
            for fv in bear_fvgs:
                if dr.origin_idx < fv.idx <= i - 2 and highs[i] >= fv.lower:
                    if int_high is None or highs[i] > int_high:
                        int_high, int_high_idx = float(highs[i]), i
                    break
            disp = None
            if int_high_idx is not None:
                for fv in bear_fvgs:
                    if int_high_idx < fv.idx <= i - 1:
                        disp = fv; break
            if disp is not None:
                ref_low = float(np.min(lows[dr.origin_idx:disp.idx]))
                if lows[i] < ref_low:                  # MARKET SHIFT (bear continues)
                    dr.bottom = ref_low
                    shifts.append(i)
                    open_range("bear", int_high_idx, int_high, lows[i], "market_shift", i, disp)
                    continue
            if highs[i] > dr.top:                      # FLIP -> bull
                j = int(np.argmin(lows[dr.origin_idx:i + 1])) + dr.origin_idx
                flips.append(i)
                open_range("bull", j, highs[i], lows[j], "flip", i)
                continue
            if lows[i] < dr.bottom:
                dr.bottom = float(lows[i]); dr.expansions.append((i, dr.bottom))

    if dr is not None and dr.end_idx is None:
        dr.end_idx = n - 1

    if min_candles > 1 and len(ranges) > 1:            # drop one-candle ranges
        kept = []
        for k, r in enumerate(ranges):
            end = r.end_idx if r.end_idx is not None else n - 1
            if (end - r.start_idx) < min_candles and k < len(ranges) - 1:
                if ranges[k + 1].start_idx > r.start_idx:
                    ranges[k + 1].start_idx = r.start_idx
                if r.event_idx in shifts: shifts.remove(r.event_idx)
                if r.event_idx in flips: flips.remove(r.event_idx)
            else:
                kept.append(r)
        ranges = kept
    return DealingRangeResult(swings, imbalances, ranges, shifts, flips)


# =========================================================================== #
# 3. Helpers
# =========================================================================== #
def resample_ohlc(df: pd.DataFrame, rule: str) -> pd.DataFrame:
    h = pd.concat([df["open"].resample(rule).first(), df["high"].resample(rule).max(),
                   df["low"].resample(rule).min(), df["close"].resample(rule).last()], axis=1).dropna()
    h.columns = ["open", "high", "low", "close"]
    return h
