"""H3 runner: do Dealing Range flips / market shifts with displacement hold up more often? (PROTOCOL.md section 6-7,
hypothesis H3; DEVIATIONS.md D4).

Run:  cd ~/research/portfolio/repo && .venv/Scripts/python.exe bench/run_dr_struct.py --run dev

Method (per asset, daily bars, causal engine drfast.causal_state with swing window 2):
  events = drlib.dr_structure.score_reversal_events(ohlc, res, horizon=8) (defaults otherwise: 0.5 of range height
  follow-through, 10% reclaim margin). Events with label 'open' are dropped. Event kinds: 'flip' and 'market_shift'.
  Definitions of the displacement flag:
    (a) had_displacement from the engine (score_reversal_events; uses an imbalance up to one bar after the event,
        DEVIATIONS D4);
    (b) dr_last_disp from bench.lib.features.dr_features at the event bar (causal: information known at the close of
        the event bar only).
  For each kind and definition: true-rate with vs without displacement, ratio = rate_with / rate_without,
  one-sided two-proportion test (with > without) via bench.lib.stats.two_prop_test.
  Descriptive additions (do not change the decision):
    - a_only: displacement under (a) but NOT under (b) (i.e. the part of (a) that relies on bar i+1, D4) vs
      no displacement under (a). Since dr_last_disp is a subset of (a) in the data, a_only is where (a) and (b)
      differ.
    - p_fisher_one_sided: exact one-sided Fisher test (with > without) as a sensitivity to the normal approximation;
      min_cell / small_cell: smallest of the four 2x2 cells and whether it is below 5.
    - test window: flips with event year >= the asset's first test year (PROTOCOL section 3). The DR engine has no
      fitted parameters, so the H3 decision uses the full history (as specified); this row shows the test-window part.
    - bh_family_reject: Benjamini-Hochberg q = 0.05 across all flip tests of this run (2 definitions x assets),
      PROTOCOL section 9. Reported next to the section 7 raw rule; the decision in summary keys H3_pass_* is the
      section 7 raw rule.
  Confirmation (as in development, dr_mtx/s2_study.py): an event is "confirmed" if the NEXT DR event in the causal
  event stream is a market shift in the same direction. This uses later events, so it is a descriptive share,
  not a tradable signal.

H3 decision rule (PROTOCOL.md section 7): on the flip rows, ratio >= 2 and p_one_sided < 0.05 on every asset,
separately for definition (a) and (b). Market-shift rows are reported but do not enter the H3 decision.

Outputs (written under bench/results/<run>/run_dr_struct/):
  events.csv   one row per DR event that was scored (label != 'open'), all assets:
      asset            asset name (run_common)
      date             session date of the event bar
      year             calendar year of the event bar
      idx              integer row of the event bar
      kind             'flip' | 'market_shift' (engine born_reason)
      direction        'bull' | 'bear' (direction of the NEW range)
      label            'true' | 'false' (open events are dropped)
      true             1 if label == 'true', else 0
      broken_border    price of the broken border of the previous range
      range_height     height of the previous range
      break_depth_frac break depth past the border, in range heights
      follow_through_frac best excursion after the event, in range heights (horizon 8)
      adverse_frac     worst excursion against the event, in range heights
      reclaimed_after  bars until the border was traded back through (empty if never)
      disp_a           definition (a): engine had_displacement (0/1)
      disp_b           definition (b): causal dr_last_disp at the event bar (0/1)
      next_kind        kind of the next DR event (empty for the last event)
      next_dir         direction (+1 / -1) of the range born at the next event (empty for the last event)
      next_bars        bars until the next event (empty for the last event)
      confirmed        1 if the next event is a market shift in the same direction as this event (0 otherwise)

  h3.csv       long table, one row per (table, asset, kind, definition, group):
      table            'H3' (the test, group 'ALL') | 'by_year' (group = year) | 'confirmation' (flips, group 'ALL')
                       | 'H3_descriptive' (definition 'a_only', group 'ALL') | 'H3_test_window' (flips, group = first
                       test year; rows with event year >= group)
      asset, kind      as above ('flip' | 'market_shift' | 'all' for confirmation rows)
      definition       'a' | 'b' (displacement flag) | 'a_only' | 'all' (no split)
      group            'ALL', the calendar year of the event bar, or the first year of the test window
      n                scored events in the group (n_with + n_without when split)
      k_true           number of true events in the group
      true_rate        k_true / n
      n_with, k_with, rate_with      events with displacement, true count, true-rate
      n_without, k_without, rate_without  events without displacement, true count, true-rate
      ratio            rate_with / rate_without ('inf' if rate_without == 0 and rate_with > 0)
      p_one_sided      two-proportion test with > without (tables 'H3', 'H3_descriptive', 'H3_test_window')
      p_fisher_one_sided  exact Fisher one-sided with > without (same tables; sensitivity only)
      min_cell, small_cell  smallest 2x2 cell and (min_cell < 5) flag (same tables)
      bh_family_reject  table 'H3', flips only: BH q=0.05 across all flip tests of the run (True/False)
      confirmed_share  share of events confirmed (only on table 'confirmation')
      market_shift_confirmed_share  same for market shifts (only on table 'confirmation')
      n_flips          number of flips scored (only on table 'confirmation')

  summary.json  keys:
      run                  run name ('dev' or 'run1')
      protocol             text identifying the spec (PROTOCOL.md section 6/7, H3; DEVIATIONS D4)
      horizon              event horizon in bars (8)
      true_follow_through  0.5 (score_reversal_events default)
      reclaim_margin       0.1 (score_reversal_events default)
      assets               object keyed by asset name, each with:
          n_scored                 scored events (label != 'open')
          n_open_dropped           events dropped as 'open'
          event_count_match        True if the engine's event list equals the causal event stream (sanity check)
          first_date, last_date    first and last event dates (ISO strings)
          first_test_year          PROTOCOL section 3 first test year for this asset
          test_window              {first_test_year, flips_before_window, flip: {a, b}} split stats for flips with
                                   event year >= first_test_year (descriptive; same keys as flip a/b)
          flip / market_shift      object for each kind, each with:
              n_scored, k_true, true_rate
              a / b                object for definition (a) and (b) with:
                  n_with, n_without, rate_with, rate_without, ratio, p_one_sided, pass
                  ('pass' = ratio >= 2 and p_one_sided < 0.05; ratio may be null if rate_without is 0 and rate_with is 0)
                  p_fisher_one_sided, min_cell, small_cell (sensitivity, not in the decision)
                  bh_family_reject (flips only; BH across the run's flip tests, descriptive)
              a_only_descriptive   split stats for displacement under (a) but not (b) vs no displacement under (a)
                                   (no 'pass' key; descriptive)
          flip_confirmed_share     share of scored flips with confirmed == 1
          market_shift_confirmed_share  same for market shifts
      H3_pass_a            True if flips pass ratio >= 2 and p < 0.05 on EVERY asset under definition (a)
      H3_pass_b            same under definition (b)
      H3_pass_a_by_asset   {asset: bool} for definition (a), flips
      H3_pass_b_by_asset   {asset: bool} for definition (b), flips
      H3_pass_a_bh_family  descriptive: ratio >= 2 and BH-reject (family of all flip tests of the run) on EVERY asset
      H3_pass_b_bh_family  same for definition (b)
      note                 short note on how to read the results (descriptive, not a tradable signal)
"""
from __future__ import annotations

