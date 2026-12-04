"""deal_lab 1.1 benchmark runner (PROTOCOL.md section 6 'deal_lab', hypotheses H2 (DR part) and H9).

Run:  cd ~/research/portfolio/repo && .venv/Scripts/python.exe bench/run_deal_lab.py --run dev

Design (PROTOCOL section 6: entry W1, path D1, built-in features + F2 (weekly), carve_holdout(12) first):
  * Entry frame = weekly bars (bench.lib.data.weekly, weeks ending Friday). ts = OPEN of the week's first session,
    09:30 America/New_York, tz-aware; stamp='open'; entry_bar_seconds = 604800 (7 days, set explicitly; the mode of
    the weekly spacing is 7 days as well). The week's OHLC is complete only at its Friday close. deal_lab takes the
    decision at the close of an entry bar (= the next week's open) and fills at the first path bar after that, so
    weekly features are causal at the weekly close.
  * Path frame = daily bars, ts = session open 09:30 New York, stamp='open'. Dataset.alignment() must give shift 0
    (checked via match_rate['0'], see DEVIATIONS note d below); the result is recorded for every asset and arm.
  * Three arms (all on the weekly entry frame):
      'price'    = deal_lab default_feature_fn (seven built-in features);
      'dr'       = bench.lib.features.dr_features (output row i uses weekly rows 0..i only);
      'price+dr' = built-in features followed by DR features (PROTOCOL section 6 reads as one combined set, so it
                   is run too; both DR arms are counted for H2).
  * Per asset and arm: Study(...).carve_holdout(months=12) first, correlation_structure(), calibrate(), phase0(),
    verdict(). The hold-out is never opened (confirmation() is not called).
  * Causality checks before the run: bench.lib.features.truncation_check on dr_features (weekly frame) and
    deal_lab's features.leakage_check on default_feature_fn (weekly frame). Both are recorded in summary.json.

DEVIATIONS from the deal_lab defaults (explained; none tuned on results):
  1. Study(train, test): the deal_lab defaults (6000 / 1500 entries) are hourly-scale. On about 1,300-1,800 weekly
     research rows they give no walk-forward fold at all. This runner uses WEEKLY_TRAIN = 520 (about 10 years) and
     WEEKLY_TEST = 130 (about 2.5 years), fixed here before any result. Purge and embargo stay at deal_lab's built-in
     48 entry bars (H_MAX), i.e. 48 weeks. deal_lab's walk_forward is rolling (start advances by one test window),
     not expanding. PROTOCOL section 3 exempts deal_lab from its expanding/embargo-20 scheme ("feature_lab and deal_lab
     use their own built-in validation"), but section 6 says "defaults otherwise", so the train/test sizes need a
     DEVIATIONS.md entry before run1. The consequence is recorded, not hidden: the first test week is
     assets.<asset>.<arm>.first_test_ts (about 2004-11 for SPY, about 2011 for QQQ, not 2000 / 2003 as section 3 gives).
     Also recorded: max_test_rows and min_resolve_rate_for_pass (= 500 / max_test_rows). deal_lab's MIN_RESOLVED_TEST
     = 500 means that a cell with a lower resolve rate is INSUFFICIENT by construction.
  2. calibrate(): in dev, n_null = 6 and seeds = (0, 1), to keep the dev run short. run1 uses deal_lab defaults
     (n_null = 20, seeds = (0, 1, 2), default effects).
  3. Dev runs on DEVGOLD (fixture; research about 270 weeks, too short for train + purge + embargo + test) and on
     DEVSYN (synthetic, about 1,150 research weeks: only 4 folds, so almost no cell reaches 500 resolved test rows).
     The dev run therefore measures NO cell: it checks the code path, not the result. An (asset, arm) with no possible
     fold gets status 'NO_FOLDS_INSUFFICIENT_ROWS': no calibration, no phase0, no verdict, and it is listed in not_run.
  4. run1 guard: prepare_workdir refuses to start run1 if its workdir already exists (the single run1 is never
     repeated). Dev reruns clear the workdir but keep holdout.lock.json, so the hold-out record persists.

KNOWN deal_lab 1.1 ISSUES (reported, not patched: the library is frozen):
  a. Dataset.sub_per_entry = round(bar_seconds / median path spacing). For weekly entries over daily paths the median
     daily spacing is one day, so sub_per_entry = 7, while the real number of sessions per week is about 4.9-5.0.
     validation.exit_bars uses sub_per_entry to turn a touch index into the number of entry bars a label stayed open,
     so the average-uniqueness sample weights (and the dLL CI weights) are computed from spans about 30% too short.
     The value deal_lab uses and the measured path bars per entry are both written to summary.json.
     This is a deal_lab default that does not hold for weekly-on-daily runs; it is not overridden here.
  b. Study.verdict(): the cross-instrument rule is passes / n_datasets * effective_directions. With one dataset per
     Study (as here) effective_directions = 1 < min_directions = 3, so the verdict can never be PASS. It will read
     UNDERPOWERED or FAIL. Read the per-cell pass column (cells_passing) instead.
  c. GSPC62 (^GSPC, 1962-1992): the daily 'open' is not a real price (DEVIATIONS D2). deal_lab fills at the open, so
     the GSPC62 arms are flagged fill_unreliable. Neither H2 nor H9 uses them (both use primary assets only).
  d. Dataset.alignment() is degenerate for weekly-over-daily frames: its shifts move by one path step of 86400 s
     (calendar day), so shift -1 and shift 0 both reproduce 100% and best_shift is a tie (-1 wins the tie in the
     library). The runner records tied_best_shifts and reported_shift (0 when shift 0 is among the best, so the
     value is not read as a one-bar misalignment). The valid check is match_rate['0'] (100% on dev), which says the
     daily sessions inside each week reproduce the weekly high and low. The alignment dict is also recorded as returned.

OUTPUTS (all under bench/results/<run>/run_deal_lab/):
  cells_<asset>_<arm>.csv     deal_lab phase0 table, one row per (k, H) of Study.cells (20 default cells):
                              symbol, k, H, status (OK / INSUFFICIENT / NO_FOLDS), calibrated, dLL (out-of-sample
                              log-likelihood gain of the full over the reduced model, per observation), ci_lo, ci_hi,
                              p, sign (share of folds with dLL > 0), folds, n_test (resolved test rows), resolve
                              (resolution rate), eligible (per-cell null is trustworthy), threshold (per-cell
                              empirical null 95th percentile), family (primary / exploratory), fdr (BH within
                              family), pass (deal_lab pass rule). Written only for arms that were measured.
                              <arm> is 'price', 'dr' or 'price_dr' (the file tag of 'price+dr').
  verdict_<asset>_<arm>.json  deal_lab Study.verdict() output (verdict, cells_ok, cells_passing,
                              cells_ci_excludes_zero, mean_dLL, effective_directions, note) plus: asset, arm, primary,
                              status, status_counts, weeks_total, weeks_research, weeks_holdout, train, test, folds,
                              first_test_index, first_test_ts, max_test_rows, min_resolve_rate_for_pass,
                              sub_per_entry, path_bars_per_entry_measured, bar_seconds, alignment (Dataset.alignment()),
                              entry_warnings, calibrate settings, fill_unreliable, runtime_s, passing_cells (list of
                              {k, H}), h9 (price arm only).
  h9_<asset>.csv              H9 table from deal_lab's labelled tables on the research slice, one row per cell:
                              k, H, n_above, n_below, p_up_above, p_up_below, diff, z, p_two_sided,
                              p_one_sided_above_gt_below, bh_significant.
  work_<asset>_<tag>/         deal_lab's workdir (holdout.lock.json, correlation.json, null.csv, power_curve.csv,
                              calibration.json, phase0_none_static.csv, verdict.json). Rebuilt on every dev run except
                              holdout.lock.json, which is kept; run1 refuses an existing workdir.
  summary.json                see below.

summary.json keys:
  run                         'dev' or 'run1'
  settings                    {train, test, purge_embargo_entries, holdout_months, calibrate, deviations, library_issues}
  primary_assets              list of primary asset names
  assets                      {asset: {arm: {status, verdict, cells_ok, cells_passing, cells_ci_excludes_zero,
                               status_counts, weeks_research, weeks_holdout, folds, first_test_ts, max_test_rows,
                               min_resolve_rate_for_pass, sub_per_entry, path_bars_per_entry_measured, runtime_s,
                               fill_unreliable, cells_csv, verdict_json}}}
                               arm is 'price', 'dr' or 'price+dr'; status is 'OK' or 'NO_FOLDS_INSUFFICIENT_ROWS'.
  leakage_checks              {asset: {dr_truncation_mismatches (list of [row, column], empty = pass),
                               deal_lab_leakage_check_passed (bool)}}
  alignment                   {asset: {best_shift (as returned), tied_best_shifts, reported_shift, shift0_match_rate,
                               match_rate, path_step_seconds}} (from the price arm)
  H2_dr_cells_pass_by_asset   {asset: {'dr': n, 'price+dr': n}}: number of DR-arm cells with pass == True
  H2_dr_cells_measured_by_asset  {asset: {'dr': n, 'price+dr': n}}: cells with status OK (measured). Cells that are
                               INSUFFICIENT or NO_FOLDS were not evaluated and do not count as a pass.
  H2_dr_cells_pass            bool: some DR-arm cell passes on ANY primary asset. PROTOCOL section 7 H2 says "no
                               deal_lab cell with DR features passes" with no 'both' qualifier, so True falsifies H2.
  H2_dr_cells_pass_on_both_primary  bool: a DR-arm cell passes on EVERY primary asset (the stricter reading of the
                               task spec; reported for transparency, not the protocol rule).
  H2_reading                  'FALSIFIED' (H2_dr_cells_pass), 'NOT_FALSIFIED' (no pass and every primary asset has at
                               least one measured DR cell), or 'NOT_EVALUABLE' (no pass, but some primary asset has no
                               measured DR cell, so "no pass" is vacuous).
  H9                          {asset: {n_cells, cells_sign_positive, cells_sign_negative,
                               cells_positive_bh_significant, cells_negative_bh_significant, median_diff, reading}}
                               Reading: deal_lab's labelled tables (labeller.label_cell on the research slice; rows
                               valid & resolved & not ambiguous; y_up = up barrier first) split by the sign of the
                               built-in feature dist_ema_10 of default_feature_fn (ATR-scaled distance of the close
                               from the 10-bar EMA; > 0 = price above EMA). diff = P(up first | above) - P(up first |
                               below). Two-proportion z (bench.lib.stats.two_prop_test); BH across the 20 cells of each
                               asset. Labels overlap, so the p-values are optimistic; the sign is the main reading.
                               The sign is the majority of the 20 cell differences (counts, not a pooled difference).
  H9_positive_on_both_primary bool: H9 sign positive on both primary assets (cells_sign_positive > cells_sign_negative).
                               PROTOCOL section 7 H9 asks for sign, with significance reported.
  H9_positive_bh_significant_on_both_primary  bool: additionally BH-significant positive cells on each primary asset
                               (reported, not part of the sign rule).
  not_run                     list of [asset, arm, reason]
  runtime_s                   total runner time in seconds
"""
from __future__ import annotations

