"""First-touch labelling engine (spec section 3).

For every entry bar we walk the finer path forward and record, for each level
on an ATR ladder, the path index at which price first touched fill +/- k*ATR_t.
The entry frame may be any timeframe (m15, h1, h4, d1): its bar length is
measured from the data, never assumed.
Because cummax(high) and cummin(low) are monotone, first touch for ALL 151
levels is two searchsorted calls, not a scan.

Conventions that are load-bearing and easy to get silently wrong:

  * Entry is EXECUTABLE, not retrospective. Features use bars 0..t, the
    decision is taken at the close of bar t, and the fill is the OPEN of the
    first path bar at or after that close. The close of bar t is
    min(open_t + bar length, open_{t+1}): a bar never ends after the next
    one starts, and never before its nominal length has elapsed. Barriers are measured from the FILL, never
    from close_t (spec section 3: filling at close_t is a directional
    execution leak worth 10-25% of the cost budget).

  * Horizon is H OBSERVED entry BARS, resolved through the bar index to a wall
    clock time. H=48 is emphatically not 2880 minutes -- on FX the two differ
    across every weekend, holiday and DST change. Missing minutes are absent,
    never imputed.

  * If both barriers are touched inside the same path bar the order is unknown.
    Such rows are AMBIGUOUS and are censored from the directional target
    (they are priced as losses later, in the EV layer, where cost assumptions
    belong).
"""
from __future__ import annotations

import warnings
from dataclasses import dataclass

import numpy as np
import pandas as pd

# ATR ladder: 0.25 .. 4.0 step 0.025 -> 151 levels
LADDER = np.round(np.arange(0.25, 4.0 + 1e-9, 0.025), 4)
N_LEVELS = len(LADDER)

H_GRID = (2, 4, 8, 16, 24, 48)
H_MAX = max(H_GRID)

NO_TOUCH = np.int16(32767)   # sentinel of the usual int16 tables; see LabelTables.no_touch
SEC_H1 = 3600                # legacy default bar length, used only for tables saved by v1.0
ATR_PERIOD = 14


def _seconds(ts) -> np.ndarray:
    """Timestamps (Series, Index or array) as int64 seconds since the epoch."""
    if isinstance(ts, np.ndarray) and ts.dtype.kind in "iu":
        return ts.astype(np.int64)
    return pd.to_datetime(ts, utc=True).to_numpy(dtype="datetime64[s]").astype(np.int64)


def infer_bar_seconds(ts) -> int:
    """Nominal bar length: the most common positive spacing between bar opens.

    The mode, not the median or the minimum: weekends, sessions and halts make
    spacings longer, never shorter, and a stray short spacing must not win.
    """
    t = _seconds(ts)
    d = np.diff(t)
    d = d[d > 0]
    if not len(d):
        raise ValueError("cannot infer the bar length from fewer than two bars")
    vals, counts = np.unique(d, return_counts=True)
    return int(vals[np.argmax(counts)])


def bar_close_times(ts, bar_seconds: int) -> np.ndarray:
    """Close time of each bar, int64 seconds: open + bar length, but never
    later than the open of the next bar."""
    t = _seconds(ts)
    nxt = np.append(t[1:], np.iinfo(np.int64).max)
    return np.minimum(t + int(bar_seconds), nxt)