import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import math  # noqa: E402

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
from scipy import stats as sps  # noqa: E402

from bench import run_common as rc  # noqa: E402
from bench.lib import features, stats  # noqa: E402  (features puts repo/dr on sys.path, imports drfast)
import drfast  # noqa: E402
from drlib.dr_structure import score_reversal_events  # noqa: E402

NAME = "run_dr_struct"
HORIZON = 8
PROTOCOL_TEXT = "PROTOCOL.md section 6 (DR structure) and 7 (H3); DEVIATIONS.md D4"
KIND_LABEL = {2: "flip", 1: "market_shift"}
SMALL_CELL = 5
P_KEYS = ("p_one_sided", "p_fisher_one_sided")


def build_events(df: pd.DataFrame, asset: str):
    """Score the DR events of one asset. Returns (events DataFrame incl. open rows, summary dict)."""
    ohlc = df[["open", "high", "low", "close"]]
    state, res = drfast.causal_state(ohlc)
    scored = score_reversal_events(ohlc, res, horizon=HORIZON)
    feats = features.dr_features(df)

    ev = state["dr_event"].to_numpy(int)
    dr_dir = state["dr_dir"].to_numpy(int)
    ev_idx = np.flatnonzero(ev)
    pos = {int(i): j for j, i in enumerate(ev_idx)}
    match = len(scored) == len(ev_idx) and all(int(e.idx) in pos for e in scored)

    rows = []
    for e in scored:
        d = asdict(e)
        i = int(d["idx"])
        dir_sign = 1 if d["direction"] == "bull" else -1
        j = pos.get(i)
        nxt_kind = nxt_dir = nxt_bars = None
        confirmed = 0
        if j is not None and j + 1 < len(ev_idx):
            nb = int(ev_idx[j + 1])
            nxt_kind = KIND_LABEL[int(ev[nb])]
            nxt_dir = int(dr_dir[nb])
            nxt_bars = nb - i
            confirmed = int(nxt_kind == "market_shift" and nxt_dir == dir_sign)
        disp_b = feats["dr_last_disp"].iloc[i]
        rows.append({
            "asset": asset, "date": pd.Timestamp(df["date"].iloc[i]).date().isoformat(),
            "year": int(pd.Timestamp(df["date"].iloc[i]).year), "idx": i, "kind": d["kind"],
            "direction": d["direction"], "label": d["label"], "true": int(d["label"] == "true"),
            "broken_border": d["broken_border"], "range_height": d["range_height"],
            "break_depth_frac": d["break_depth_frac"], "follow_through_frac": d["follow_through_frac"],
            "adverse_frac": d["adverse_frac"], "reclaimed_after": d["reclaimed_after"],
            "disp_a": int(bool(d["had_displacement"])),
            "disp_b": int(disp_b == 1.0) if np.isfinite(disp_b) else np.nan,
            "next_kind": nxt_kind, "next_dir": nxt_dir, "next_bars": nxt_bars, "confirmed": confirmed,
        })
    ev_df = pd.DataFrame(rows)
    n_open = int((ev_df["label"] == "open").sum()) if len(ev_df) else 0
    meta = {"n_open_dropped": n_open, "event_count_match": bool(match)}
    return ev_df[ev_df["label"] != "open"].reset_index(drop=True), meta


