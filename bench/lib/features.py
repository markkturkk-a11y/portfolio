"""Feature sets F1, F2 (as dr_features), F3 (har_features) and Floor (PROTOCOL.md section 5).

Every function here is causal: the value at row i uses rows 0..i only. `truncation_check` verifies this
empirically: a function's output at row c on the prefix df.iloc[:c+1] must equal its output at row c on the full frame.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
_DR = ROOT / "dr"
if str(_DR) not in sys.path:
    sys.path.insert(0, str(_DR))

import drfast  # noqa: E402  (repo/dr; imports drlib.dr_entry)
from feature_lab.contract import load_feature, validate_output  # noqa: E402

from bench.lib import targets  # noqa: E402

# run1 read the same files from the source repository (identical tree, DEVIATIONS R12); env overrides.
FEATURES_DIR = os.environ.get("BENCH_FEATURES_DIR", str(ROOT / "packages" / "feature_lab" / "features"))
EXCLUDE = ("hour", "ny_rollover_window_flag")   # constant on daily bars (PROTOCOL.md section 5)
DISP_RATIO = 0.5                                  # same convention as dr_structure._displacement_at
DISP_LOOKBACK = 20

# name -> error text for every feature of the last feature_lab_features call that failed to load, compute or validate.
FAILED_FEATURES: dict[str, str] = {}


def feature_lab_features(fl_frame: pd.DataFrame, features_dir: str = FEATURES_DIR,
                         exclude=EXCLUDE) -> pd.DataFrame:
    """F1: every feature in `features_dir` (top level only, the failed/ subfolder is not read), computed on
    `fl_frame` (from bench.lib.data.to_feature_lab_frame) with feature_lab's own loader and output validation.

    Column = META name. Excluded features are skipped by META name. A feature that fails is recorded in
    FAILED_FEATURES (cleared at every call) and dropped. Returns float columns with the input index."""
    FAILED_FEATURES.clear()
    cols: dict[str, pd.Series] = {}
    for path in sorted(Path(features_dir).glob("*.py")):
        try:
            feat = load_feature(str(path))
        except Exception as e:  # noqa: BLE001 - recorded, not raised
            FAILED_FEATURES[path.stem] = f"load: {type(e).__name__}: {e}"
            continue
        if feat.name in exclude:
            continue
        try:
            out = feat.compute(fl_frame)
            validate_output(fl_frame, out)
            out = out.astype(float)
        except Exception as e:  # noqa: BLE001
            FAILED_FEATURES[feat.name] = f"{type(e).__name__}: {e}"
            continue
        if feat.name in cols:
            FAILED_FEATURES[feat.name] = f"duplicate META name in {path.name}"
            continue
        cols[feat.name] = out.rename(feat.name)
    return pd.DataFrame(cols, index=fl_frame.index)


def dr_features(df: pd.DataFrame) -> pd.DataFrame:
    """F2: Dealing Range state on the daily frame from drfast.causal_state (swing window 2).

    dr_dir            +1 bull / -1 bear / 0 before the first range (range alive after bar i)
    dr_ev_ms          1 if a market shift happened ON bar i
    dr_ev_flip        1 if a flip happened ON bar i
    dr_bars_since_event  i minus the bar of the last shift/flip (NaN before the first event)
    dr_last_disp      1/0: did the LAST event (up to i) have displacement (NaN before the first event)

    Causality of the displacement flag. For an event at bar i the flag uses only:
      (a) the engine's displacement imbalance r.disp, which is confirmed at its idx+1 <= i (drfast requires
          bull[k].idx <= i-1 / bear[k].idx <= i-1 before it can be attached to a shift), with its zone
          taken from bars idx-1..idx+1 <= i;
      (b) a same-direction 3-candle imbalance centred at j = i-1 (zone from bars i-2..i; confirm = i <= i).
          This is the backward half of the slack=1 window in dr_structure.score_reversal_events
          (`_displacement_at`): the engine's j = i and j = i+1 need bars after i and are not used here;
      (c) the size threshold 0.5 * mean(high-low) over bars i-19..i (known at the close of i).
    So dr_last_disp == engine had_displacement restricted to information known at the close of i
    (verified on the dev fixture: the flag is 1 only where the engine's flag is 1).
    The reversal label of dr_structure.score_reversal_events is NOT used: it looks at bars after the event.
    """
    ohlc = df[["open", "high", "low", "close"]]
    state, res = drfast.causal_state(ohlc)
    n = len(df)
    dir_ = state["dr_dir"].to_numpy(float)
    ev = state["dr_event"].to_numpy(int)

    high = df["high"].to_numpy(float)
    low = df["low"].to_numpy(float)
    rng_mean = pd.Series(high - low).rolling(DISP_LOOKBACK, min_periods=1).mean().to_numpy()

    event_ranges = {int(r.event_idx): r for r in res.ranges if r.event_idx is not None and r.born_reason != "swing"}
    disp_flag = np.full(n, np.nan)
    for i in np.flatnonzero(ev):
        r = event_ranges.get(int(i))
        if r is None:                       # defensive: causal_state and res.ranges must agree
            continue
        thr = DISP_RATIO * rng_mean[i]
        disp = r.disp is not None and (r.disp.upper - r.disp.lower) >= thr
        if not disp:
            j = i - 1                            # only the backward half of the engine's slack=1 window
            if j >= 1:
                if r.direction == "bull":
                    size = low[j + 1] - high[j - 1]
                    ok = low[j + 1] > high[j - 1]
                else:
                    size = low[j - 1] - high[j + 1]
                    ok = high[j + 1] < low[j - 1]
                disp = bool(ok and size >= thr)
        disp_flag[i] = 1.0 if disp else 0.0

    pos = np.arange(n, dtype=float)
    last_ev = pd.Series(np.where(ev != 0, pos, np.nan)).ffill().to_numpy()
    since = pos - last_ev                    # NaN before the first event
    last_disp = pd.Series(disp_flag).ffill().to_numpy()

    return pd.DataFrame({
        "dr_dir": dir_,
        "dr_ev_ms": (ev == 1).astype(float),
        "dr_ev_flip": (ev == 2).astype(float),
        "dr_bars_since_event": since,
        "dr_last_disp": last_disp,
    }, index=df.index)


def har_features(df: pd.DataFrame) -> pd.DataFrame:
    """F3: log of the mean Parkinson variance over the last 1, 5, 22 sessions INCLUDING row i.
    NaN until the window is full; floor 1e-12 before the log."""
    pv = targets.parkinson_var(df)
    out = {}
    for w in (1, 5, 22):
        m = pv.rolling(w, min_periods=w).mean().to_numpy()
        out[f"har{w}"] = np.log(np.maximum(m, 1e-12))
    return pd.DataFrame(out, index=df.index)


def floor_features(n_rows: int, k: int = 20, seed: int = 0) -> pd.DataFrame:
    """Floor: k i.i.d. standard normal columns noise_00 .. noise_{k-1}; deterministic for a seed."""
    rng = np.random.default_rng(seed)
    return pd.DataFrame(rng.standard_normal((n_rows, k)), columns=[f"noise_{j:02d}" for j in range(k)])


def _same(a, b) -> bool:
    a, b = float(a), float(b)
    if np.isnan(a) or np.isnan(b):
        return bool(np.isnan(a) and np.isnan(b))
    return bool(np.isclose(a, b, rtol=1e-9, atol=1e-9))


def truncation_check(fn, df: pd.DataFrame, n_points: int = 40, seed: int = 0, warmup: int = 1) -> list:
    """Causality test. For random cut rows c (warmup <= c <= len(df)-2), the value of fn(df.iloc[:c+1]) at row c must
    equal fn(df) at row c for every column (NaN == NaN; tolerance 1e-9 absolute and relative).
    The last row (c = len(df)-1) is not a cut: its prefix is the full frame, so the check would be trivially true.
    Returns a list of (row, column) mismatches; empty means the test passed."""
    n = len(df)
    cand = np.arange(max(warmup, 0), n - 1)
    if len(cand) == 0:
        raise ValueError(f"need more than warmup={warmup} + 1 rows, got {n}")
    rng = np.random.default_rng(seed)
    cuts = np.sort(rng.choice(cand, size=min(n_points, len(cand)), replace=False))
    full = fn(df)
    bad: list = []
    for c in cuts:
        c = int(c)
        part = fn(df.iloc[: c + 1])
        for col in full.columns:
            a = full[col].iloc[c]
            b = part[col].iloc[c] if col in part.columns else np.nan
            if not _same(a, b):
                bad.append((c, col))
    return bad