@dataclass
class LabelTables:
    ts: np.ndarray          # (n,) entry bar open time, int64 seconds
    atr: np.ndarray         # (n,) ATR_t at decision time (causal)
    fill: np.ndarray        # (n,) fill price = open of first path bar after close_t
    t_up: np.ndarray        # (n, 151) int16/int32 path index of first up touch
    t_dn: np.ndarray        # (n, 151) int16/int32 path index of first down touch
    px_at_H: np.ndarray     # (n, 6) float32 close of bar t+H
    valid: np.ndarray       # (n,) bool -- full path and horizon available
    close: np.ndarray | None = None   # (n,) entry bar close time, int64 seconds
    bar_seconds: int = SEC_H1         # nominal entry bar length

    def __post_init__(self):
        if self.close is None:            # tables saved by v1.0 assumed h1 bars
            self.close = bar_close_times(self.ts, self.bar_seconds)

    @property
    def no_touch(self) -> int:
        """Sentinel for "never touched": the maximum of the table dtype. int16
        tables use 32767; paths longer than that get int32 tables."""
        return int(np.iinfo(self.t_up.dtype).max)

    def save(self, path) -> None:
        np.savez_compressed(
            path, ts=self.ts, atr=self.atr, fill=self.fill,
            t_up=self.t_up, t_dn=self.t_dn, px_at_H=self.px_at_H,
            valid=self.valid, close=self.close,
            bar_seconds=np.int64(self.bar_seconds),
            ladder=LADDER, h_grid=np.array(H_GRID),
        )

    @staticmethod
    def load(path) -> LabelTables:
        z = np.load(path)
        if "close" in z:
            return LabelTables(z["ts"], z["atr"], z["fill"], z["t_up"], z["t_dn"],
                               z["px_at_H"], z["valid"], z["close"],
                               int(z["bar_seconds"]))
        warnings.warn(f"{path}: tables saved by deal_lab 1.0 carry no bar close "
                      "times; assuming one-hour entry bars as 1.0 did",
                      stacklevel=2)
        return LabelTables(z["ts"], z["atr"], z["fill"], z["t_up"], z["t_dn"],
                           z["px_at_H"], z["valid"])


def true_range(h: np.ndarray, l: np.ndarray, c: np.ndarray) -> np.ndarray:
    prev_c = np.concatenate([[c[0]], c[:-1]])
    return np.maximum(h - l, np.maximum(np.abs(h - prev_c), np.abs(l - prev_c)))


def atr_causal(df: pd.DataFrame, period: int = ATR_PERIOD) -> np.ndarray:
    """ATR using bars 0..t inclusive. Wilder smoothing via ewm(alpha=1/period).

    Bar t is COMPLETE at decision time (the decision is taken at its close),
    so including bar t is causal -- this is the same convention the seven
    features use, several of which are undefined before the bar closes.
    """
    tr = true_range(df["high"].to_numpy(), df["low"].to_numpy(), df["close"].to_numpy())
    return pd.Series(tr).ewm(alpha=1.0 / period, adjust=False).mean().to_numpy()


def build_tables(h1: pd.DataFrame, m1: pd.DataFrame, chunk: int = 2000,
                 bar_seconds: int | None = None) -> LabelTables:
    """One pass over the entry bars, producing the whole geometry family at once.

    ``h1`` is the entry frame (any timeframe, despite the historical name) and
    ``m1`` the finer path frame. ``bar_seconds`` is the nominal entry bar
    length; it is inferred from the entry timestamps when not given.

    Never materialises the full (n_bars x path_len) matrix -- that would be
    gigabytes. Each entry bar slices the path arrays it needs and discards them.
    """
    h1_ts = _seconds(h1["ts"])
    h1_close = h1["close"].to_numpy(np.float64)
    n = len(h1)

    m1_ts = _seconds(m1["ts"])
    m1_open = m1["open"].to_numpy(np.float64)
    m1_high = m1["high"].to_numpy(np.float64)
    m1_low = m1["low"].to_numpy(np.float64)

    atr = atr_causal(h1)

    if bar_seconds is None:
        bar_seconds = infer_bar_seconds(h1_ts)

    # Entry: first path bar at or after the close of entry bar t.
    close_time = bar_close_times(h1_ts, bar_seconds)
    fill_idx = np.searchsorted(m1_ts, close_time, side="left")

    # Horizon end: close of bar t+H, resolved through the bar INDEX (calendar),
    # not by adding H*bar_seconds.
    end_time_max = np.full(n, -1, dtype=np.int64)
    ok_h = np.arange(n) + H_MAX < n
    end_time_max[ok_h] = close_time[np.arange(n)[ok_h] + H_MAX]
    end_idx_max = np.searchsorted(m1_ts, end_time_max, side="left")

    # int16 holds path indices below 32767 (h1 on m1 needs 2880). A coarse
    # entry frame on a fine path (d1 on m1: 69120) needs int32, or late
    # touches would be silently recorded as "never".
    longest = int(np.max(np.where(ok_h, end_idx_max - fill_idx, 0), initial=0))
    dtype = np.int16 if longest < np.iinfo(np.int16).max else np.int32
    no_touch = np.iinfo(dtype).max
    t_up = np.full((n, N_LEVELS), no_touch, dtype=dtype)
    t_dn = np.full((n, N_LEVELS), no_touch, dtype=dtype)
    px_at_H = np.full((n, len(H_GRID)), np.nan, dtype=np.float32)
    fill = np.full(n, np.nan, dtype=np.float64)
    valid = np.zeros(n, dtype=bool)

    for h_i, H in enumerate(H_GRID):
        idx = np.arange(n)
        ok = idx + H < n
        px_at_H[ok, h_i] = h1_close[idx[ok] + H].astype(np.float32)

    for t in range(n):
        if not ok_h[t]:
            continue
        f_i, e_i = fill_idx[t], end_idx_max[t]
        if f_i >= len(m1_ts) or e_i <= f_i:
            continue
        a = atr[t]
        if not np.isfinite(a) or a <= 0:
            continue

        p_fill = m1_open[f_i]
        fill[t] = p_fill

        path_hi = np.maximum.accumulate(m1_high[f_i:e_i])
        path_lo = np.minimum.accumulate(m1_low[f_i:e_i])

        up_levels = p_fill + LADDER * a                 # ascending
        dn_levels = p_fill - LADDER * a                 # descending

        iu = np.searchsorted(path_hi, up_levels, side="left")
        # cummin is non-increasing; negate to search an ascending array
        idn = np.searchsorted(-path_lo, -dn_levels, side="left")

        L = e_i - f_i
        iu = np.where(iu < L, iu, no_touch).astype(np.int64)
        idn = np.where(idn < L, idn, no_touch).astype(np.int64)
        np.clip(iu, 0, no_touch, out=iu)
        np.clip(idn, 0, no_touch, out=idn)

        t_up[t] = iu.astype(dtype)
        t_dn[t] = idn.astype(dtype)
        valid[t] = True

    return LabelTables(h1_ts, atr, fill, t_up, t_dn, px_at_H, valid,
                       close_time, int(bar_seconds))