def _rate(k, n):
    return float(k) / n if n else float("nan")


def split_masks(sub: pd.DataFrame, m_with, m_without) -> dict:
    """True-rate of rows selected by m_with vs m_without; one-sided tests with > without.

    p_one_sided is the spec test (normal-approximation two-proportion z). p_fisher_one_sided is an exact sensitivity
    check; min_cell / small_cell flag tables where some 2x2 cell is below SMALL_CELL events.
    """
    w = sub[m_with]
    wo = sub[m_without]
    k1, n1 = int(w["true"].sum()), len(w)
    k2, n2 = int(wo["true"].sum()), len(wo)
    t = stats.two_prop_test(k1, n1, k2, n2)
    if n1 and n2:
        p_f = float(sps.fisher_exact([[k1, n1 - k1], [k2, n2 - k2]], alternative="greater")[1])
        min_cell = min(k1, n1 - k1, k2, n2 - k2)
    else:
        p_f = float("nan")
        min_cell = 0
    r1, r2 = _rate(k1, n1), _rate(k2, n2)
    if n1 and n2:
        if r2 > 0:
            ratio = r1 / r2
        else:
            ratio = float("inf") if r1 > 0 else float("nan")
    else:
        ratio = float("nan")
    return {"n_with": n1, "k_with": k1, "rate_with": r1, "n_without": n2, "k_without": k2,
            "rate_without": r2, "ratio": ratio, "p_one_sided": t["p_one_sided"],
            "p_fisher_one_sided": p_f, "min_cell": int(min_cell), "small_cell": bool(min_cell < SMALL_CELL)}


def split_stats(sub: pd.DataFrame, flag: str) -> dict:
    """True-rate with vs without displacement (flag column 0/1), one-sided test with > without."""
    return split_masks(sub, sub[flag] == 1, sub[flag] == 0)