import json
import shutil
import sys
import time
import warnings
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats as sps

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # repo root, so `bench` imports when run as a script

from bench.run_common import assets, load, out_dir, parse_args, write_json  # noqa: E402
from bench.lib import data, features, stats  # noqa: E402

import deal_lab as dl  # noqa: E402
from deal_lab import features as dlf  # noqa: E402
from deal_lab import labeller as L  # noqa: E402
from deal_lab import phase0 as P  # noqa: E402
from deal_lab import validation as V  # noqa: E402
from deal_lab.study import Study, default_feature_fn  # noqa: E402

RUNNER = "run_deal_lab"
ARMS = ("price", "dr", "price+dr")
DR_ARMS = ("dr", "price+dr")          # arms that contain DR features (H2)
HOLDOUT_LOCK = "holdout.lock.json"
WEEKLY_TRAIN = 520        # weeks (about 10 years); DEVIATIONS note 1 in the module docstring
WEEKLY_TEST = 130         # weeks (about 2.5 years)
HOLDOUT_MONTHS = 12
BAR_SECONDS_WEEK = 604800
DIST_EMA_NAME = "dist_ema_10"
NY = "America/New_York"
H_MAX = int(L.H_GRID[-1])  # deal_lab purge / embargo in entry bars (validation.walk_forward defaults)


