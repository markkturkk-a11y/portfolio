"""Reversal levels and market compression on top of the DR-Entry dealing range.

Three products, all built from structure only — no classic indicators, no statistics,
and every object stamped with the bar at which it became knowable, so a chart or a
filter can be rebuilt causally.

1. ``compute_reversal_levels`` — candidate turning levels BEFORE price gets there:
   the borders and equilibrium of live and frozen dealing ranges, plus equal highs
   and lows as external liquidity. Levels from M5/M15/H1/H4 that land on the same
   price are merged into a cluster whose strength is the number of timeframes that
   agreed.

2. ``score_reversal_events`` — what the turns that already happened were worth:
   for every market shift and flip, how deep the break went, whether a displacement
   imbalance carried it, how far price ran afterwards, and whether the broken border
   was reclaimed. Yields a true-reversal / false-break label.

3. ``compute_compression`` — consolidation, i.e. the market not trending. Two
   structural signatures, scored separately so the reason is never guessed:
     * sluggish inside one range — the borders stop moving, price sits near the
       0.5 and covers little ground relative to the range it is in;
     * border events with no imbalance — the range expands or flips, but no
       displacement gap forms, so the move carries no intent.

The dealing range is the DR-Entry engine (``dr_entry.compute_dealing_ranges``),
not the original one; see the package docstring for why they differ.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

import numpy as np
import pandas as pd

from .dr_entry import (
    DealingRange,
    DealingRangeResult,
    Imbalance,
    compute_dealing_ranges,
    find_imbalances,
    find_swings,
    resample_ohlc,
)

Side = Literal["resistance", "support", "mid"]
DEFAULT_TFS: tuple[str, ...] = ("15min", "1h", "4h")


# =========================================================================== #
# 1. Reversal levels
# =========================================================================== #
@dataclass(frozen=True)
class ReversalLevel:
    """One candidate turning level, stamped with when it became knowable."""

    price: float
    kind: str          # dr_top | dr_bottom | dr_eq | frozen_top | frozen_bottom | equal_highs | equal_lows
    tf: str            # 'base' for the input frame, else the resample rule
    side: Side
    born_idx: int      # bar of the BASE frame at which this level is first usable
    source_idx: int    # bar in its own frame that produced it


@dataclass(frozen=True)
class LevelCluster:
    """Levels from several timeframes that land on the same price."""

    price: float       # weighted centre
    lo: float
    hi: float
    side: Side
    strength: int      # number of DISTINCT timeframes agreeing
    tfs: tuple[str, ...]
    kinds: tuple[str, ...]
    born_idx: int      # the cluster exists only once its last member does
    members: tuple[ReversalLevel, ...]


def _equal_level_groups(
    prices: list[tuple[int, float]], tol: float
) -> list[tuple[list[int], float]]:
    """Group near-equal prices. Input is (idx, price); output (idxs, mean price)."""
    if not prices:
        return []
    order = sorted(prices, key=lambda p: p[1])
    groups: list[tuple[list[int], float]] = []
    cur_idx, cur_px = [order[0][0]], [order[0][1]]
    for idx, px in order[1:]:
        if px - cur_px[0] <= tol:
            cur_idx.append(idx); cur_px.append(px)
        else:
            groups.append((cur_idx, float(np.mean(cur_px))))
            cur_idx, cur_px = [idx], [px]
    groups.append((cur_idx, float(np.mean(cur_px))))
    return groups


def _levels_from_ranges(
    ranges: list[DealingRange], tf: str, born_of: callable, n_bars: int
) -> list[ReversalLevel]:
    out: list[ReversalLevel] = []
    for r in ranges:
        born = born_of(r.start_idx)
        if born is None:
            continue
        live = r.end_idx is None or r.end_idx >= n_bars - 1
        top_kind, bot_kind = ("dr_top", "dr_bottom") if live else ("frozen_top", "frozen_bottom")
        out.append(ReversalLevel(float(r.top), top_kind, tf, "resistance", born, int(r.start_idx)))
        out.append(ReversalLevel(float(r.bottom), bot_kind, tf, "support", born, int(r.start_idx)))
        out.append(ReversalLevel(float(r.eq), "dr_eq", tf, "mid", born, int(r.start_idx)))
    return out


def compute_reversal_levels(
    df: pd.DataFrame,
    *,
    tfs: tuple[str, ...] = DEFAULT_TFS,
    swing_window: int = 2,
    min_fvg: float = 0.0,
    tol: float = 0.0002,
    equal_tol: float | None = None,
    min_equal_touches: int = 2,
) -> tuple[list[ReversalLevel], list[LevelCluster]]:
    """Candidate reversal levels from the base frame plus every timeframe in `tfs`.

    `tol` is the price distance within which levels from different timeframes count
    as the same level. `equal_tol` (defaults to `tol`) is the tolerance for calling
    two swing extremes "equal" — the resting-liquidity case.

    Causality: a base-frame level is born when its range opens; a higher-timeframe
    level is born at the first base bar at or after that HTF bar CLOSES, so nothing
    is usable before the bar that produced it has finished.
    """
    df = df[["open", "high", "low", "close"]]
    n = len(df)
    levels: list[ReversalLevel] = []

    base = compute_dealing_ranges(df, swing_window=swing_window, min_fvg=min_fvg)
    levels += _levels_from_ranges(base.ranges, "base", lambda i: int(i), n)

    # external liquidity: two or more swing extremes at the same price
    etol = tol if equal_tol is None else equal_tol
    highs = [(s.idx, s.price) for s in base.swings if s.kind == "high"]
    lows = [(s.idx, s.price) for s in base.swings if s.kind == "low"]
    for pts, kind, side in ((highs, "equal_highs", "resistance"), (lows, "equal_lows", "support")):
        for idxs, px in _equal_level_groups(pts, etol):
            if len(idxs) < min_equal_touches:
                continue
            born = max(idxs) + swing_window          # the later swing must confirm first
            if born >= n:
                continue
            levels.append(ReversalLevel(px, kind, "base", side, born, max(idxs)))

    # higher timeframes, mapped back onto the base timeline at HTF bar close
    for rule in tfs:
        h = resample_ohlc(df, rule)
        if len(h) < 2 * swing_window + 3:
            continue
        hdr = compute_dealing_ranges(h, swing_window=swing_window, min_fvg=min_fvg)
        delta = pd.Timedelta(rule)
        closes = h.index + delta
        pos = df.index.searchsorted(closes, side="left")

        def born_of(j: int, _pos=pos, _n=n) -> int | None:
            if j >= len(_pos):
                return None
            p = int(_pos[j])
            return p if p < _n else None

        levels += _levels_from_ranges(hdr.ranges, rule, born_of, len(h))

    # cluster across timeframes
    clusters: list[LevelCluster] = []
    for side in ("resistance", "support", "mid"):
        side_levels = sorted([x for x in levels if x.side == side], key=lambda x: x.price)
        if not side_levels:
            continue
        bucket: list[ReversalLevel] = [side_levels[0]]
        for lv in side_levels[1:]:
            if lv.price - bucket[0].price <= tol:
                bucket.append(lv)
            else:
                clusters.append(_make_cluster(bucket, side))
                bucket = [lv]
        clusters.append(_make_cluster(bucket, side))
    clusters.sort(key=lambda c: (-c.strength, c.price))
    return levels, clusters


def _make_cluster(bucket: list[ReversalLevel], side: Side) -> LevelCluster:
    tfs = tuple(sorted({b.tf for b in bucket}))
    return LevelCluster(
        price=float(np.mean([b.price for b in bucket])),
        lo=float(min(b.price for b in bucket)),
        hi=float(max(b.price for b in bucket)),
        side=side,
        strength=len(tfs),
        tfs=tfs,
        kinds=tuple(sorted({b.kind for b in bucket})),
        born_idx=int(max(b.born_idx for b in bucket)),
        members=tuple(bucket),
    )


# =========================================================================== #
# 1b. Liquidity context across days (not re-seeded at midnight)
# =========================================================================== #
@dataclass(frozen=True)
class LiquidityLevel:
    """One level of resting liquidity, with the bar it was born and the bar it died.

    Unlike `compute_reversal_levels`, which is meant for a single session, this is
    built on a CONTINUOUS frame: the previous day's low is still liquidity today, and
    a weekly extreme is liquidity for as long as nobody has traded through it.
    """

    price: float
    kind: str          # pdh|pdl|pwh|pwl|equal_highs|equal_lows|swing_high|swing_low
    tf: str
    side: str          # resistance | support
    born_idx: int
    taken_idx: int | None = None      # first bar that traded through it

    @property
    def is_support(self) -> bool:
        return self.side == "support"


def liquidity_context(
    df: pd.DataFrame,
    *,
    swing_tfs: tuple[str, ...] = ("1h", "4h", "1D"),
    swing_window: int = 2,
    equal_tol_ratio: float = 0.5,
    min_equal: int = 2,
    base_swings: bool = False,
    sessions: bool = True,
    opens: bool = True,
    imbalances: bool = True,
    dr_borders: bool = True,
    disp_ratio: float = 0.5,
) -> list[LiquidityLevel]:
    """Every level of resting liquidity on a continuous frame, with its lifetime.

    Families, all causal:
      * previous day / week / month high and low, born when the new period opens;
      * Asian and London session high and low, born when the session closes;
      * midnight New York open and the weekly open;
      * equal highs and equal lows, two or more extremes within tolerance;
      * untaken swing extremes on every timeframe in `swing_tfs` (base-frame swings
        are off by default: on M5 they are 61% of all levels and live 42 minutes,
        so they drown every other family in a nearest-level search);
      * the 0.5 of unfilled significant imbalances, i.e. internal range liquidity;
      * the frozen borders and equilibrium of dealing ranges that have ended.

    A level dies at the first bar that trades through it, which is what collecting
    the stops behind it means.
    """
    df = df[["open", "high", "low", "close"]]
    H = df["high"].to_numpy(); L = df["low"].to_numpy()
    n = len(df)
    out: list[LiquidityLevel] = []

    def add(price, kind, tf, side, born):
        if born >= n:
            return
        if side == "resistance":
            hit = np.where(H[born + 1:] > price)[0]
        else:
            hit = np.where(L[born + 1:] < price)[0]
        taken = int(hit[0]) + born + 1 if len(hit) else None
        out.append(LiquidityLevel(float(price), kind, tf, side, int(born), taken))

    # --- previous day / week / month --------------------------------------
    for rule, (hk, lk) in (("1D", ("pdh", "pdl")), ("1W", ("pwh", "pwl")),
                           ("1ME", ("pmh", "pml"))):
        g = resample_ohlc(df, rule)
        pos = df.index.searchsorted(g.index, side="left")
        for j in range(1, len(g)):
            born = int(pos[j])
            add(float(g["high"].iloc[j - 1]), hk, rule, "resistance", born)
            add(float(g["low"].iloc[j - 1]), lk, rule, "support", born)

    # --- equal extremes on the base frame --------------------------------
    sw = find_swings(df, window=swing_window)
    hi = [(x.idx, x.price) for x in sw if x.kind == "high"]
    lo = [(x.idx, x.price) for x in sw if x.kind == "low"]
    for pts, kind, side in ((hi, "equal_highs", "resistance"), (lo, "equal_lows", "support")):
        for idxs, px in _equal_level_groups(
                pts, equal_tol_ratio * float((H - L).mean())):
            if len(idxs) < min_equal:
                continue
            add(px, kind, "base", side, max(idxs) + swing_window)

    # --- sessions: Asian and London ranges, born at session close ---------
    if sessions:
        ny = df.index.tz_convert("America/New_York")
        hh = ny.hour
        for name, lo_h, hi_h in (("asia", 20, 24), ("london", 2, 5)):
            mask = (hh >= lo_h) & (hh < hi_h) if lo_h < hi_h else ((hh >= lo_h) | (hh < hi_h))
            grp = (ny.normalize().astype("int64") + (hh >= lo_h).astype("int64") * 0)
            key = pd.Series(ny.normalize(), index=range(n))[mask.nonzero()[0]]
            sel = np.where(mask)[0]
            if not len(sel):
                continue
            bounds = np.where(np.diff(sel) > 1)[0]
            blocks = np.split(sel, bounds + 1)
            for blk in blocks:
                if len(blk) < 6:
                    continue
                end = int(blk[-1]) + 1
                add(float(H[blk].max()), f"{name}_high", "session", "resistance", end)
                add(float(L[blk].min()), f"{name}_low", "session", "support", end)

    # --- opens: midnight New York and the weekly open ---------------------
    if opens:
        ny = df.index.tz_convert("America/New_York")
        newday = np.where(np.diff(ny.normalize().astype("int64")) != 0)[0] + 1
        for j in newday:
            px = float(df["open"].to_numpy()[j])
            add(px, "midnight_open", "1D", "resistance", int(j))
            add(px, "midnight_open", "1D", "support", int(j))
        wk = np.where(np.diff(df.index.to_period("W").astype(str).factorize()[0]) != 0)[0] + 1
        for j in wk:
            px = float(df["open"].to_numpy()[j])
            add(px, "weekly_open", "1W", "resistance", int(j))
            add(px, "weekly_open", "1W", "support", int(j))

    # --- internal liquidity: the 0.5 of unfilled significant imbalances ----
    if imbalances:
        for im in find_imbalances(df, 0.0):
            if (im.upper - im.lower) < disp_ratio * _bar_range_mean(df, im.idx):
                continue
            ce = (im.upper + im.lower) / 2.0
            add(ce, "fvg_ce", "base",
                "support" if im.direction == "bull" else "resistance", im.confirm_idx)

    # --- frozen dealing-range borders and equilibrium ----------------------
    if dr_borders:
        drr = compute_dealing_ranges(df, swing_window=swing_window, min_fvg=0.0)
        for rg in drr.ranges:
            if rg.end_idx is None:
                continue
            add(rg.top, "dr_top", "base", "resistance", int(rg.end_idx))
            add(rg.bottom, "dr_bottom", "base", "support", int(rg.end_idx))
            add(rg.eq, "dr_eq", "base", "resistance", int(rg.end_idx))
            add(rg.eq, "dr_eq", "base", "support", int(rg.end_idx))

    # --- untaken swing extremes, by timeframe ------------------------------
    if base_swings:
        for x in sw:
            add(x.price, "swing_high" if x.kind == "high" else "swing_low", "base",
                "resistance" if x.kind == "high" else "support", x.idx + swing_window)
    if True:
        for rule in swing_tfs:
            g = resample_ohlc(df, rule)
            if len(g) < 2 * swing_window + 2:
                continue
            closes = g.index + pd.Timedelta(rule)
            pos = df.index.searchsorted(closes, side="left")
            for x in find_swings(g, window=swing_window):
                j = x.idx + swing_window
                if j >= len(pos):
                    continue
                add(x.price, "swing_high" if x.kind == "high" else "swing_low", rule,
                    "resistance" if x.kind == "high" else "support", int(pos[j]))
    return out


def levels_alive_at(levels: list[LiquidityLevel], idx: int) -> list[LiquidityLevel]:
    """Levels already born by `idx` and not yet traded through."""
    return [lv for lv in levels
            if lv.born_idx <= idx and (lv.taken_idx is None or lv.taken_idx > idx)]


# =========================================================================== #
# 2. Scoring the reversals that already happened
# =========================================================================== #
@dataclass
class ReversalEvent:
    idx: int
    kind: str                     # market_shift | flip
    direction: str                # direction of the NEW range
    broken_border: float
    range_height: float
    break_depth_frac: float       # how far past the border, in range heights
    had_displacement: bool        # an imbalance carried the break
    follow_through_frac: float    # best excursion after the event, in range heights
    adverse_frac: float           # worst excursion against it, in range heights
    reclaimed_after: int | None   # bars until the border was traded back through
    label: str                    # true | false | open


def _bar_range_mean(df: pd.DataFrame, idx: int, lookback: int = 20) -> float:
    a = max(0, idx - lookback + 1)
    rng = (df["high"].to_numpy()[a:idx + 1] - df["low"].to_numpy()[a:idx + 1])
    return float(rng.mean()) if len(rng) else 0.0


def _displacement_at(
    df: pd.DataFrame,
    imbalances: list[Imbalance],
    idx: int,
    direction: str,
    *,
    slack: int = 1,
    disp_ratio: float = 0.5,
    disp_lookback: int = 20,
) -> bool:
    """Was the break carried by a real displacement gap?

    With ``min_fvg=0`` the dealing range counts half-pip gaps as imbalances, which on
    M5 exist almost everywhere — testing for "any imbalance" would be true by default
    and say nothing. A gap counts as displacement only when it is at least
    ``disp_ratio`` of the recent average bar range, the same convention the sniper
    entry model uses.
    """
    want = "bull" if direction == "bull" else "bear"
    floor = disp_ratio * _bar_range_mean(df, idx, disp_lookback)
    for im in imbalances:
        if im.direction != want or abs(im.idx - idx) > slack:
            continue
        if (im.upper - im.lower) >= floor:
            return True
    return False


def score_reversal_events(
    df: pd.DataFrame,
    dr: DealingRangeResult | None = None,
    *,
    swing_window: int = 2,
    min_fvg: float = 0.0,
    horizon: int = 24,
    true_follow_through: float = 0.5,
    reclaim_margin: float = 0.1,
    disp_ratio: float = 0.5,
) -> list[ReversalEvent]:
    """Rate every market shift and flip after the fact.

    `horizon` bars after the event decide the label: a break that runs at least
    `true_follow_through` of the old range height without the border being reclaimed
    is a true reversal; a border reclaimed inside the horizon is a false break.
    Events with less than `horizon` bars left are labelled ``open``.

    A reclaim needs `reclaim_margin` of the range height BEYOND the border, not a
    touch: right after a break the border is one tick away, so a touch-based test
    would call almost every break false and carry no information.
    """
    df = df[["open", "high", "low", "close"]]
    if dr is None:
        dr = compute_dealing_ranges(df, swing_window=swing_window, min_fvg=min_fvg)
    H = df["high"].to_numpy(); L = df["low"].to_numpy()
    n = len(df)
    prev_by_start = {r.start_idx: r for r in dr.ranges}
    out: list[ReversalEvent] = []

    for k, r in enumerate(dr.ranges):
        if r.event_idx is None or r.born_reason == "swing":
            continue
        i = int(r.event_idx)
        old = dr.ranges[k - 1] if k > 0 else None
        if old is None:
            continue
        height = float(old.top - old.bottom)
        if height <= 0:
            continue
        up = r.direction == "bull"
        border = float(old.top if up else old.bottom)
        depth = (float(H[i]) - border) if up else (border - float(L[i]))

        disp = _displacement_at(df, dr.imbalances, i, r.direction, disp_ratio=disp_ratio)
        if r.disp is not None and not disp:
            disp = (r.disp.upper - r.disp.lower) >= disp_ratio * _bar_range_mean(df, i)

        end = min(n, i + 1 + horizon)
        fwd_h, fwd_l = H[i + 1:end], L[i + 1:end]
        if len(fwd_h) == 0:
            ft = adv = 0.0
            reclaimed = None
            label = "open"
        else:
            ft = (float(fwd_h.max()) - border) if up else (border - float(fwd_l.min()))
            adv = (border - float(fwd_l.min())) if up else (float(fwd_h.max()) - border)
            margin = reclaim_margin * height
            back = (np.where(fwd_l < border - margin)[0] if up
                    else np.where(fwd_h > border + margin)[0])
            reclaimed = int(back[0]) + 1 if len(back) else None
            if end - (i + 1) < horizon:
                label = "open"
            elif reclaimed is not None:
                label = "false"
            elif ft / height >= true_follow_through:
                label = "true"
            else:
                label = "false"

        out.append(ReversalEvent(
            idx=i, kind=r.born_reason, direction=r.direction,
            broken_border=border, range_height=height,
            break_depth_frac=round(depth / height, 4),
            had_displacement=bool(disp),
            follow_through_frac=round(ft / height, 4),
            adverse_frac=round(adv / height, 4),
            reclaimed_after=reclaimed, label=label,
        ))
    return out


# =========================================================================== #
# 3a. Internal accumulation range (consolidation inside the range)
# =========================================================================== #
@dataclass(frozen=True)
class InternalRange:
    """A smaller range built INSIDE the dealing range while liquidity accumulates.

    The signature the trader described: price stops progressing, prints long shadows
    on both sides, and carves a box inside the parent range. It need not sit at the
    parent's 0.5 — the common case is a box pressed against one border, which is
    exactly where the resting liquidity is being built.
    """

    start_idx: int
    end_idx: int
    top: float
    bottom: float
    touches_top: int
    touches_bottom: int
    wick_ratio: float       # mean share of each bar that is shadow, not body
    drift_frac: float       # net close-to-close move over the box, in box heights
    span_frac: float        # box height as a share of the parent dealing range
    quality: float          # 0..1


def _window_stats(df: pd.DataFrame, a: int, b: int, touch_tol: float) -> dict:
    g = df.iloc[a:b + 1]
    H = g["high"].to_numpy(); L = g["low"].to_numpy()
    O = g["open"].to_numpy(); C = g["close"].to_numpy()
    top, bot = float(H.max()), float(L.min())
    span = top - bot
    if span <= 0:
        return {}
    tol = touch_tol * span
    bar = H - L
    wick = (bar - np.abs(C - O)) / np.where(bar > 0, bar, 1.0)
    return {
        "top": top, "bottom": bot, "span": span,
        "touch_top": int((H >= top - tol).sum()),
        "touch_bot": int((L <= bot + tol).sum()),
        "wick": float(wick.mean()),
        "drift": float(abs(C[-1] - C[0]) / span),
    }


def compute_internal_ranges(
    df: pd.DataFrame,
    dr: DealingRangeResult | None = None,
    *,
    swing_window: int = 2,
    min_fvg: float = 0.0,
    min_len: int = 12,
    max_len: int = 60,
    # Thresholds sit just inside the reference case the trader pointed at
    # (EURUSD M5 2026-03-10, bars 94-120: span 0.48 of the range, 3 touches each
    # side, wick 0.60, drift 0.35). Looser values flag most of the session —
    # at wick>=0.50 / 2 touches the detector covered 61% of every day.
    max_span_frac: float = 0.55,
    min_touches: int = 3,
    touch_tol: float = 0.15,
    min_wick: float = 0.55,
    max_drift: float = 0.40,
    min_quality: float = 0.25,
) -> list[InternalRange]:
    """Find accumulation boxes inside the dealing range.

    A window [i-L+1 .. i] qualifies when all four hold:
      * it fits inside the parent range — height <= ``max_span_frac`` of it;
      * both its own edges are DEFENDED — at least ``min_touches`` bars reach within
        ``touch_tol`` of the top and of the bottom, so it is a range, not a drift;
      * the bars are mostly shadow — mean wick share >= ``min_wick``, i.e. both sides
        are being rejected;
      * nothing is achieved — net close-to-close move <= ``max_drift`` of the height.

    Only bar `i` and earlier are used, and a box is declared only after ``min_len``
    of its bars exist, so a box is never known before it has actually held.
    Overlapping detections are merged and their edges recomputed over the union.
    """
    df = df[["open", "high", "low", "close"]]
    if dr is None:
        dr = compute_dealing_ranges(df, swing_window=swing_window, min_fvg=min_fvg)
    n = len(df)

    height = np.full(n, np.nan)
    for r in dr.ranges:
        a = int(r.start_idx); b = int(min(r.end_idx if r.end_idx is not None else n - 1, n - 1))
        if b >= a:
            height[a:b + 1] = r.top - r.bottom

    lens = sorted({max(min_len, int(round(min_len * (1.5 ** k)))) for k in range(6)} | {max_len})
    lens = [L for L in lens if min_len <= L <= max_len]

    hits: list[tuple[int, int, dict]] = []
    for i in range(min_len - 1, n):
        h = height[i]
        if not np.isfinite(h) or h <= 0:
            continue
        best = None
        for L in lens:                        # longest qualifying window wins
            a = i - L + 1
            if a < 0:
                continue
            st = _window_stats(df, a, i, touch_tol)
            if not st:
                continue
            if (st["span"] / h <= max_span_frac
                    and st["touch_top"] >= min_touches and st["touch_bot"] >= min_touches
                    and st["wick"] >= min_wick and st["drift"] <= max_drift):
                best = (a, i, st)
        if best is not None:
            hits.append(best)
    if not hits:
        return []

    # Merge only while the UNION still satisfies the criteria. Chaining overlapping
    # detections blindly grows a box past its own limits — it ends up wider than the
    # parent range it was supposed to sit inside.
    def _ok(a: int, b: int) -> bool:
        st = _window_stats(df, a, b, touch_tol)
        h = height[b] if np.isfinite(height[b]) else 0.0
        return bool(st and h > 0
                    and st["span"] / h <= max_span_frac
                    and st["touch_top"] >= min_touches and st["touch_bot"] >= min_touches
                    and st["wick"] >= min_wick and st["drift"] <= max_drift)

    merged: list[list[int]] = []
    for a, b, _st in hits:
        if merged and a <= merged[-1][1] + 1:
            na, nb = min(merged[-1][0], a), max(merged[-1][1], b)
            if _ok(na, nb):
                merged[-1] = [na, nb]
                continue
        merged.append([a, b])

    out: list[InternalRange] = []
    for a, b in merged:  # noqa: B007 — filtered below
        st = _window_stats(df, a, b, touch_tol)
        if not st:
            continue
        h = height[b] if np.isfinite(height[b]) else st["span"]
        sf = st["span"] / h if h > 0 else 1.0
        q = float(np.clip(
            0.4 * (1 - min(sf, max_span_frac) / max_span_frac)
            + 0.3 * (st["wick"] - min_wick) / max(1e-9, 1 - min_wick)
            + 0.3 * (1 - min(st["drift"], max_drift) / max_drift), 0.0, 1.0))
        out.append(InternalRange(a, b, st["top"], st["bottom"], st["touch_top"],
                                 st["touch_bot"], round(st["wick"], 3),
                                 round(st["drift"], 3), round(sf, 3), round(q, 3)))

    # Several windows over the same stretch each qualify on their own; keep the best
    # box per stretch rather than a pile of near-duplicates. Greedy by quality, then
    # by length, dropping anything that overlaps an already accepted box.
    chosen: list[InternalRange] = []
    out = [ir for ir in out if ir.quality >= min_quality]
    for ir in sorted(out, key=lambda x: (-x.quality, -(x.end_idx - x.start_idx))):
        if any(not (ir.end_idx < c.start_idx or ir.start_idx > c.end_idx) for c in chosen):
            continue
        chosen.append(ir)
    return sorted(chosen, key=lambda x: x.start_idx)


# =========================================================================== #
# 3b. Consolidation bounded by liquidity pools (ICT logic)
# =========================================================================== #
@dataclass(frozen=True)
class LiquidityPool:
    """Equal extremes stacked at one price: resting stops, and a range boundary.

    The level is the EXTREME of the cluster, because that is what price must take
    out to collect the stops behind it.
    """

    side: str                      # 'buy'  = equal highs above, 'sell' = equal lows below
    level: float
    touches: int
    swing_idxs: tuple[int, ...]
    known_idx: int                 # first bar at which the pool is knowable


@dataclass
class Consolidation:
    """Price held between a live buy-side pool above and a live sell-side pool below."""

    start_idx: int                 # where the structure began (first swing of the earlier pool)
    known_idx: int                 # when it could first be KNOWN (both pools confirmed)
    end_idx: int | None            # the sweep bar; None while live
    top: float
    bottom: float
    pool_top: LiquidityPool
    pool_bottom: LiquidityPool
    swept_side: str | None = None  # 'buy' | 'sell'
    outcome: str = "live"          # live | turtle_soup | expansion | unresolved | broken_by_impulse
    follow_frac: float = 0.0       # move BEYOND the level after the sweep, in range heights
    revert_frac: float = 0.0       # return back inside, in range heights

    @property
    def bars(self) -> int:
        return (self.end_idx if self.end_idx is not None else self.start_idx) - self.start_idx + 1

    @property
    def height(self) -> float:
        return self.top - self.bottom


def _pool_from(swings: list[tuple[int, float]], side: str, tol: float,
               min_touches: int, swing_window: int) -> LiquidityPool | None:
    """Cluster the most recent extremes and return the pool they form, if any.

    Anchored on the LATEST extreme: that is the one defending the level now. Older
    extremes join it while they sit within `tol`.
    """
    if not swings:
        return None
    anchor_idx, anchor_px = swings[-1]
    members = [(i, px) for i, px in swings if abs(px - anchor_px) <= tol]
    if len(members) < min_touches:
        return None
    level = max(px for _i, px in members) if side == "buy" else min(px for _i, px in members)
    return LiquidityPool(side=side, level=float(level), touches=len(members),
                         swing_idxs=tuple(i for i, _px in members),
                         known_idx=max(i for i, _px in members) + swing_window)


def compute_consolidations(
    df: pd.DataFrame,
    *,
    swing_window: int = 2,
    equal_tol_ratio: float = 0.5,
    equal_tol_abs: float | None = None,
    min_touches: int = 2,
    pool_lookback: int = 120,
    resolve_window: int = 24,
    resolve_frac: float = 0.5,
    disp_ratio: float = 0.5,
    disp_run: int = 2,
    disp_run_gap: int = 6,
) -> list[Consolidation]:
    """Consolidations bounded by liquidity, after ICT's reading of a range.

    A consolidation is alive at a bar when a buy-side pool sits above price, a
    sell-side pool sits below it, and neither has been taken. It ends the moment one
    is swept, by a WICK through the level, which is what a stop run looks like.

    An impulse cannot be a boundary. When `disp_run` or more significant imbalances
    of the SAME direction form within `disp_run_gap` bars of each other, that is a
    displacement leg: the extremes it created, and those it left behind, are not
    resting liquidity but the start and end of a move. Every extreme up to the end of
    such a leg is discarded and the range is measured only from what forms after it.

    There is no volatility threshold anywhere: a trending leg cannot qualify, because
    moving is exactly how it takes its pools out. `equal_tol_ratio` is the only
    judgement call, the price distance at which two extremes count as equal, measured
    in units of the recent average bar range (`equal_tol_abs` overrides it with a
    fixed price distance).

    After the sweep the break is classified over `resolve_window` bars:
      * ``turtle_soup`` — price came back `resolve_frac` of the range height into it
        and displaced the other way;
      * ``expansion``  — it carried `resolve_frac` beyond the level and did not come
        back that far;
      * ``unresolved`` — neither, or the data ran out.
    """
    df = df[["open", "high", "low", "close"]]
    H = df["high"].to_numpy(); L = df["low"].to_numpy()
    n = len(df)
    swings = find_swings(df, window=swing_window)
    imbalances = find_imbalances(df, min_size=0.0)

    highs_by_conf: dict[int, list[tuple[int, float]]] = {}
    lows_by_conf: dict[int, list[tuple[int, float]]] = {}
    for sw in swings:
        tgt = highs_by_conf if sw.kind == "high" else lows_by_conf
        tgt.setdefault(sw.idx + swing_window, []).append((sw.idx, sw.price))

    # bars at which a displacement leg has just been confirmed
    sig = [im for im in imbalances
           if (im.upper - im.lower) >= disp_ratio * _bar_range_mean(df, im.idx)]
    impulse_end = np.zeros(n, dtype=bool)
    chain: list = []
    for im in sig:
        if chain and im.direction == chain[-1].direction and im.idx - chain[-1].idx <= disp_run_gap:
            chain.append(im)
        else:
            chain = [im]
        if len(chain) >= disp_run and 0 <= im.confirm_idx < n:
            impulse_end[im.confirm_idx] = True

    hi_swings: list[tuple[int, float]] = []
    lo_swings: list[tuple[int, float]] = []
    out: list[Consolidation] = []
    active: Consolidation | None = None

    for i in range(n):
        for s_ in highs_by_conf.get(i, []):
            hi_swings.append(s_)
        for s_ in lows_by_conf.get(i, []):
            lo_swings.append(s_)

        # Liquidity resting above a high is CONSUMED the moment price trades through
        # it. A taken extreme is no longer a boundary, so it leaves the pool pile —
        # otherwise the same swept range re-forms on the very next bar, for ever.
        hi_swings = [(j, px) for j, px in hi_swings if px > H[i]]
        lo_swings = [(j, px) for j, px in lo_swings if px < L[i]]

        # An impulse resets the field: nothing it created or left behind counts as a
        # range boundary, so the consolidation is measured from after the leg.
        if impulse_end[i]:
            hi_swings = [(j, px) for j, px in hi_swings if j > i]
            lo_swings = [(j, px) for j, px in lo_swings if j > i]
            if active is not None:
                active.end_idx, active.swept_side = i, None
                out.append(active); active = None

        if active is not None:                      # does the live range survive this bar?
            if H[i] > active.top:
                active.end_idx, active.swept_side = i, "buy"
                out.append(active); active = None
            elif L[i] < active.bottom:
                active.end_idx, active.swept_side = i, "sell"
                out.append(active); active = None
            else:
                continue

        tol = equal_tol_abs if equal_tol_abs is not None else \
            equal_tol_ratio * _bar_range_mean(df, i)
        if tol <= 0:
            continue
        recent_hi = [(j, px) for j, px in hi_swings if j > i - pool_lookback]
        recent_lo = [(j, px) for j, px in lo_swings if j > i - pool_lookback]
        top_pool = _pool_from(recent_hi, "buy", tol, min_touches, swing_window)
        bot_pool = _pool_from(recent_lo, "sell", tol, min_touches, swing_window)
        if top_pool is None or bot_pool is None:
            continue
        if top_pool.known_idx > i or bot_pool.known_idx > i:
            continue
        if not (bot_pool.level < H[i] and L[i] < top_pool.level):
            continue                                # price must be BETWEEN the pools
        if top_pool.level <= bot_pool.level:
            continue
        start = min(min(top_pool.swing_idxs), min(bot_pool.swing_idxs))
        active = Consolidation(start_idx=start, known_idx=i, end_idx=None,
                               top=top_pool.level, bottom=bot_pool.level,
                               pool_top=top_pool, pool_bottom=bot_pool)

    if active is not None:
        out.append(active)

    for c in out:                                   # classify each sweep
        if c.end_idx is None:
            c.outcome = "live"
            continue
        e = c.end_idx
        b = min(n, e + 1 + resolve_window)
        if b <= e + 1:
            c.outcome = "unresolved"
            continue
        # Measure both directions after the sweep, in range heights. A brief dip back
        # inside is normal and says nothing; what matters is how far price committed.
        if c.swept_side is None:          # interrupted by an impulse, not by a sweep
            c.outcome = "broken_by_impulse"
            continue
        up = c.swept_side == "buy"
        h = max(c.height, 1e-9)
        level = c.top if up else c.bottom
        fwd = (float(H[e:b].max()) - level) / h if up else (level - float(L[e:b].min())) / h
        rev = (level - float(L[e:b].min())) / h if up else (float(H[e:b].max()) - level) / h
        want = "bear" if up else "bull"
        disp_back = any(_displacement_at(df, imbalances, j, want, disp_ratio=disp_ratio)
                        for j in range(e, b))
        c.follow_frac, c.revert_frac = round(fwd, 3), round(rev, 3)
        # A reversal of a whole range height needs no corroboration: the rejection is
        # the price action itself. Displacement is only asked for in the marginal band.
        if rev >= 1.0 or (rev >= resolve_frac and disp_back):
            c.outcome = "turtle_soup"          # liquidity swept, then reversed
        elif fwd >= resolve_frac and rev < resolve_frac:
            c.outcome = "expansion"            # the breakout worked as a springboard
        else:
            c.outcome = "unresolved"
    return out


# =========================================================================== #
# 3. Compression (consolidation)
# =========================================================================== #
@dataclass
class CompressionResult:
    score: np.ndarray            # 0..1 per bar
    flag: np.ndarray             # bool per bar
    reason: np.ndarray           # object: 'sluggish' | 'no_imbalance' | ''
    span_frac: np.ndarray        # ground covered / height of the range price is in
    near_mid_frac: np.ndarray    # share of the window spent around the WINDOW's own centre
    stale_frac: np.ndarray       # share of the window with no border move
    no_imb_frac: np.ndarray      # count of significant imbalances in the lookback
    segments: list[tuple[int, int]] = field(default_factory=list)

    def as_frame(self, index: pd.Index) -> pd.DataFrame:
        return pd.DataFrame({
            "compression": self.score, "compressed": self.flag, "reason": self.reason,
            "span_frac": self.span_frac, "near_mid_frac": self.near_mid_frac,
            "stale_frac": self.stale_frac, "no_imb_frac": self.no_imb_frac,
        }, index=index)


def compute_compression(
    df: pd.DataFrame,
    dr: DealingRangeResult | None = None,
    *,
    swing_window: int = 2,
    min_fvg: float = 0.0,
    window: int = 24,
    eq_band: float = 0.25,
    # Reference levels: each raw feature is turned into "how far above TYPICAL is
    # this", because every one of them is high most of the time. Measured on EURUSD
    # M5 (March 2026, per-day ranges): span 0.83, near-eq 0.58, stale 0.83, and
    # no-imbalance 0.71 at the median. Retune per instrument and timeframe.
    span_ref: float = 0.85,
    eq_ref: float = 0.60,
    stale_ref: float = 0.85,
    max_imb: float = 2.0,      # this many significant imbalances in the window drive the feature to zero
    min_events: int = 3,
    event_lookback: int = 48,
    threshold: float = 0.6,
    min_run: int = 3,
    disp_ratio: float = 0.5,
    max_drift: float = 0.40,   # net progress over the window, in window spans
    internal: list[InternalRange] | None = None,
) -> CompressionResult:
    """Score consolidation per bar, causally.

    Sluggish signature, measured inside whichever range the bar belongs to:
      * `span_frac` — the ground the last `window` bars actually covered, divided by
        the height of that range. Little ground covered inside a wide range is
        compression; the same travel inside a narrow range is not.
      * `near_eq_frac` — share of that window closing within `eq_band` of the 0.5.
      * `stale_frac` — share of that window in which neither border moved.

    No-imbalance signature:
      * `no_imb_frac` — how many SIGNIFICANT imbalances formed in the last
        `event_lookback` bars while the border was moving. Zero gaps means the range
        widens or turns without intent; `max_imb` of them cancels the signature.

    Internal-range signature:
      * bars covered by an accumulation box from ``compute_internal_ranges`` — a
        defended sub-range with two-sided shadows and no net progress. Pass the boxes
        in via `internal`, or leave it None to have them computed here.

    The signatures are scored apart and the largest one wins, so `reason` always
    names the signature that actually fired rather than a blended number.

    Over the two rolling signatures sits a veto: if price made net progress across
    the window — close-to-close move above `max_drift` of the window's own span —
    a trending leg cannot be consolidation, whatever those signatures say. A detected
    accumulation box is exempt: it measures drift over its own extent, which is the
    honest span, while this fixed window also covers the move that preceded it.
    """
    df = df[["open", "high", "low", "close"]]
    if dr is None:
        dr = compute_dealing_ranges(df, swing_window=swing_window, min_fvg=min_fvg)
    n = len(df)
    H = df["high"].to_numpy(); L = df["low"].to_numpy(); C = df["close"].to_numpy()

    # per-bar view of the active range
    top = np.full(n, np.nan); bot = np.full(n, np.nan)
    moved = np.zeros(n, dtype=bool)          # a border moved on this bar
    for r in dr.ranges:
        a = int(r.start_idx); b = int(r.end_idx if r.end_idx is not None else n - 1)
        b = min(b, n - 1)
        if b < a:
            continue
        top[a:b + 1] = r.top; bot[a:b + 1] = r.bottom
        moved[a] = True
        for idx, _px in r.expansions:
            if 0 <= idx < n:
                moved[idx] = True
    height = top - bot
    eq = (top + bot) / 2.0

    # border events and whether an imbalance went with them
    # only a gap worth calling displacement counts; see _displacement_at
    imb_idx = np.zeros(n, dtype=bool)
    for im in dr.imbalances:
        j = im.confirm_idx
        if 0 <= j < n and (im.upper - im.lower) >= disp_ratio * _bar_range_mean(df, j):
            imb_idx[j] = True
    events = np.where(moved)[0]
    ev_no_imb = np.array(
        [not imb_idx[max(0, i - 1):min(n, i + 2)].any() for i in events], dtype=bool
    ) if len(events) else np.zeros(0, dtype=bool)

    span_frac = np.full(n, np.nan)
    near_mid = np.full(n, np.nan)
    stale = np.full(n, np.nan)
    no_imb = np.full(n, np.nan)
    score = np.zeros(n)
    reason = np.array([""] * n, dtype=object)

    if internal is None:
        internal = compute_internal_ranges(df, dr, swing_window=swing_window, min_fvg=min_fvg)
    s_box = np.zeros(n)
    for ir in internal:                       # a detected box always clears the gate
        s_box[ir.start_idx:ir.end_idx + 1] = 0.60 + 0.40 * ir.quality

    for i in range(n):
        h = height[i]
        if not np.isfinite(h) or h <= 0:
            continue
        a = max(0, i - window + 1)
        span = float(H[a:i + 1].max() - L[a:i + 1].min())
        span_frac[i] = span / h
        # against the WINDOW's own centre, not the range equilibrium: consolidation
        # does not have to sit at the 0.5 — pressed against a border is the common
        # case, and that is exactly where resting liquidity gets built
        mid_w = (float(H[a:i + 1].max()) + float(L[a:i + 1].min())) / 2.0
        near_mid[i] = float(np.mean(np.abs(C[a:i + 1] - mid_w) <= eq_band * span))
        stale[i] = float(1.0 - np.mean(moved[a:i + 1]))

        s_span = float(np.clip((span_ref - span_frac[i]) / span_ref, 0.0, 1.0))
        s_eq = float(np.clip((near_mid[i] - eq_ref) / max(1e-9, 1.0 - eq_ref), 0.0, 1.0))
        s_stale = float(np.clip((stale[i] - stale_ref) / max(1e-9, 1.0 - stale_ref), 0.0, 1.0))
        s_sluggish = 0.5 * s_span + 0.3 * s_eq + 0.2 * s_stale

        lo = i - event_lookback
        sel = (events <= i) & (events > lo)
        # Count the imbalances themselves, not the share of border events that lack
        # one. In a trend the border is extended by almost EVERY bar while a gap
        # forms on only a few, so the per-event share runs to 1.0 and the signature
        # fired hardest exactly where it should not.
        n_imb = int(imb_idx[max(0, lo + 1):i + 1].sum())
        if sel.sum() >= min_events:
            no_imb[i] = float(n_imb)
            s_noimb = float(np.clip(1.0 - n_imb / max(1e-9, max_imb), 0.0, 1.0))
        else:
            s_noimb = 0.0

        # Veto on net progress. It applies to the two rolling signatures only: a
        # detected box already proved it has no drift ACROSS ITS OWN SPAN, whereas
        # this fixed window straddles whatever preceded the box and would veto it
        # on the strength of the move that built it.
        # Compare the AVERAGE of the window's first quarter against its last, not
        # two single closes: a close-to-close measure hangs on two candles and one
        # wiggle flips it across the threshold, chopping a single episode into
        # three-bar fragments.
        q = max(2, (i - a + 1) // 4)
        drift_w = abs(float(C[i - q + 1:i + 1].mean()) - float(C[a:a + q].mean())) / max(1e-12, span)
        if drift_w > max_drift:
            s_sluggish = s_noimb = 0.0
        cand = ((s_box[i], "internal_range"), (s_noimb, "no_imbalance"), (s_sluggish, "sluggish"))
        score[i], reason[i] = max(cand, key=lambda t: t[0])

    flag = score >= threshold
    if min_run > 1:                       # drop one-bar flickers
        out = np.zeros(n, dtype=bool)
        i = 0
        while i < n:
            if flag[i]:
                j = i
                while j + 1 < n and flag[j + 1]:
                    j += 1
                if j - i + 1 >= min_run:
                    out[i:j + 1] = True
                i = j + 1
            else:
                i += 1
        flag = out
    reason = np.where(flag, reason, "")

    segments: list[tuple[int, int]] = []
    i = 0
    while i < n:
        if flag[i]:
            j = i
            while j + 1 < n and flag[j + 1]:
                j += 1
            segments.append((i, j)); i = j + 1
        else:
            i += 1

    return CompressionResult(score, flag, reason, span_frac, near_mid, stale, no_imb, segments)


# =========================================================================== #
# convenience
# =========================================================================== #
@dataclass
class StructureResult:
    df: pd.DataFrame
    dr: DealingRangeResult
    levels: list[ReversalLevel]
    clusters: list[LevelCluster]
    events: list[ReversalEvent]
    compression: CompressionResult
    internal: list[InternalRange] = field(default_factory=list)
    consolidations: list[Consolidation] = field(default_factory=list)

    def clusters_frame(self) -> pd.DataFrame:
        return pd.DataFrame([{
            "price": c.price, "side": c.side, "strength": c.strength,
            "tfs": "+".join(c.tfs), "kinds": "+".join(c.kinds),
            "born_ts": self.df.index[c.born_idx],
        } for c in self.clusters])

    def events_frame(self) -> pd.DataFrame:
        return pd.DataFrame([{
            "ts": self.df.index[e.idx], "kind": e.kind, "direction": e.direction,
            "border": e.broken_border, "depth": e.break_depth_frac,
            "displacement": e.had_displacement, "follow_through": e.follow_through_frac,
            "adverse": e.adverse_frac, "reclaimed_after": e.reclaimed_after, "label": e.label,
        } for e in self.events])


def analyse(
    df: pd.DataFrame,
    *,
    tfs: tuple[str, ...] = DEFAULT_TFS,
    swing_window: int = 2,
    min_fvg: float = 0.0,
    **kw,
) -> StructureResult:
    """Run all three products on one frame with a shared dealing range."""
    df = df[["open", "high", "low", "close"]]
    dr = compute_dealing_ranges(df, swing_window=swing_window, min_fvg=min_fvg)
    levels, clusters = compute_reversal_levels(
        df, tfs=tfs, swing_window=swing_window, min_fvg=min_fvg,
        tol=kw.get("tol", 0.0002), equal_tol=kw.get("equal_tol"),
        min_equal_touches=kw.get("min_equal_touches", 2),
    )
    events = score_reversal_events(
        df, dr, horizon=kw.get("horizon", 24),
        true_follow_through=kw.get("true_follow_through", 0.5),
        reclaim_margin=kw.get("reclaim_margin", 0.1),
        disp_ratio=kw.get("disp_ratio", 0.5),
    )
    internal = compute_internal_ranges(
        df, dr, swing_window=swing_window, min_fvg=min_fvg,
        min_len=kw.get("min_len", 12), max_len=kw.get("max_len", 60),
        max_span_frac=kw.get("max_span_frac", 0.55), min_touches=kw.get("min_touches", 3),
        touch_tol=kw.get("touch_tol", 0.15), min_wick=kw.get("min_wick", 0.55),
        max_drift=kw.get("max_drift", 0.40), min_quality=kw.get("min_quality", 0.25),
    )
    comp = compute_compression(
        df, dr, internal=internal, window=kw.get("window", 24), eq_band=kw.get("eq_band", 0.25),
        span_ref=kw.get("span_ref", 0.85), eq_ref=kw.get("eq_ref", 0.60),
        stale_ref=kw.get("stale_ref", 0.85), max_imb=kw.get("max_imb", 2.0),
        min_events=kw.get("min_events", 3), event_lookback=kw.get("event_lookback", 48),
        threshold=kw.get("threshold", 0.6), min_run=kw.get("min_run", 3),
        disp_ratio=kw.get("disp_ratio", 0.5), max_drift=kw.get("max_drift", 0.40),
    )
    cons = compute_consolidations(
        df, swing_window=swing_window,
        equal_tol_ratio=kw.get("equal_tol_ratio", 0.5),
        equal_tol_abs=kw.get("equal_tol_abs"),
        min_touches=kw.get("min_touches_pool", 2),
        pool_lookback=kw.get("pool_lookback", 120),
        resolve_window=kw.get("resolve_window", 24),
        resolve_frac=kw.get("resolve_frac", 0.5),
        disp_ratio=kw.get("disp_ratio", 0.5),
    )
    return StructureResult(df, dr, levels, clusters, events, comp, internal, cons)