def a_only_masks(sub: pd.DataFrame):
    """Displacement under (a) but not under (b), vs no displacement under (a)."""
    return (sub["disp_a"] == 1) & (sub["disp_b"] == 0), sub["disp_a"] == 0


def h3_rows(ev: pd.DataFrame, asset: str, first_test_year: int) -> list[dict]:
    rows = []
    for kind in ("flip", "market_shift"):
        sub_k = ev[ev["kind"] == kind]
        for defn, flag in (("a", "disp_a"), ("b", "disp_b")):
            s = split_stats(sub_k, flag)
            rows.append({"table": "H3", "asset": asset, "kind": kind, "definition": defn, "group": "ALL",
                         "n": s["n_with"] + s["n_without"], "k_true": int(sub_k["true"].sum()),
                         "true_rate": _rate(sub_k["true"].sum(), len(sub_k)), **s})
        m_w, m_wo = a_only_masks(sub_k)
        s = split_masks(sub_k, m_w, m_wo)
        rows.append({"table": "H3_descriptive", "asset": asset, "kind": kind, "definition": "a_only",
                     "group": "ALL", "n": s["n_with"] + s["n_without"], "k_true": int(sub_k["true"].sum()),
                     "true_rate": _rate(sub_k["true"].sum(), len(sub_k)), **s})
        tw = sub_k[sub_k["year"] >= first_test_year]
        if kind == "flip":
            for defn, flag in (("a", "disp_a"), ("b", "disp_b")):
                s = split_stats(tw, flag)
                rows.append({"table": "H3_test_window", "asset": asset, "kind": kind, "definition": defn,
                             "group": int(first_test_year), "n": s["n_with"] + s["n_without"],
                             "k_true": int(tw["true"].sum()), "true_rate": _rate(tw["true"].sum(), len(tw)), **s})
        for y in (sorted(sub_k["year"].unique()) if len(sub_k) else []):
            sy = sub_k[sub_k["year"] == y]
            rows.append({"table": "by_year", "asset": asset, "kind": kind, "definition": "all", "group": int(y),
                         "n": len(sy), "k_true": int(sy["true"].sum()), "true_rate": _rate(sy["true"].sum(), len(sy))})
            for defn, flag in (("a", "disp_a"), ("b", "disp_b")):
                s = split_stats(sy, flag)
                rows.append({"table": "by_year", "asset": asset, "kind": kind, "definition": defn, "group": int(y),
                             "n": len(sy), "k_true": int(sy["true"].sum()),
                             "true_rate": _rate(sy["true"].sum(), len(sy)),
                             **{k: v for k, v in s.items() if k not in P_KEYS}})
    fl = ev[ev["kind"] == "flip"]
    ms = ev[ev["kind"] == "market_shift"]
    rows.append({"table": "confirmation", "asset": asset, "kind": "all", "definition": "all", "group": "ALL",
                 "n": len(ev), "n_flips": len(fl),
                 "confirmed_share": float(fl["confirmed"].mean()) if len(fl) else float("nan"),
                 "market_shift_confirmed_share": float(ms["confirmed"].mean()) if len(ms) else float("nan")})
    return rows


def kind_summary(ev: pd.DataFrame, kind: str) -> dict:
    sub = ev[ev["kind"] == kind]
    out = {"n_scored": len(sub), "k_true": int(sub["true"].sum()), "true_rate": _rate(sub["true"].sum(), len(sub))}
    for defn, flag in (("a", "disp_a"), ("b", "disp_b")):
        s = split_stats(sub, flag)
        s["pass"] = bool(np.isfinite(s["p_one_sided"]) and s["p_one_sided"] < 0.05 and s["ratio"] >= 2)
        out[defn] = s
    m_w, m_wo = a_only_masks(sub)
    out["a_only_descriptive"] = split_masks(sub, m_w, m_wo)
    return out