def calibrate_kwargs(run: str) -> dict:
    """dev: fewer null markets and seeds to keep the run short. run1: deal_lab defaults (no keywords)."""
    if run == "dev":
        return {"n_null": 6, "seeds": (0, 1)}
    return {}


def weekly_entry_and_path(daily: pd.DataFrame):
    """Entry = weekly bars stamped at the open of the week's first session (09:30 NY); path = daily sessions stamped
    at 09:30 NY. Both tz-aware, stamp='open'."""
    d = data.check_daily(daily)
    wk = data.weekly(d)                                   # bench.lib.data: weeks ending Friday
    key = d["date"].dt.to_period("W-FRI")
    g = d.groupby(key, sort=True)["date"]
    first = g.min().reset_index(drop=True)
    last = g.max().reset_index(drop=True)
    assert len(first) == len(wk), "weekly grouping mismatch"
    assert (last == wk["week_end"]).all(), "week_end mismatch"
    entry = pd.DataFrame({
        "ts": (first + pd.Timedelta(hours=9, minutes=30)).dt.tz_localize(NY),
        "open": wk["open"].to_numpy(), "high": wk["high"].to_numpy(), "low": wk["low"].to_numpy(),
        "close": wk["close"].to_numpy(), "volume": wk["volume"].to_numpy(),
    })
    path = pd.DataFrame({
        "ts": (d["date"] + pd.Timedelta(hours=9, minutes=30)).dt.tz_localize(NY),
        "open": d["open"].to_numpy(), "high": d["high"].to_numpy(), "low": d["low"].to_numpy(),
        "close": d["close"].to_numpy(), "volume": d["volume"].to_numpy(),
    })
    return entry, path