# --------------------------------------------------------------------------
# deriving a directional label for one geometry cell
# --------------------------------------------------------------------------

def level_index(k: float) -> int:
    """Ladder index for barrier width k (in ATR units)."""
    i = int(np.argmin(np.abs(LADDER - k)))
    if abs(LADDER[i] - k) > 1e-6:
        raise ValueError(f"k={k} is not on the ladder")
    return i


def horizon_cut(tab: LabelTables, H: int, m1: pd.DataFrame) -> np.ndarray:
    """Path length available for horizon H, per entry bar.

    Touches at an index >= this are beyond the horizon and do not count.
    Resolved through the bar calendar, per the horizon convention above.
    """
    m1_ts = _seconds(m1["ts"])
    n = len(tab.ts)
    idx = np.arange(n)
    end_time = np.full(n, -1, dtype=np.int64)
    ok = idx + H < n
    end_time[ok] = tab.close[idx[ok] + H]
    end_i = np.searchsorted(m1_ts, end_time, side="left")
    start_i = np.searchsorted(m1_ts, tab.close, side="left")
    cut = np.where(ok, end_i - start_i, 0)
    return np.maximum(cut, 0)


def label_cell(tab: LabelTables, k: float, H: int, m1: pd.DataFrame) -> dict:
    """Reduce the first-touch tables to one cell's labels.

    Returns a dict of boolean/int arrays over all entry bars:
      resolved  -- one barrier touched within H
      y_up      -- 1 if the UP barrier came first (side-free target, spec 4.2)
      ambiguous -- both touched in the same path bar; censored from y_up
      none      -- neither touched within H
    """
    li = level_index(k)
    cut = horizon_cut(tab, H, m1)

    tu = tab.t_up[:, li].astype(np.int32)
    td = tab.t_dn[:, li].astype(np.int32)

    up_hit = (tu != tab.no_touch) & (tu < cut)
    dn_hit = (td != tab.no_touch) & (td < cut)

    resolved = up_hit | dn_hit
    ambiguous = up_hit & dn_hit & (tu == td)

    y_up = np.where(up_hit & (~dn_hit | (tu < td)), 1, 0).astype(np.int8)

    return {
        "resolved": resolved & tab.valid,
        "y_up": y_up,
        "ambiguous": ambiguous & tab.valid,
        "none": (~resolved) & tab.valid,
        "valid": tab.valid & (cut > 0),
    }
