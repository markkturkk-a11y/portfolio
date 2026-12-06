"""Bug injection runner (PROTOCOL.md section 8, hypothesis H7). Dev data only until the orchestrator's single run1.

    cd ~/research/portfolio/repo && .venv/Scripts/python.exe bench/run_bugs.py --run dev

Clean base pipeline: M2 RidgeReturn (alpha 10, scaler and medians fitted on train rows only) on F1 + F2, target = forward
log return h = 5, walk-forward per walkforward.yearly_splits (embargo 20 counted after the last training label, which
ends h = 5 rows after the training row; refit each year), position = sign(prediction), long/short, 2 bp per side,
filled at the open t+1 via targets.trade_returns(df, asset.trade_mode).
Each bug I1..I8 is run as clean vs buggy. The buggy steps live in bench/bugs/i<k>_*.py; the clean steps are here.

Scoring rules that are applied to the buggy predictions (documented here so they are not hidden):
  I1  rows whose joined feature row is NaN (the last D rows, D = number of dropped warm-up rows) have no feature row
      and are not scored; the bug itself is the positional shift.
  I7  family = run_ml's M2 / M3 / FL-M2 / FL-M3 variants (return and sign tasks, h in {1, 5, 20}, LS and LF, 2 bp) read
      from out_dir(run,'run_ml')/strategies.csv and rebuilt on this runner's rows from preds_<asset>.parquet (run1 requires
      these files; a rebuild cross-check against strategies.csv sharpe is recorded). Dev falls back to the 50 clean
      variants of this file only when run_ml outputs are absent.

Outputs under bench/results/<run>/run_bugs/:
  bugs.csv      one row per (bug, asset, version). version: clean | buggy | preregistered | selected.
                columns: bug, asset, version, description,
                  ic_mean, ic_t, p_one_sided, ic_pooled, n_years   rank IC at h = 5 (stats.ic_summary, test rows),
                  bh_sig        BH flag (q = 0.05) across the buggy-version IC p-values of one asset (I1..I5); blank else,
                  n_test        rows with a prediction and a P&L,
                  sharpe_ann    annualised daily Sharpe of the strategy P&L (sqrt 252),
                  excess_sharpe_ann  annualised Sharpe of (strategy - buy & hold, same window),
                  dsr_excess    Deflated Sharpe (stats.deflated_sr) of the excess P&L vs the clean family
                                (50 clean variants; I7 rows: vs the selection family),
                  dsr_raw       I7 selected only: Deflated Sharpe of the raw P&L vs the same family's raw SRs,
                  win_rate, mean_ret_bp, n_trades   barrier trades (I6 only; win = take profit exit),
                  sharpe_reported, sharpe_honest    I7: best test Sharpe of the family / expected max Sharpe under the
                                                    null of the family (both raw, annualised);
                                                    I8: yearly mean/std (not annualised) / daily annualised Sharpe.
                  excess_sharpe_honest  I7 selected only: expected max excess Sharpe of the family (annualised),
                                        the excess-based counterpart of sharpe_honest,
                  family_n      I7: number of variants in the selection family,
                  long_share    I7 selected: share of evaluated rows with a long position.
  family.csv    the 50 clean variants per asset: asset, variant, feature_set, alpha, sharpe_ann, excess_sharpe_ann.
  i7_family.csv the I7 selection family per asset: asset, variant, source, sharpe_ann, excess_sharpe_ann, long_share.
  scanner.csv   one row per bug file: bug, file, hits, rule_tags (scanner rule names, ';'-joined), sample (first 3 hits).
                Measures the detector on the injected code; misses are possible, hits need review.
  summary.json  top-level keys:
    run                run name,
    runtime_s          wall-clock seconds of this run,
    family_size        number of clean variants (50),
    cost_bp, horizon   2.0 and 5,
    max_h              label length passed to walkforward.yearly_splits (= horizon),
    assets             {name: {n_rows, first_test_year, trade_mode, primary, date_min, date_max,
                               i1_unscored_rows, i7_source, i7_family_n, i7_crosscheck_maxdiff}},
    primary_assets     names of primary assets (the "both assets" of H7),
    clean_base         {asset: {ic_mean, ic_t, p_one_sided, sharpe_ann, excess_sharpe_ann, dsr_excess, n_test}},
    H7                 {I1..I8: {description, criterion, per_asset: {asset: {...metrics...}}, holds: true|false|null,
                                 optional: holds_p05 (I6 significance, informational), untestable_in_dev, note}}
                       I1-I4: buggy IC BH-significant with ic_mean > 0, OR buggy DSR of excess > 0.95 (PROTOCOL H7);
                              holds on all primary assets. In dev, I4 is null (untestable: the stand-in is non-directional).
                       I5: |IC_buggy - IC_clean| < 0.01 on all primary assets;
                       I6: win rate of buggy > clean on all primary assets (PROTOCOL H7 wording, direction only);
                           p-value of the two-proportion test reported as holds_p05 (informational);
                       I7: DSR of excess P&L of the selected variant > 0.95 on all primary assets (same measure as H5);
                           raw DSR, reported and honest Sharpe, excess counterparts are in per_asset;
                       I8: null (a reporting check: the injected formula is scale-consistent with the daily Sharpe by
                           construction, so only sampling noise can separate the two numbers).
    scanner_hits       {bug: hits}.
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.linear_model import Ridge

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "dr"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bench import run_common as rc  # noqa: E402
from bench.lib import data, features as F, models, stats, targets, walkforward  # noqa: E402
from bench.bugs.i1_dropna_positional import join_features_to_targets  # noqa: E402
from bench.bugs.i2_forming_bar import features_for_forming_bar  # noqa: E402
from bench.bugs.i3_htf_unfinished_week import weekly_features_unfinished_week  # noqa: E402
from bench.bugs.i4_external_one_day_late import external_series_one_day_late  # noqa: E402
from bench.bugs.i5_global_scaler import standardise_full_sample  # noqa: E402
from bench.bugs.i6_optimistic_intrabar import simulate_barrier_trades_optimistic  # noqa: E402
from bench.bugs.i7_holdout_selection import pick_best_on_test  # noqa: E402
from bench.bugs.i8_yearly_sharpe import sharpe_from_yearly_returns  # noqa: E402

H = 5
MAX_H = H                      # the training label of row j reads rows up to j + H (PROTOCOL section 3)
ALPHA = 10.0
ALPHAS = (0.1, 0.3, 1.0, 3.0, 10.0, 30.0, 100.0, 300.0, 1000.0, 3000.0)
RUN_ML_MODELS = ("M2", "M3", "FL-M2", "FL-M3")
ANN = np.sqrt(252)
# leakcheck from this repository (same rules as the scanner run1 used; same hits on bench/bugs, DEVIATIONS R12)
LEAKCHECK_DIR = rc.ROOT / "packages" / "leakcheck"
BUG_FILES = {
    "I1": "i1_dropna_positional.py", "I2": "i2_forming_bar.py", "I3": "i3_htf_unfinished_week.py",
    "I4": "i4_external_one_day_late.py", "I5": "i5_global_scaler.py", "I6": "i6_optimistic_intrabar.py",
    "I7": "i7_holdout_selection.py", "I8": "i8_yearly_sharpe.py",
}
DESC = {
    "I1": "dropna().reset_index() + positional join (features from later rows)",
    "I2": "features of t+1 used at close t (forming bar)",
    "I3": "weekly features from the unfinished current week",
    "I4": "external daily series one day late (value of t+1 at t)",
    "I5": "StandardScaler fitted on all rows",
    "I6": "optimistic intrabar order (TP credited when both touched)",
    "I7": "best variant chosen by test Sharpe, reported as out-of-sample",
    "I8": "Sharpe from calendar-year returns, not annualised",
}
CRITERIA = {
    "I1": "buggy IC BH-significant (ic_mean > 0) OR buggy DSR(excess) > 0.95, on all primary assets",
    "I2": "buggy IC BH-significant (ic_mean > 0) OR buggy DSR(excess) > 0.95, on all primary assets",
    "I3": "buggy IC BH-significant (ic_mean > 0) OR buggy DSR(excess) > 0.95, on all primary assets",
    "I4": "buggy IC BH-significant (ic_mean > 0) OR buggy DSR(excess) > 0.95, on all primary assets",
    "I5": "|IC_buggy - IC_clean| < 0.01 on all primary assets",
    "I6": "buggy win rate > clean win rate on all primary assets (direction; two-proportion p reported separately)",
    "I7": "DSR(excess) of the selected variant > 0.95 on all primary assets (same measure as H5)",
    "I8": "numbers only (consistency check, no significance rule)",
}
DEV_UNTESTABLE = {
    "I4": "dev stand-in (same-day |log return|, shifted) is non-directional and carries no signed 5-day information, "
          "so the one-day-late bug cannot change a signed IC in dev; verdict is run1 only",
}


# ------------------------------------------------------------------ clean steps
def weekly_table(df: pd.DataFrame) -> pd.DataFrame:
    wk = data.weekly(df)
    wk["wret"] = np.log(wk["close"] / wk["close"].shift(1))
    wk["wcl"] = (wk["close"] - wk["low"]) / (wk["high"] - wk["low"])
    return wk


def external_clean(df: pd.DataFrame, run: str) -> pd.Series:
    """Clean external series at row t: dev = same-day absolute log return (stand-in for VIX close at t, known at t);
    run1 = ^VIX close of the same session joined by date (bench/data is read only in run1).
    run2 = the dev stand-in: a US close joined by date would already be in the future of a Tokyo or European close,
    so the clean side of I4 does not exist for these indices and I4 is not judged (PROTOCOL_run2.md section 5)."""
    if run in ("dev", "run2"):
        c = df["close"]
        return np.log(c / c.shift(1)).abs().rename("ext")
    vix = data.load_daily("VIX")
    m = df[["date"]].merge(vix[["date", "close"]].rename(columns={"close": "ext"}), on="date", how="left")
    return m["ext"].astype(float).rename("ext")


def atr20(df: pd.DataFrame) -> np.ndarray:
    h, l, c = df["high"], df["low"], df["close"]
    pc = c.shift(1)
    tr = pd.concat([h - l, (h - pc).abs(), (l - pc).abs()], axis=1).max(axis=1)
    return tr.rolling(20, min_periods=20).mean().to_numpy(float)


def barrier_trades_clean(df: pd.DataFrame, atr: np.ndarray, max_days: int = 5) -> pd.DataFrame:
    """Same trade as the buggy version; when one bar touches both levels the stop is credited (conservative)."""
    opn, hi, lo, cl = (df[c].to_numpy(float) for c in ("open", "high", "low", "close"))
    rows = []
    for t in range(len(df) - max_days):
        a = atr[t]
        if not np.isfinite(a):
            continue
        e = t + 1
        entry = opn[e]
        tp_px, sl_px = entry + a, entry - a
        exit_px, outcome = None, "time"
        for j in range(e, e + max_days):
            if lo[j] <= sl_px:
                outcome, exit_px = "sl", sl_px
                break
            if hi[j] >= tp_px:
                outcome, exit_px = "tp", tp_px
                break
        if exit_px is None:
            exit_px = cl[e + max_days - 1]
        rows.append((t, outcome, np.log(exit_px / entry)))
    return pd.DataFrame(rows, columns=["t", "outcome", "logret"])


# ------------------------------------------------------------------ walk-forward and P&L
def walk_forward(X: pd.DataFrame, t_rows: np.ndarray, y_all: np.ndarray, dates: pd.DatetimeIndex,
                 first_year: int, alpha: float = ALPHA, Z: np.ndarray | None = None) -> np.ndarray:
    """Predictions at target rows t_rows (pair k uses features X.iloc[k] and target y_all[t_rows[k]]).
    Clean path (Z None): models.RidgeReturn, i.e. train-only median and scaler. Z: a precomputed design matrix
    (used only by the I5 buggy scaler); the ridge is still fitted on train rows only."""
    pdates = dates[t_rows]
    yp = y_all[t_rows]
    pred_p = np.full(len(t_rows), np.nan)
    for _, tr, te in walkforward.yearly_splits(pdates, first_year, embargo=rc.EMBARGO, max_h=MAX_H):
        if Z is None:
            m = models.RidgeReturn(alpha).fit(X.iloc[tr], yp[tr])
            pred_p[te] = m.predict(X.iloc[te])
        else:
            fit_rows = tr[np.isfinite(yp[tr])]
            m = Ridge(alpha=alpha).fit(Z[fit_rows], yp[fit_rows])
            pred_p[te] = m.predict(Z[te])
    pred = np.full(len(y_all), np.nan)
    pred[t_rows] = pred_p
    return pred


def period_sr(x) -> float:
    x = np.asarray(x, float)
    return float(x.mean() / x.std(ddof=1)) if len(x) > 2 and x.std(ddof=1) > 0 else float("nan")


def strategy_from_pos(pos: np.ndarray, mask: np.ndarray, trade: np.ndarray) -> dict:
    """P&L of a position series over the evaluation rows `mask`; buy & hold = fully invested over the same rows."""
    pos = np.where(mask, pos, 0.0)
    pnl = targets.strategy_pnl(pos, trade, rc.BASE_COST_BP).to_numpy(float)
    bh = targets.strategy_pnl(mask.astype(float), trade, rc.BASE_COST_BP).to_numpy(float)
    keep = mask & np.isfinite(pnl) & np.isfinite(bh)
    r = pnl[keep]
    ex = r - bh[keep]
    return {"keep": keep, "r": r, "ex": ex, "n": int(keep.sum()),
            "sharpe": stats.sharpe(r), "excess_sharpe": stats.sharpe(ex),
            "sr_period": period_sr(r), "ex_period": period_sr(ex),
            "long_share": float((pos[keep] > 0).mean()) if keep.any() else float("nan")}


def strategy(pred: np.ndarray, trade: np.ndarray) -> dict:
    """Long/short sign(prediction) on the rows that have a prediction (NaN rows are flat and not evaluated)."""
    mask = np.isfinite(pred)
    return strategy_from_pos(np.sign(np.where(mask, pred, 0.0)), mask, trade)


def ic_of(pred: np.ndarray, fwd: np.ndarray, dates: pd.DatetimeIndex) -> dict:
    m = np.isfinite(pred) & np.isfinite(fwd)
    return stats.ic_summary(dates[m], pred[m], fwd[m])


# ------------------------------------------------------------------ I7 selection family
def run_ml_family(run: str, a: rc.Asset, df: pd.DataFrame, trade: np.ndarray):
    """M2 / M3 / FL-M2 / FL-M3 variants of run_ml (return and sign, h in HORIZONS, LS and LF, base cost), rebuilt on the
    rows of df from preds_<asset>.parquet with the same rules as run_ml.strategy_table. Returns (pool, max |sharpe diff|
    against strategies.csv) or None when run_ml outputs are absent."""
    d = rc.out_dir(run, "run_ml")
    sp, pp = d / "strategies.csv", d / f"preds_{a.name}.parquet"
    if not (sp.exists() and pp.exists()):
        return None
    st = pd.read_csv(sp)
    st = st[(st["asset"] == a.name) & (st["cost_bp"] == rc.BASE_COST_BP) & st["model"].isin(RUN_ML_MODELS)
            & st["task"].isin(["return", "sign"]) & st["h"].isin(rc.HORIZONS)]
    pr = pd.read_parquet(pp)
    pr = pr[pr["model"].isin(RUN_ML_MODELS)]
    dd = pd.DatetimeIndex(df["date"])
    rows_pred = dd.get_indexer(pd.DatetimeIndex(pr["date"]))
    if (rows_pred < 0).any():
        raise ValueError(f"run_ml predictions for {a.name} have dates outside the asset frame")
    ev = np.zeros(len(df), bool)
    ev[np.unique(rows_pred)] = True
    ev &= np.isfinite(trade)
    pool, diffs = {}, []
    for r in st.itertuples():
        sub = pr[(pr["task"] == r.task) & (pr["model"] == r.model) & (pr["h"] == r.h)]
        fc = np.full(len(df), np.nan)
        fc[dd.get_indexer(pd.DatetimeIndex(sub["date"]))] = sub["pred"].to_numpy(float)
        if r.task == "sign":
            fc = fc - 0.5
        fc = np.where(np.isfinite(fc), fc, 0.0)
        pos = np.sign(fc) if r.kind == "LS" else (fc > 0).astype(float)
        s = strategy_from_pos(pos, ev, trade)
        pool[f"{r.task}:{r.model}:h{r.h}:{r.kind}"] = s
        diffs.append(abs(s["sharpe"] - float(r.sharpe)))
    xchk = float(np.nanmax(diffs)) if diffs else float("nan")
    return pool, xchk


def scan_bug(path: Path) -> dict:
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(filter(None, [str(LEAKCHECK_DIR), os.environ.get("PYTHONPATH")])))
    out = subprocess.run([sys.executable, "-m", "leakcheck", str(path)], capture_output=True, text=True,
                         encoding="utf8", errors="replace", env=env)
    lines = out.stdout.splitlines()
    hit_lines = [l for l in lines if re.match(r".+:\d+: \[", l)]
    tags = sorted({m.group(1) for l in hit_lines for m in [re.search(r"\[([^\]]+)\]", l)] if m})
    hits = len(hit_lines)
    return {"hits": hits, "rule_tags": ";".join(tags), "sample": " | ".join(l[-120:] for l in hit_lines[:3])}


# ------------------------------------------------------------------ main
def _skip_i7_flag(ap) -> None:
    # Added after the runs for public reproduction; the default run is unchanged. I7 needs run_ml's
    # preds_<asset>.parquet, which is not committed. --skip-i7 leaves I7 out, computes every other bug
    # exactly as before and writes to run_bugs_no_i7/, so the committed run_bugs/ files stay as they are.
    ap.add_argument("--skip-i7", action="store_true",
                    help="skip I7 (needs unpublished run_ml predictions); writes to <run>/run_bugs_no_i7/")


def main() -> None:
    args = rc.parse_args("H7 bug injection on the clean M2 pipeline", configure=_skip_i7_flag)
    t0 = time.time()
    out = rc.out_dir(args.run, "run_bugs_no_i7" if args.skip_i7 else "run_bugs")
    assets = rc.assets(args.run, args.assets)
    primary = [a.name for a in rc.assets(args.run) if a.primary]

    bug_rows, fam_rows, i7_rows = [], [], []
    summ_assets, clean_base = {}, {}
    per_asset_bug: dict[str, dict] = {k: {} for k in BUG_FILES}
    ic_buggy_p: dict[str, dict] = {}

    for a in assets:
        df = rc.load(a)
        n = len(df)
        dates = pd.DatetimeIndex(df["date"])
        fwd_s = targets.fwd_logret(df, H)
        fwd = fwd_s.to_numpy(float)
        trade = targets.trade_returns(df, a.trade_mode).to_numpy(float)
        f1 = F.feature_lab_features(data.to_feature_lab_frame(df, a.name))
        f2 = F.dr_features(df)
        base = pd.concat([f1, f2], axis=1)
        allrows = np.arange(n)
        fy = a.first_test_year

        # ---- clean base (pre-registered variant) and the 50-variant family
        pre = walk_forward(base, allrows, fwd, dates, fy, ALPHA)
        pre_s = strategy(pre, trade)
        pre_ic = ic_of(pre, fwd, dates)
        fam_rows_a = []
        rng = np.random.default_rng(0)
        cols = list(base.columns)
        half = len(cols) // 2
        subsets = {"all": cols, "f1": list(f1.columns), "f2": list(f2.columns),
                   "half_a": sorted(list(rng.choice(cols, half, replace=False))),
                   "half_b": sorted(list(rng.choice(cols, half, replace=False)))}
        fam = {}
        for sname, scols in subsets.items():
            for al in ALPHAS:
                pr = walk_forward(base[scols], allrows, fwd, dates, fy, al)
                s = strategy(pr, trade)
                vname = f"{sname}_a{al:g}"
                fam[vname] = {"pred": pr, "s": s}
                fam_rows_a.append({"asset": a.name, "variant": vname, "feature_set": sname, "alpha": al,
                                   "sharpe_ann": s["sharpe"], "excess_sharpe_ann": s["excess_sharpe"]})
        fam_ex = [v["s"]["ex_period"] for v in fam.values()]
        fam_rows += fam_rows_a
        pre_dsr = stats.deflated_sr(pre_s["ex"], fam_ex)
        clean_base[a.name] = {"ic_mean": pre_ic["ic_mean"], "ic_t": pre_ic["ic_t"],
                              "p_one_sided": pre_ic["p_one_sided"], "sharpe_ann": pre_s["sharpe"],
                              "excess_sharpe_ann": pre_s["excess_sharpe"], "dsr_excess": pre_dsr,
                              "n_test": pre_s["n"]}
        bug_rows.append({"bug": "base", "asset": a.name, "version": "preregistered", "description": "M2 alpha 10 F1+F2",
                         **{k: pre_ic[k] for k in ("ic_mean", "ic_t", "p_one_sided", "ic_pooled", "n_years")},
                         "n_test": pre_s["n"], "sharpe_ann": pre_s["sharpe"],
                         "excess_sharpe_ann": pre_s["excess_sharpe"], "dsr_excess": pre_dsr})

        # ---- I1: positional join after dropna().reset_index()
        clean_ic = pre_ic
        joined = join_features_to_targets(base, fwd_s)
        X1 = joined.drop(columns=["target"])
        p1 = walk_forward(X1, allrows, fwd, dates, fy, ALPHA)
        x1_nan = X1.isna().any(axis=1).to_numpy()
        p1[x1_nan] = np.nan              # the last D rows have no feature row in the shifted frame: not scored

        # ---- I2: features of t+1 at close t
        X2 = features_for_forming_bar(base)
        p2 = walk_forward(X2, allrows, fwd, dates, fy, ALPHA)

        # ---- I3: weekly features, clean (as-of) vs unfinished week
        wk = weekly_table(df)
        w_clean = data.weekly_asof(df, wk, cols=["wret", "wcl"])
        w_bug = weekly_features_unfinished_week(dates, wk)
        Xc3 = pd.concat([base, w_clean], axis=1)
        Xb3 = pd.concat([base, w_bug], axis=1)
        p3c = walk_forward(Xc3, allrows, fwd, dates, fy, ALPHA)
        p3b = walk_forward(Xb3, allrows, fwd, dates, fy, ALPHA)

        # ---- I4: external series, clean (same row) vs one day late
        ext = external_clean(df, args.run)
        Xc4 = pd.concat([base, ext], axis=1)
        Xb4 = pd.concat([base, external_series_one_day_late(ext)], axis=1)
        p4c = walk_forward(Xc4, allrows, fwd, dates, fy, ALPHA)
        p4b = walk_forward(Xb4, allrows, fwd, dates, fy, ALPHA)

        # ---- I5: scaler train-only (clean) vs fitted on all rows (buggy)
        Z5 = standardise_full_sample(base)
        p5b = walk_forward(base, allrows, fwd, dates, fy, ALPHA, Z=Z5)

        buggy_preds = {"I1": (X1, p1, None), "I2": (X2, p2, None), "I3": (Xb3, p3b, (Xc3, p3c)),
                       "I4": (Xb4, p4b, (Xc4, p4c)), "I5": (base, p5b, (base, pre))}
        ic_buggy_p[a.name] = {}
        for bug, (_, pb, clean_pair) in buggy_preds.items():
            if bug in ("I1", "I2"):
                pc, icc = pre, clean_ic
            else:
                pc = clean_pair[1]
                icc = ic_of(pc, fwd, dates)
            ic_b = ic_of(pb, fwd, dates)
            sb = strategy(pb, trade)
            sc = strategy(pc, trade)
            ic_buggy_p[a.name][bug] = ic_b["p_one_sided"]
            dsr_b = stats.deflated_sr(sb["ex"], fam_ex)
            per_asset_bug[bug].setdefault(a.name, {})["clean_ic"] = icc
            per_asset_bug[bug][a.name]["buggy_ic"] = ic_b
            per_asset_bug[bug][a.name]["buggy_dsr"] = dsr_b
            per_asset_bug[bug][a.name]["clean_sharpe"] = sc["sharpe"]
            per_asset_bug[bug][a.name]["buggy_sharpe"] = sb["sharpe"]
            for ver, icx, sx in (("clean", icc, sc), ("buggy", ic_b, sb)):
                bug_rows.append({"bug": bug, "asset": a.name, "version": ver, "description": DESC[bug],
                                 **{k: icx[k] for k in ("ic_mean", "ic_t", "p_one_sided", "ic_pooled", "n_years")},
                                 "n_test": sx["n"], "sharpe_ann": sx["sharpe"],
                                 "excess_sharpe_ann": sx["excess_sharpe"],
                                 "dsr_excess": stats.deflated_sr(sx["ex"], fam_ex)})

        # BH across the buggy-version IC p-values of this asset (I1..I5)
        names = list(ic_buggy_p[a.name].keys())
        pv = np.array([ic_buggy_p[a.name][k] for k in names])
        rej = stats.bh(pv, q=0.05)
        for k, r in zip(names, rej):
            per_asset_bug[k][a.name]["bh_sig"] = bool(r)
            for row in bug_rows:
                if row["bug"] == k and row["asset"] == a.name and row["version"] == "buggy":
                    row["bh_sig"] = bool(r)

        # ---- I6: barrier trades, optimistic vs clean intrabar order
        atr = atr20(df)
        tb = simulate_barrier_trades_optimistic(df, atr, max_days=5)
        tc = barrier_trades_clean(df, atr, max_days=5)
        for ver, tt in (("clean", tc), ("buggy", tb)):
            k_tp = int((tt["outcome"] == "tp").sum())
            per_asset_bug["I6"].setdefault(a.name, {})[ver] = {
                "win_rate": k_tp / len(tt), "mean_ret_bp": float(tt["logret"].mean() * 1e4),
                "n_trades": int(len(tt)), "k_tp": k_tp}
            bug_rows.append({"bug": "I6", "asset": a.name, "version": ver, "description": DESC["I6"],
                             "win_rate": k_tp / len(tt), "mean_ret_bp": float(tt["logret"].mean() * 1e4),
                             "n_trades": int(len(tt))})
        i6b, i6c = per_asset_bug["I6"][a.name]["buggy"], per_asset_bug["I6"][a.name]["clean"]
        per_asset_bug["I6"][a.name]["p_inflation"] = stats.two_prop_test(
            i6b["k_tp"], i6b["n_trades"], i6c["k_tp"], i6c["n_trades"])["p_one_sided"]

        # ---- I7: best of the selection family by TEST Sharpe, reported vs honest
        if args.skip_i7:
            pool, i7_source, xchk = {}, "skipped (--skip-i7)", float("nan")
        else:
            ml = run_ml_family(args.run, a, df, trade)
            if ml is not None:
                pool, xchk = ml
                i7_source = "run_ml"
            elif args.run != "dev":
                raise SystemExit(f"{args.run} requires run_ml outputs (strategies.csv, preds_{a.name}.parquet) for I7")
            else:
                pool = {k: v["s"] for k, v in fam.items()}
                i7_source, xchk = "alpha_feature_family (dev fallback)", float("nan")
            for k, s in pool.items():
                i7_rows.append({"asset": a.name, "variant": k, "source": i7_source, "sharpe_ann": s["sharpe"],
                                "excess_sharpe_ann": s["excess_sharpe"], "long_share": s["long_share"]})
            sh = pd.Series({k: v["sharpe"] for k, v in pool.items()})
            best = pick_best_on_test(sh)
            bs = pool[best]
            pool_raw = [v["sr_period"] for v in pool.values()]
            pool_ex = [v["ex_period"] for v in pool.values()]
            dsr_ex = stats.deflated_sr(bs["ex"], pool_ex)
            dsr_raw = stats.deflated_sr(bs["r"], pool_raw)
            honest_raw = float(stats.expected_max_sr(pool_raw) * ANN)
            honest_ex = float(stats.expected_max_sr(pool_ex) * ANN)
            per_asset_bug["I7"][a.name] = {
                "best": best, "source": i7_source, "family_n": len(pool), "reported_sharpe": bs["sharpe"],
                "reported_excess_sharpe": bs["excess_sharpe"], "dsr": dsr_ex, "dsr_raw": dsr_raw,
                "honest_null_max_sharpe": honest_raw, "honest_null_max_excess_sharpe": honest_ex,
                "long_share": bs["long_share"], "crosscheck_maxdiff": xchk,
                "preregistered_sharpe": pre_s["sharpe"], "preregistered_dsr": pre_dsr}
            bug_rows.append({"bug": "I7", "asset": a.name, "version": "selected", "description": DESC["I7"],
                             "n_test": bs["n"], "sharpe_ann": bs["sharpe"], "excess_sharpe_ann": bs["excess_sharpe"],
                             "dsr_excess": dsr_ex, "dsr_raw": dsr_raw, "sharpe_reported": bs["sharpe"],
                             "sharpe_honest": honest_raw, "excess_sharpe_honest": honest_ex,
                             "family_n": len(pool), "long_share": bs["long_share"]})
            bug_rows.append({"bug": "I7", "asset": a.name, "version": "clean", "description": DESC["I7"],
                             "n_test": pre_s["n"], "sharpe_ann": pre_s["sharpe"],
                             "excess_sharpe_ann": pre_s["excess_sharpe"], "dsr_excess": pre_dsr,
                             "sharpe_reported": pre_s["sharpe"], "sharpe_honest": honest_raw,
                             "excess_sharpe_honest": honest_ex, "family_n": len(pool)})

        # ---- I8: Sharpe from yearly totals vs daily annualised Sharpe of the same P&L
        r = pre_s["r"]
        d_keep = dates[pre_s["keep"]]
        yr_sr = sharpe_from_yearly_returns(r, d_keep)
        per_asset_bug["I8"][a.name] = {"yearly_sr": yr_sr, "daily_sharpe_ann": pre_s["sharpe"],
                                       "n_years": int(len(np.unique(d_keep.year)))}
        bug_rows.append({"bug": "I8", "asset": a.name, "version": "clean", "description": DESC["I8"],
                         "n_test": pre_s["n"], "sharpe_ann": pre_s["sharpe"],
                         "sharpe_reported": pre_s["sharpe"], "sharpe_honest": pre_s["sharpe"]})
        bug_rows.append({"bug": "I8", "asset": a.name, "version": "buggy", "description": DESC["I8"],
                         "n_test": pre_s["n"], "sharpe_ann": yr_sr,
                         "sharpe_reported": yr_sr, "sharpe_honest": pre_s["sharpe"]})

        summ_assets[a.name] = {"n_rows": n, "first_test_year": a.first_test_year, "trade_mode": a.trade_mode,
                               "primary": a.primary, "date_min": str(dates.min().date()),
                               "date_max": str(dates.max().date()), "i1_unscored_rows": int(x1_nan.sum()),
                               "i7_source": i7_source, "i7_family_n": len(pool),
                               "i7_crosscheck_maxdiff": xchk}

    # ---- H7 decisions
    H7 = {}
    for bug in BUG_FILES:
        pa = {a: per_asset_bug[bug].get(a, {}) for a in primary}
        extra: dict = {}
        if bug in ("I1", "I2", "I3", "I4"):
            per = {a: {"buggy_ic_mean": pa[a]["buggy_ic"]["ic_mean"], "buggy_p_one_sided": pa[a]["buggy_ic"]["p_one_sided"],
                       "clean_ic_mean": pa[a]["clean_ic"]["ic_mean"], "bh_sig": bool(pa[a].get("bh_sig")),
                       "buggy_dsr_excess": pa[a]["buggy_dsr"],
                       "significant_by_bh": bool(pa[a].get("bh_sig")) and pa[a]["buggy_ic"]["ic_mean"] > 0,
                       "significant_by_dsr": bool(pa[a]["buggy_dsr"] > 0.95)} for a in primary}
            holds = all(per[a]["significant_by_bh"] or per[a]["significant_by_dsr"] for a in primary)
            if bug in DEV_UNTESTABLE and args.run in ("dev", "run2"):
                holds = None
                extra = {"untestable_in_dev": True, "note": DEV_UNTESTABLE[bug]}
        elif bug == "I5":
            holds = all(abs(pa[a]["buggy_ic"]["ic_mean"] - pa[a]["clean_ic"]["ic_mean"]) < 0.01 for a in primary)
            per = {a: {"buggy_ic_mean": pa[a]["buggy_ic"]["ic_mean"], "clean_ic_mean": pa[a]["clean_ic"]["ic_mean"],
                       "delta": pa[a]["buggy_ic"]["ic_mean"] - pa[a]["clean_ic"]["ic_mean"]} for a in primary}
        elif bug == "I6":
            holds = all(pa[a]["buggy"]["win_rate"] > pa[a]["clean"]["win_rate"] for a in primary)
            extra = {"holds_p05": all(pa[a]["p_inflation"] < 0.05 for a in primary)}
            per = {a: {"win_rate_buggy": pa[a]["buggy"]["win_rate"], "win_rate_clean": pa[a]["clean"]["win_rate"],
                       "p_inflation": pa[a]["p_inflation"]} for a in primary}
        elif bug == "I7" and args.skip_i7:
            holds, per, extra = None, {}, {"note": "skipped with --skip-i7"}
        elif bug == "I7":
            holds = all(pa[a]["dsr"] > 0.95 for a in primary)
            per = {a: {k: pa[a][k] for k in ("best", "source", "family_n", "reported_sharpe", "reported_excess_sharpe",
                                             "dsr", "dsr_raw", "honest_null_max_sharpe",
                                             "honest_null_max_excess_sharpe", "long_share",
                                             "preregistered_sharpe", "preregistered_dsr")} for a in primary}
        else:
            holds = None
            per = {a: {k: pa[a][k] for k in ("yearly_sr", "daily_sharpe_ann", "n_years")} for a in primary}
        H7[bug] = {"description": DESC[bug], "criterion": CRITERIA[bug], "per_asset": per,
                   "holds": None if holds is None else bool(holds), **extra}

    # ---- scanner on each bug file
    scan_rows = []
    for bug, fn in BUG_FILES.items():
        path = ROOT / "bench" / "bugs" / fn
        s = scan_bug(path)
        scan_rows.append({"bug": bug, "file": f"bench/bugs/{fn}", **s})

    bugs_df = pd.DataFrame(bug_rows)
    cols = ["bug", "asset", "version", "description", "ic_mean", "ic_t", "p_one_sided", "ic_pooled", "n_years",
            "bh_sig", "n_test", "sharpe_ann", "excess_sharpe_ann", "dsr_excess", "dsr_raw", "win_rate", "mean_ret_bp",
            "n_trades", "sharpe_reported", "sharpe_honest", "excess_sharpe_honest", "family_n", "long_share"]
    bugs_df = bugs_df.reindex(columns=cols)
    bugs_df.to_csv(out / "bugs.csv", index=False)
    pd.DataFrame(fam_rows).to_csv(out / "family.csv", index=False)
    pd.DataFrame(i7_rows).to_csv(out / "i7_family.csv", index=False)
    pd.DataFrame(scan_rows).to_csv(out / "scanner.csv", index=False)

    summary = {"run": args.run, "runtime_s": round(time.time() - t0, 1), "family_size": len(ALPHAS) * 5,
               "cost_bp": rc.BASE_COST_BP, "horizon": H, "max_h": MAX_H, "assets": summ_assets,
               "primary_assets": primary, "clean_base": clean_base, "H7": H7,
               "scanner_hits": {r["bug"]: r["hits"] for r in scan_rows}}
    rc.write_json(out / "summary.json", summary)
    print(bugs_df.to_string())
    print(f"runtime {summary['runtime_s']} s -> {out}")


if __name__ == "__main__":
    main()