def dr_feature_fn(e: pd.DataFrame) -> np.ndarray:
    """Arm 'dr': bench.lib.features.dr_features on the weekly entry frame (causal at the weekly close)."""
    return features.dr_features(e[["open", "high", "low", "close"]].reset_index(drop=True)).to_numpy(dtype=float)


def combined_feature_fn(e: pd.DataFrame) -> np.ndarray:
    """Arm 'price+dr': deal_lab built-in features first (dlf.FEATURES order), then the DR features."""
    return np.hstack([default_feature_fn(e), dr_feature_fn(e)])


ARM_FN = {"price": default_feature_fn, "dr": dr_feature_fn, "price+dr": combined_feature_fn}


def arm_tag(arm: str) -> str:
    """File-name tag of an arm ('price+dr' -> 'price_dr')."""
    return arm.replace("+", "_")


def dr_frame_fn(ohlc: pd.DataFrame) -> pd.DataFrame:
    return features.dr_features(ohlc[["open", "high", "low", "close"]])


def fold_info(n_research: int, entry_ts: pd.Series) -> dict:
    """The walk-forward folds deal_lab's phase0 will use (validation.walk_forward with the same settings), so the
    calendar of the first test window and the resolve rate a cell needs are on the record."""
    folds = V.walk_forward(n_research, WEEKLY_TRAIN, WEEKLY_TEST, purge=H_MAX, embargo=H_MAX)
    if not folds:
        return {"folds": 0, "first_test_index": None, "first_test_ts": None,
                "max_test_rows": 0, "min_resolve_rate_for_pass": None}
    first = int(folds[0][1][0])
    max_rows = int(sum(len(te) for _, te in folds))
    return {"folds": len(folds), "first_test_index": first, "first_test_ts": str(entry_ts.iloc[first]),
            "max_test_rows": max_rows,
            "min_resolve_rate_for_pass": round(P.MIN_RESOLVED_TEST / max_rows, 3) if max_rows else None}


def h9_table(st: Study, ds) -> pd.DataFrame:
    """H9 from deal_lab's labelled tables on the research slice (see the module docstring)."""
    tab, path_r, X, _sub = st.tables(ds)
    ema = X[:, dlf.FEATURES.index(DIST_EMA_NAME)]        # default_feature_fn columns follow dlf.FEATURES
    fin = np.isfinite(ema)
    rows = []
    for k, H in st.cells:
        lab = L.label_cell(tab, k, H, path_r)
        use = lab["valid"] & lab["resolved"] & ~lab["ambiguous"] & fin
        y = lab["y_up"].astype(bool)
        above = use & (ema > 0)
        below = use & (ema <= 0)
        n1, n2 = int(above.sum()), int(below.sum())
        k1, k2 = int((y & above).sum()), int((y & below).sum())
        t = stats.two_prop_test(k1, n1, k2, n2)
        z = t["z"]
        p2 = float(2 * sps.norm.sf(abs(z))) if np.isfinite(z) else float("nan")
        rows.append({"k": k, "H": H, "n_above": n1, "n_below": n2,
                     "p_up_above": t["rate1"], "p_up_below": t["rate2"],
                     "diff": (t["rate1"] - t["rate2"]) if np.isfinite(t["rate1"]) else float("nan"),
                     "z": z, "p_two_sided": p2, "p_one_sided_above_gt_below": t["p_one_sided"]})
    df = pd.DataFrame(rows)
    p = df["p_two_sided"].to_numpy(dtype=float)
    ok = np.isfinite(p)
    bh = np.zeros(len(df), dtype=bool)
    if ok.any():
        bh[ok] = stats.bh(p[ok], 0.05)
    df["bh_significant"] = bh
    return df