def _sanitize(o):
    """Non-finite floats -> None (strict JSON); numpy scalars -> Python."""
    if isinstance(o, dict):
        return {k: _sanitize(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_sanitize(v) for v in o]
    if isinstance(o, (np.bool_,)):
        return bool(o)
    if isinstance(o, (float, np.floating)):
        return float(o) if math.isfinite(float(o)) else None
    if isinstance(o, (np.integer,)):
        return int(o)
    return o


def bh_family(h3: pd.DataFrame) -> pd.DataFrame:
    """BH q=0.05 across all flip H3 tests of the run (both definitions, all assets). Writes bh_family_reject."""
    col = np.full(len(h3), "", dtype=object)
    mask = ((h3["table"] == "H3") & (h3["kind"] == "flip")).to_numpy()
    rej = stats.bh(h3.loc[mask, "p_one_sided"].to_numpy(float), 0.05)
    col[mask] = np.array([bool(x) for x in rej], dtype=object)
    h3["bh_family_reject"] = pd.Series(col, index=h3.index, dtype=object)
    return h3


def main():
    args = rc.parse_args("H3: DR flips and market shifts with vs without displacement (PROTOCOL section 6-7)")
    out = rc.out_dir(args.run, NAME)
    all_ev, all_h3 = [], []
    summary = {"run": args.run, "protocol": PROTOCOL_TEXT, "horizon": HORIZON, "true_follow_through": 0.5,
               "reclaim_margin": 0.1, "assets": {}}
    for asset in rc.assets(args.run, args.assets):
        df = rc.load(asset)
        ev, meta = build_events(df, asset.name)
        all_ev.append(ev)
        all_h3 += h3_rows(ev, asset.name, asset.first_test_year)
        conf = {k: float(ev[ev["kind"] == k]["confirmed"].mean()) if (ev["kind"] == k).any() else float("nan")
                for k in ("flip", "market_shift")}
        fl = ev[ev["kind"] == "flip"]
        tw = fl[fl["year"] >= asset.first_test_year]
        summary["assets"][asset.name] = {
            "n_scored": len(ev), "n_open_dropped": meta["n_open_dropped"],
            "event_count_match": meta["event_count_match"],
            "first_date": ev["date"].min() if len(ev) else None, "last_date": ev["date"].max() if len(ev) else None,
            "first_test_year": int(asset.first_test_year),
            "test_window": {"first_test_year": int(asset.first_test_year),
                            "flips_before_window": int(len(fl) - len(tw)),
                            "flip": {"a": split_stats(tw, "disp_a"), "b": split_stats(tw, "disp_b")}},
            "flip": kind_summary(ev, "flip"), "market_shift": kind_summary(ev, "market_shift"),
            "flip_confirmed_share": conf["flip"], "market_shift_confirmed_share": conf["market_shift"],
        }

    h3 = bh_family(pd.DataFrame(all_h3))
    names = list(summary["assets"].keys())
    for defn in ("a", "b"):
        per = {n: bool(summary["assets"][n]["flip"][defn]["pass"]) for n in names}
        summary[f"H3_pass_{defn}_by_asset"] = per
        summary[f"H3_pass_{defn}"] = bool(names) and all(per.values())
        bh_per = {}
        for n in names:
            row = h3[(h3["table"] == "H3") & (h3["kind"] == "flip") & (h3["asset"] == n) & (h3["definition"] == defn)]
            rej = bool(row["bh_family_reject"].iloc[0]) if len(row) else False
            summary["assets"][n]["flip"][defn]["bh_family_reject"] = rej
            bh_per[n] = bool(rej and summary["assets"][n]["flip"][defn]["ratio"] >= 2)
        summary[f"H3_pass_{defn}_bh_family"] = bool(names) and all(bh_per.values())

    summary["note"] = ("Descriptive development-data style check on daily bars. confirmed uses later events "
                       "(not tradable). A pass needs ratio >= 2 and p < 0.05 on every asset (PROTOCOL section 7 raw "
                       "rule; the *_bh_family keys are a descriptive multiplicity check). a_only_descriptive and "
                       "test_window are descriptive. Fisher and small_cell are sensitivity columns.")
    events = pd.concat(all_ev, ignore_index=True) if all_ev else pd.DataFrame()
    events.to_csv(out / "events.csv", index=False)
    h3.to_csv(out / "h3.csv", index=False)
    rc.write_json(out / "summary.json", _sanitize(summary))


if __name__ == "__main__":
    main()