def h9_summary(df: pd.DataFrame) -> dict:
    d = df["diff"].to_numpy(dtype=float)
    pos = int(np.nansum(d > 0))
    neg = int(np.nansum(d < 0))
    return {"n_cells": int(len(df)),
            "cells_sign_positive": pos,
            "cells_sign_negative": neg,
            "cells_positive_bh_significant": int((df["bh_significant"] & (df["diff"] > 0)).sum()),
            "cells_negative_bh_significant": int((df["bh_significant"] & (df["diff"] < 0)).sum()),
            "median_diff": float(np.nanmedian(d)) if np.isfinite(d).any() else None,
            "reading": ("above EMA -> up barrier first MORE often" if pos > neg
                        else "above EMA -> up barrier first LESS often" if neg > pos else "no sign")}


def h9_flags(h9: dict, primary: list) -> dict:
    """PROTOCOL H9: sign positive on every primary asset (significance reported separately)."""
    have = bool(primary) and all(a in h9 for a in primary)
    sign_pos = have and all(h9[a]["cells_sign_positive"] > h9[a]["cells_sign_negative"] for a in primary)
    sig_pos = have and all(h9[a]["cells_positive_bh_significant"] > 0 for a in primary)
    return {"H9_positive_on_both_primary": bool(sign_pos),
            "H9_positive_bh_significant_on_both_primary": bool(sig_pos)}


def h2_reading(dr_pass: dict, dr_measured: dict, primary: list) -> dict:
    """PROTOCOL H2. dr_pass / dr_measured: {asset: {arm: int}} over the DR arms only."""
    per_asset_pass = {a: int(sum(dr_pass.get(a, {}).values())) for a in primary}
    any_pass = any(per_asset_pass[a] > 0 for a in primary)
    both_pass = bool(primary) and all(per_asset_pass[a] > 0 for a in primary)
    evaluable = bool(primary) and all(sum(dr_measured.get(a, {}).values()) > 0 for a in primary)
    reading = "FALSIFIED" if any_pass else ("NOT_FALSIFIED" if evaluable else "NOT_EVALUABLE")
    return {"H2_dr_cells_pass": bool(any_pass),
            "H2_dr_cells_pass_on_both_primary": bool(both_pass),
            "H2_reading": reading}


def alignment_reading(al: dict) -> dict:
    """Dataset.alignment() output -> the value a consumer should read (see known issue d)."""
    rates = {int(s): float(v) for s, v in al["match_rate"].items()}
    finite = {s: v for s, v in rates.items() if np.isfinite(v)}
    best = max(finite.values()) if finite else None
    tied = sorted(s for s, v in finite.items() if v == best) if best is not None else []
    reported = 0 if 0 in tied else int(al["best_shift"])
    return {"best_shift": int(al["best_shift"]), "tied_best_shifts": tied,
            "reported_shift": reported, "shift0_match_rate": rates.get(0)}


def prepare_workdir(workdir: Path, run: str) -> None:
    """run1 is a single run: an existing workdir stops it. Dev reruns clear everything except the hold-out lock, which
    records the carve (and any hold-out opening) and must persist."""
    if not workdir.exists():
        return
    if run == "run1":
        raise RuntimeError(f"{workdir} exists: run1 was already started here and is never repeated")
    for p in workdir.iterdir():
        if p.name == HOLDOUT_LOCK:
            continue
        shutil.rmtree(p) if p.is_dir() else p.unlink()


def run_arm(run: str, asset, arm: str, daily: pd.DataFrame) -> dict:
    t0 = time.time()
    entry, path = weekly_entry_and_path(daily)
    rec = {"asset": asset.name, "arm": arm, "primary": asset.primary,
           "fill_unreliable": asset.trade_mode == "next_close",
           "weeks_total": int(len(entry)), "path_bars_total": int(len(path)),
           "train": WEEKLY_TRAIN, "test": WEEKLY_TEST, "calibrate": calibrate_kwargs(run)}

    workdir = out_dir(run, RUNNER) / f"work_{asset.name}_{arm_tag(arm)}"
    prepare_workdir(workdir, run)
    with warnings.catch_warnings(record=True) as wrec:
        warnings.simplefilter("always")
        ds = dl.Dataset(entry, path, asset.name, entry_bar_seconds=BAR_SECONDS_WEEK, stamp="open")
    rec["entry_warnings"] = [str(w.message)[:200] for w in wrec]
    rec["alignment"] = ds.alignment()
    rec["sub_per_entry"] = int(ds.sub_per_entry)
    rec["path_bars_per_entry_measured"] = round(len(ds.path) / len(ds.entry), 3)
    rec["bar_seconds"] = int(ds.bar_seconds)

    st = Study([ds], workdir=workdir, feature_fn=ARM_FN[arm], train=WEEKLY_TRAIN, test=WEEKLY_TEST)
    hold = st.carve_holdout(months=HOLDOUT_MONTHS)
    rec["weeks_holdout"] = int(hold["holdout_bars"].iloc[0])
    rec["weeks_research"] = int(hold["research_bars"].iloc[0])
    rec.update(fold_info(rec["weeks_research"], ds.entry["ts"]))

    need = WEEKLY_TRAIN + 2 * H_MAX + WEEKLY_TEST
    if rec["weeks_research"] < need:
        rec.update({"status": "NO_FOLDS_INSUFFICIENT_ROWS", "runtime_s": round(time.time() - t0, 1),
                    "reason": f"{asset.name} {arm}: research weeks {rec['weeks_research']} < train + 2*{H_MAX} + test = {need}"})
        write_json(out_dir(run, RUNNER) / f"verdict_{asset.name}_{arm_tag(arm)}.json", rec)
        return rec

    rec["correlation"] = st.correlation_structure()
    st.calibrate(verbose=False, **rec["calibrate"])
    df = st.phase0(verbose=False)
    v = st.verdict(df)

    cells_path = out_dir(run, RUNNER) / f"cells_{asset.name}_{arm_tag(arm)}.csv"
    df.to_csv(cells_path, index=False)
    rec.update({
        "status": "OK",
        "status_counts": {str(s): int(c) for s, c in df["status"].value_counts().items()},
        "verdict": v["verdict"], "cells_ok": v["cells_ok"], "cells_passing": v["cells_passing"],
        "cells_ci_excludes_zero": v["cells_ci_excludes_zero"], "mean_dLL": v["mean_dLL"],
        "effective_directions": v["effective_directions"], "note": v["note"],
        "passing_cells": [{"k": float(r.k), "H": int(r.H)} for r in df[df["pass"]].itertuples()],
        "cells_csv": cells_path.name,
        "runtime_s": round(time.time() - t0, 1),
    })
    if arm == "price":
        h9 = h9_table(st, ds)
        h9.to_csv(out_dir(run, RUNNER) / f"h9_{asset.name}.csv", index=False)
        rec["h9"] = h9_summary(h9)
    write_json(out_dir(run, RUNNER) / f"verdict_{asset.name}_{arm_tag(arm)}.json", rec)
    return rec


def main():
    args = parse_args("deal_lab 1.1 benchmark (PROTOCOL section 6, H2 DR part, H9)")
    run = args.run
    t_all = time.time()
    results: dict = {}
    not_run: list = []
    checks: dict = {}
    summary_assets: dict = {}
    primary: list = []
    for asset in assets(run, args.assets):
        if asset.primary:
            primary.append(asset.name)
        daily = load(asset)
        entry, _ = weekly_entry_and_path(daily)
        # causality checks before the run
        mism = features.truncation_check(dr_frame_fn, entry.drop(columns="ts"), n_points=40)
        lk = dlf.leakage_check(entry)
        checks[asset.name] = {"dr_truncation_mismatches": [[int(r), str(c)] for r, c in mism],
                              "deal_lab_leakage_check_passed": bool(lk["passed"])}
        summary_assets[asset.name] = {}
        for arm in ARMS:
            rec = run_arm(run, asset, arm, daily)
            results[(asset.name, arm)] = rec
            if rec["status"] != "OK":
                not_run.append([asset.name, arm, rec.get("reason", rec["status"])])
            keep = ("status", "verdict", "cells_ok", "cells_passing", "cells_ci_excludes_zero", "status_counts",
                    "weeks_research", "weeks_holdout", "folds", "first_test_ts", "max_test_rows",
                    "min_resolve_rate_for_pass", "sub_per_entry", "path_bars_per_entry_measured",
                    "runtime_s", "fill_unreliable", "cells_csv")
            summary_assets[asset.name][arm] = {k: rec.get(k) for k in keep}
            summary_assets[asset.name][arm]["verdict_json"] = f"verdict_{asset.name}_{arm_tag(arm)}.json"
            print(f"{asset.name} {arm}: {rec['status']} verdict={rec.get('verdict')} "
                  f"passing={rec.get('cells_passing')} runtime={rec.get('runtime_s')}s", flush=True)

    def passes(asset_name: str, arm: str) -> int:
        r = results.get((asset_name, arm))
        return int(r["cells_passing"] or 0) if r and r["status"] == "OK" else 0

    def measured(asset_name: str, arm: str) -> int:
        r = results.get((asset_name, arm))
        return int((r.get("status_counts") or {}).get("OK", 0)) if r and r["status"] == "OK" else 0

    h2_pass = {a: {arm: passes(a, arm) for arm in DR_ARMS} for a in primary}
    h2_meas = {a: {arm: measured(a, arm) for arm in DR_ARMS} for a in primary}
    h2 = h2_reading(h2_pass, h2_meas, primary)

    h9 = {a: results[(a, "price")]["h9"] for a in primary
          if (a, "price") in results and results[(a, "price")]["status"] == "OK"}
    h9_rule = h9_flags(h9, primary)

    alignment = {}
    for (a, arm), rec in results.items():
        if arm == "price" and "alignment" in rec:
            al = rec["alignment"]
            alignment[a] = {**alignment_reading(al),
                            "match_rate": {str(s): v for s, v in al["match_rate"].items()},
                            "path_step_seconds": al["path_step_seconds"]}

    summary = {
        "run": run,
        "settings": {
            "train": WEEKLY_TRAIN, "test": WEEKLY_TEST,
            "purge_embargo_entries": H_MAX,
            "holdout_months": HOLDOUT_MONTHS,
            "arms": list(ARMS),
            "calibrate": calibrate_kwargs(run) or "deal_lab defaults",
            "deviations": ["train/test scaled to weekly entries (deal_lab defaults give no fold): 520/130 weeks, "
                           "rolling folds with purge=embargo=48 weeks; first test week per arm in assets.*.*.first_test_ts "
                           "(PROTOCOL section 3 does not cover this; needs a DEVIATIONS.md entry before run1)",
                           "arm 'price+dr' added: PROTOCOL section 6 reads as built-in features + F2 in one set",
                           "dev only: calibrate n_null=6, seeds=(0,1)",
                           "run1 workdir guard: an existing run1 workdir stops the run"],
            "library_issues": [
                "sub_per_entry = 7 for weekly entries over daily paths (measured about 4.9-5.0): exit_bars spans, uniqueness weights",
                "Study.verdict() cannot be PASS with one dataset per Study (effective_directions 1 < 3)",
                "GSPC62 daily open is not a real price (DEVIATIONS D2): fill_unreliable",
                "Dataset.alignment() shifts by calendar days for weekly-over-daily: best_shift is a tie; use reported_shift / shift0_match_rate"],
        },
        "primary_assets": primary,
        "assets": summary_assets,
        "leakage_checks": checks,
        "alignment": alignment,
        "H2_dr_cells_pass_by_asset": h2_pass,
        "H2_dr_cells_measured_by_asset": h2_meas,
        **h2,
        "H9": h9,
        **h9_rule,
        "not_run": not_run,
        "runtime_s": round(time.time() - t_all, 1),
    }
    write_json(out_dir(run, RUNNER) / "summary.json", summary)
    print(json.dumps({"H2_reading": h2["H2_reading"], "H2_dr_cells_pass": h2["H2_dr_cells_pass"],
                      "H2_dr_cells_pass_by_asset": h2_pass, "H2_dr_cells_measured_by_asset": h2_meas,
                      "H9_positive_on_both_primary": h9_rule["H9_positive_on_both_primary"],
                      "runtime_s": summary["runtime_s"]}, indent=1), flush=True)


if __name__ == "__main__":
    main()
