"""Return / sign / volatility model ladder (PROTOCOL.md sections 2-5, 7, 9; hypotheses H4, H5, H6, H8).

Run (dev only until the orchestrator says otherwise):
    cd ~/research/portfolio/repo && .venv/Scripts/python.exe bench/run_ml.py --run dev [--assets DEVGOLD DEVSYN]

Stages: build_inputs (F1, F2, F3, Floor, targets) -> causality_guard (truncation tests) -> yearly walk-forward splits
-> fit_ladder (every model, every split, test rows only are kept) -> optional M5 from run_chronos -> metrics
(IC, classification + DM, volatility, strategies) -> cross-asset hypothesis decisions -> summary.json.

Outputs under bench/results/<run>/run_ml/ (run_common.out_dir):
  preds_<asset>.parquet    out-of-sample forecasts on TEST rows only (long format). Columns:
                           date, h, task ('return' | 'sign' | 'vol'), model, pred, target (realised label, NaN in the
                           last h rows). Every metric file can be rebuilt from this table and targets.trade_returns.
                           Model ids: M0 (zero return / expanding frequency), M1a/M1b/M1c (rules), M2 (ridge return,
                           logistic sign, on F1+F2), M3 (CatBoost, F1+F2), M4 (HMM2 return), FL-M2 / FL-M3 (M2 / M3
                           on Floor noise), M5 (Chronos-2, only if run_chronos preds exist; task 'return'),
                           V0 (HAR), V1 (EWMA log variance), V2 (ridge on F3). Sign probabilities are task 'sign'.
  ic.csv                   one row per asset x task x model x h x period: rank IC summary. Columns: asset, task, model,
                           h, period (all | pre_release | post_release; only M5 is split), n_rows (test rows with a
                           finite prediction and target), coverage (n_rows / test rows with a finite target; 1.0 for
                           every model except M5, whose partial Chronos coverage is visible here), n_years, ic_mean
                           (mean of yearly ICs), ic_t, p_one_sided (H0: IC <= 0), ic_pooled (pooled Spearman),
                           ic_pooled_ci_lo / ic_pooled_ci_hi (95% stationary block-bootstrap CI of ic_pooled, block 20,
                           bootstrap_reps resamples, seed 0), share_years_pos, bh_sig_ic (BH q=0.05 over the asset's
                           IC family: period 'all' and coverage == 1 only). Return M0 has IC NaN (constant forecast).
  classif.csv              sign task, per asset x model x h: n_rows, logloss, brier, auc, dm (Diebold-Mariano stat of
                           log-loss gain vs M0, HAC lag h), dm_p_one_sided, mean_logloss_gain (M0 minus model, > 0 is
                           a gain), bh_sig_dm (BH q=0.05 over the asset's DM family).
  strategies.csv           asset, task, model, h, kind (LS = long/short sign(forecast); LF = long if forecast > 0 else
                           flat), cost_bp, n_rows (test rows with a finite trade return), n_variants (distinct
                           strategies of the asset: identical position vectors are counted once), counted_trial (True
                           for the first row of each distinct position vector; only counted variants enter the DSR
                           trial set), sharpe (annualised, buy&hold-independent), maxdd (log units), excess_sharpe
                           (strategy minus buy&hold, annualised), excess_sr_per_period, dsr (Deflated Sharpe of the
                           excess, N = counted variants of the asset at this cost), ci_lo / ci_hi (95% stationary-
                           bootstrap CI of the Sharpe difference vs buy&hold; computed at the base cost only, NaN
                           elsewhere), bh_sharpe (buy&hold Sharpe at this cost).
                           Return forecasts: M1a M1b M1c M2 M3 M4 FL-M2 FL-M3 (+M5). Sign: forecast = p - 0.5 for
                           M2, M3, FL-M2, FL-M3 (M0 not traded). A traded forecast must be finite on every evaluated
                           row or the run raises; the only exception is M5 with partial Chronos coverage, whose
                           variants are skipped (listed in summary.json strategy_skipped_partial_coverage).
  vol.csv                  asset, model (V0 | V1 | V2), h (5, 20): n_rows, n_years, ic_mean, ic_t, p_one_sided,
                           ic_pooled, ic_pooled_ci_lo, ic_pooled_ci_hi, share_years_pos, rmse (log-variance units).
  feature_lab_failed_<asset>.json  per asset: F1 features that failed to load, compute or validate
                           (features.FAILED_FEATURES).
  summary.json             keys:
    run, assets, primary, horizons, vol_horizons, costs_bp, base_cost_bp, bootstrap_reps, settings,
    runtime_s (per asset: {total, strategies}), total_runtime_s, n_test_rows (per asset), n_splits (per asset),
    n_variants (per asset: distinct strategies), chronos_present (per asset, bool),
    strategy_skipped_partial_coverage (per asset: list of "task:model:hH" traded variants skipped because the forecast
    was missing on some evaluated rows; only M5 can appear),
    causality: per asset {F1, F2, F3, rules, ewma, HMM2} = number of truncation mismatches (0 = pass), checked_cuts,
    feature_lab_failed_count (per asset),
    H4: ic_bh_significant (per asset: list of "task:model:hH" with BH-significant IC > 0),
        dm_bh_significant (per asset: list of "model:hH" with BH-significant log-loss gain vs M0),
        violations (items significant on every primary asset: family, task, model, h, assets), pass (bool),
        primary_evaluated (primary asset names the rule was applied to),
    H5: bh_sharpe (per asset, 2 bp), dsr_gt_095_2bp (per asset: list of "task:model:hH:kind" with DSR > 0.95 at 2 bp),
        violations (variants with DSR > 0.95 on every primary asset), pass (bool), primary_evaluated (list),
    H6: per_asset {har_ic_h5, har_ic_h20, ridge_ic_h5, ridge_ic_h20, diff_h5, diff_h20, pass},
        pass (bool: HAR IC >= 0.30 at h = 5 and 20 AND |ridge - HAR| <= 0.05 on every asset),
        benchmark_void (bool: True when H6 fails, per PROTOCOL section 7),
    H8: present (bool), per_asset (per asset: 'h<H>' post-release M5 IC summary and 'pre_h<H>' pre-release one, the
        latter flagged possibly_contaminated), post_release_bh_significant (list of "asset:hH"),
        testable_post_release (list of "asset:hH" with at least one post-release row and a finite p-value),
        note (string, set when no post-release test was possible), pass (True / False; None when M5 is absent or when
        no post-release row is testable, so the flag is never vacuously True).

Causality: every feature/target/prediction at row i uses rows <= i (targets are the only forward-looking objects and
are used only as labels for rows i with the walk-forward train rule). Models are fitted on train rows of each split;
scalers, medians and HMM parameters never see test rows. HMM probabilities are forward-filtered only.
"""
from __future__ import annotations

import os

os.environ.setdefault("OMP_NUM_THREADS", "4")
os.environ.setdefault("OPENBLAS_NUM_THREADS", "4")
os.environ.setdefault("MKL_NUM_THREADS", "4")

import functools  # noqa: E402
import json  # noqa: E402
import sys  # noqa: E402
import time  # noqa: E402
from pathlib import Path  # noqa: E402

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bench import run_common as rc  # noqa: E402
from bench.lib import data, features, models, stats, targets, walkforward  # noqa: E402

NAME = "run_ml"
RET_MODELS = ("M1a", "M1b", "M1c", "M2", "M3", "M4", "FL-M2", "FL-M3")
SIGN_MODELS = ("M2", "M3", "FL-M2", "FL-M3")          # M0 (expanding frequency) is a baseline, not traded
RULES = {"m1a": "M1a", "m1b": "M1b", "m1c": "M1c"}
VOL_MODELS = ("V0", "V1", "V2")
BH_Q = 0.05
DSR_GATE = 0.95
IC_GATE = 0.30
HAR_RIDGE_TOL = 0.05
GUARD_CUTS = 40
GUARD_WARMUP = 300          # features need history; a 1-row prefix would fail for reasons that are not leakage
BLOCK = 20
BOOT_SEED = 0
PERIODS_YEAR = 252


# ----------------------------------------------------------------------------- inputs
def build_inputs(df: pd.DataFrame, name: str) -> dict:
    """F1 (feature_lab), F2 (DR), F3 (HAR), Floor (noise) and every target. Feature failures are recorded, not hidden."""
    f1 = features.feature_lab_features(data.to_feature_lab_frame(df, name), features_dir=rc.FEATURES_DIR,
                                       exclude=rc.EXCLUDE)
    failed = dict(features.FAILED_FEATURES)
    f2 = features.dr_features(df)
    f3 = features.har_features(df)
    floor = features.floor_features(len(df))
    tg = {}
    for h in rc.HORIZONS:
        tg[("return", h)] = targets.fwd_logret(df, h)
        tg[("sign", h)] = targets.fwd_sign(df, h)
    for h in rc.VOL_HORIZONS:
        tg[("vol", h)] = targets.fwd_logvol(df, h)
    return {"X": pd.concat([f1, f2], axis=1), "F3": f3, "FLOOR": floor, "targets": tg,
            "logret": np.log(df["close"].astype(float)).diff(), "failed": failed, "n_f1": f1.shape[1]}


def causality_guard(df: pd.DataFrame, name: str) -> dict:
    """Truncation tests (features.truncation_check) on every causal input builder used by this runner. Returns the number
    of mismatches per input; 0 is a pass. Run before any fitting."""
    cuts = dict(n_points=GUARD_CUTS, warmup=GUARD_WARMUP)
    out = {"checked_cuts": GUARD_CUTS}
    out["F1"] = len(features.truncation_check(
        lambda d: features.feature_lab_features(data.to_feature_lab_frame(d, name), features_dir=rc.FEATURES_DIR,
                                                exclude=rc.EXCLUDE), df, **cuts))
    out["F2"] = len(features.truncation_check(features.dr_features, df, **cuts))
    out["F3"] = len(features.truncation_check(features.har_features, df, **cuts))
    out["rules"] = len(features.truncation_check(lambda d: models.rule_forecasts(d, 5), df, **cuts))
    out["ewma"] = len(features.truncation_check(lambda d: models.ewma_logvar(d).to_frame("ewma"), df, **cuts))
    out["HMM2"] = hmm_guard(df, **cuts)
    return out


def hmm_guard(df: pd.DataFrame, n_points: int = GUARD_CUTS, warmup: int = GUARD_WARMUP) -> int:
    """M4 forward filter: parameters are fixed (fitted once on a leading block, a closure constant), so the truncation
    test isolates the filter + forecast, which must depend on rows <= i only. Fitting is covered by train-only use."""
    lr_all = np.log(df["close"].astype(float)).diff().to_numpy()
    hmm = models.HMM2().fit(lr_all[: min(1500, len(df) // 2)])

    def hmm_fn(d: pd.DataFrame) -> pd.DataFrame:
        lr = np.log(d["close"].astype(float)).diff().to_numpy()
        return pd.DataFrame({"hmm_h20": hmm.forecast(lr, max(rc.HORIZONS))}, index=d.index)

    return len(features.truncation_check(hmm_fn, df, n_points=n_points, warmup=warmup))


def walk_forward(df: pd.DataFrame, a: rc.Asset):
    return walkforward.yearly_splits(df["date"], a.first_test_year, embargo=rc.EMBARGO, max_h=max(rc.HORIZONS))


# ----------------------------------------------------------------------------- fitting
def fit_ladder(df: pd.DataFrame, inp: dict, splits) -> tuple[dict, np.ndarray]:
    """Every model of the ladder. Returns (P, is_test): P[(task, h, model)] is a length-n array, NaN outside test rows."""
    n = len(df)
    is_test = np.zeros(n, bool)
    P: dict = {}

    def slot(key):
        if key not in P:
            P[key] = np.full(n, np.nan)
        return P[key]

    X, FL, F3, T = inp["X"], inp["FLOOR"], inp["F3"], inp["targets"]
    lr = inp["logret"].to_numpy(float)

    # price rules and EWMA: no fitting, causal at every row
    for h in rc.HORIZONS:
        rules = models.rule_forecasts(df, h)
        for col, name in RULES.items():
            P[("return", h, name)] = rules[col].to_numpy(float)
    ewma = models.ewma_logvar(df).to_numpy(float)
    for h in rc.VOL_HORIZONS:
        P[("vol", h, "V1")] = ewma.copy()

    for _, tr, te in splits:
        is_test[te] = True
        # HMM: fitted on train daily log returns; probabilities forward-filtered over the whole series (causal)
        hmm = models.HMM2().fit(lr[tr])
        for h in rc.HORIZONS:
            P.setdefault(("return", h, "M4"), np.full(n, np.nan))
            P[("return", h, "M4")][te] = hmm.forecast(lr, h)[te]

        for h in rc.HORIZONS:
            yr_tr, ys_tr = T[("return", h)].iloc[tr], T[("sign", h)].iloc[tr]
            Xtr, Xte = X.iloc[tr], X.iloc[te]
            Ftr, Fte = FL.iloc[tr], FL.iloc[te]
            slot(("return", h, "M0"))[te] = 0.0
            slot(("sign", h, "M0"))[te] = models.ExpandingFreq().fit(Xtr, ys_tr).predict(Xte)
            slot(("return", h, "M2"))[te] = models.RidgeReturn().fit(Xtr, yr_tr).predict(Xte)
            slot(("sign", h, "M2"))[te] = models.LogisticSign().fit(Xtr, ys_tr).predict(Xte)
            slot(("return", h, "M3"))[te] = models.CatBoostReturn().fit(Xtr, yr_tr).predict(Xte)
            slot(("sign", h, "M3"))[te] = models.CatBoostSign().fit(Xtr, ys_tr).predict(Xte)
            slot(("return", h, "FL-M2"))[te] = models.RidgeReturn().fit(Ftr, yr_tr).predict(Fte)
            slot(("sign", h, "FL-M2"))[te] = models.LogisticSign().fit(Ftr, ys_tr).predict(Fte)
            slot(("return", h, "FL-M3"))[te] = models.CatBoostReturn().fit(Ftr, yr_tr).predict(Fte)
            slot(("sign", h, "FL-M3"))[te] = models.CatBoostSign().fit(Ftr, ys_tr).predict(Fte)

        for h in rc.VOL_HORIZONS:
            yv_tr = T[("vol", h)].iloc[tr]
            F3tr, F3te = F3.iloc[tr], F3.iloc[te]
            slot(("vol", h, "V0"))[te] = models.HAR().fit(F3tr, yv_tr).predict(F3te)
            slot(("vol", h, "V2"))[te] = models.RidgeVol().fit(F3tr, yv_tr).predict(F3te)

    for k in P:
        P[k] = np.where(is_test, P[k], np.nan)
    return P, is_test


def add_chronos(P: dict, df: pd.DataFrame, is_test: np.ndarray, asset_name: str, run: str) -> bool:
    """H8 hook: if bench/results/<run>/run_chronos/preds_<asset>.parquet exists, add M5 (return task) from it,
    aligned on date. Rows without a Chronos forecast stay NaN."""
    path = ROOT / "bench" / "results" / run / "run_chronos" / f"preds_{asset_name}.parquet"
    if not path.exists():
        return False
    c = pd.read_parquet(path)
    c = c[c["task"] == "return"].copy()
    c["date"] = pd.to_datetime(c["date"])
    for h in rc.HORIZONS:
        s = c[c["h"] == h].drop_duplicates("date").set_index("date")["pred"].astype(float)
        vals = s.reindex(pd.DatetimeIndex(df["date"])).to_numpy(float)
        P[("return", h, "M5")] = np.where(is_test, vals, np.nan)
    return True


def long_table(P: dict, inp: dict, df: pd.DataFrame, is_test: np.ndarray) -> pd.DataFrame:
    dates = pd.DatetimeIndex(df["date"]).to_numpy()[is_test]
    parts = []
    for (task, h, model), arr in P.items():
        tgt = inp["targets"][(task, h)].to_numpy(float)[is_test]
        parts.append(pd.DataFrame({"date": dates, "h": h, "task": task, "model": model,
                                   "pred": arr[is_test], "target": tgt}))
    out = pd.concat(parts, ignore_index=True)
    out["h"] = out["h"].astype(int)
    return out


# ----------------------------------------------------------------------------- metrics
def spearman_ci(pred, tgt, reps: int, level: float = 0.95) -> tuple[float, float]:
    """PROTOCOL section 9: percentile CI of the pooled Spearman under the stationary block bootstrap (block 20). Rows
    with a non-finite pred or target are dropped first; the resamples are the same index draws as stats.bootstrap_ci
    (seed 0), shared across keys of the same length."""
    p = np.asarray(pred, float)
    t = np.asarray(tgt, float)
    ok = np.isfinite(p) & np.isfinite(t)
    p, t = p[ok], t[ok]
    if len(p) < 10 or reps <= 0:
        return float("nan"), float("nan")
    vals = np.array([stats.spearman(p[ix], t[ix]) for ix in boot_indices(len(p), reps)])
    vals = vals[np.isfinite(vals)]
    if not len(vals):
        return float("nan"), float("nan")
    lo, hi = np.quantile(vals, [(1 - level) / 2, 1 - (1 - level) / 2])
    return float(lo), float(hi)


def _ic_fields(dates, pred, tgt, reps: int) -> dict:
    """Rank IC summary. ic_pooled_ci_* is the PROTOCOL section 9 stationary block bootstrap (block 20) of the pooled
    Spearman (spearman_ci)."""
    s = stats.ic_summary(dates, pred, tgt)
    lo, hi = spearman_ci(pred, tgt, reps)
    return {"n_rows": int(np.sum(np.isfinite(pred) & np.isfinite(tgt))), "n_years": s["n_years"],
            "ic_mean": s["ic_mean"], "ic_t": s["ic_t"], "p_one_sided": s["p_one_sided"],
            "ic_pooled": s["ic_pooled"], "ic_pooled_ci_lo": lo, "ic_pooled_ci_hi": hi,
            "share_years_pos": s["share_years_pos"]}


def ic_table(P: dict, inp: dict, df: pd.DataFrame, is_test: np.ndarray, asset: str, reps: int) -> pd.DataFrame:
    dates = pd.DatetimeIndex(df["date"]).to_numpy()[is_test]
    rel = rc.CHRONOS_RELEASE.to_datetime64()
    rows = []
    for (task, h, model), arr in P.items():
        if task == "vol":
            continue
        pred = arr[is_test]
        tgt = inp["targets"][(task, h)].to_numpy(float)[is_test]
        periods = [("all", slice(None))]
        if model == "M5":
            pre = dates < rel
            periods = [("all", slice(None)), ("pre_release", pre), ("post_release", ~pre)]
        for period, sel in periods:
            p_sel = pred[sel] if not isinstance(sel, slice) else pred
            t_sel = tgt[sel] if not isinstance(sel, slice) else tgt
            d_sel = dates[sel] if not isinstance(sel, slice) else dates
            avail = int(np.isfinite(t_sel).sum())
            fields = _ic_fields(d_sel, p_sel, t_sel, reps)
            rows.append({"asset": asset, "task": task, "model": model, "h": h, "period": period,
                         "coverage": fields["n_rows"] / avail if avail else float("nan"), **fields})
    out = pd.DataFrame(rows)
    # BH family: full-period IC of every model that has a forecast on all rows (partial M5 coverage is reported, not
    # counted, so a missing-data artefact cannot enter the multiple-testing family)
    fam = (out["period"] == "all") & (out["coverage"] >= 1.0 - 1e-12)
    out["bh_sig_ic"] = False
    out.loc[fam, "bh_sig_ic"] = stats.bh(out.loc[fam, "p_one_sided"].to_numpy(float), q=BH_Q)
    return out


def classif_table(P: dict, inp: dict, df: pd.DataFrame, is_test: np.ndarray, asset: str) -> pd.DataFrame:
    rows = []
    for h in rc.HORIZONS:
        y = inp["targets"][("sign", h)].to_numpy(float)[is_test]
        p0 = P[("sign", h, "M0")][is_test]
        for model in ("M0",) + SIGN_MODELS:
            p = P[("sign", h, model)][is_test]
            m = np.isfinite(y) & np.isfinite(p) & np.isfinite(p0)
            ll = stats.logloss(p[m], y[m])
            row = {"asset": asset, "model": model, "h": h, "n_rows": int(m.sum()), "logloss": float(ll.mean()),
                   "brier": float(stats.brier(p[m], y[m]).mean()), "auc": stats.auc(p[m], y[m]),
                   "dm": np.nan, "dm_p_one_sided": np.nan, "mean_logloss_gain": np.nan}
            if model != "M0":
                dm = stats.diebold_mariano(stats.logloss(p0[m], y[m]), ll, lag=h)
                row.update(dm=dm["dm"], dm_p_one_sided=dm["p_one_sided"], mean_logloss_gain=dm["mean_gain"])
            rows.append(row)
    out = pd.DataFrame(rows)
    ok = out["model"] != "M0"
    out["bh_sig_dm"] = False
    out.loc[ok, "bh_sig_dm"] = stats.bh(out.loc[ok, "dm_p_one_sided"].to_numpy(float), q=BH_Q)
    return out


def vol_table(P: dict, inp: dict, df: pd.DataFrame, is_test: np.ndarray, asset: str, reps: int) -> pd.DataFrame:
    dates = pd.DatetimeIndex(df["date"]).to_numpy()[is_test]
    rows = []
    for h in rc.VOL_HORIZONS:
        y = inp["targets"][("vol", h)].to_numpy(float)[is_test]
        for model in VOL_MODELS:
            pred = P[("vol", h, model)][is_test]
            m = np.isfinite(pred) & np.isfinite(y)
            rmse = float(np.sqrt(np.mean((pred[m] - y[m]) ** 2))) if m.any() else np.nan
            rows.append({"asset": asset, "model": model, "h": h, **_ic_fields(dates, pred, y, reps), "rmse": rmse})
    return pd.DataFrame(rows)


def _sr_rows(M: np.ndarray) -> np.ndarray:
    """Annualised Sharpe of every row of a (reps x n) matrix; same formula as stats.sharpe."""
    m = M.mean(axis=1)
    s = M.std(axis=1, ddof=1)
    with np.errstate(divide="ignore", invalid="ignore"):
        return np.where(s > 0, m / s * np.sqrt(PERIODS_YEAR), np.nan)


@functools.lru_cache(maxsize=None)
def boot_indices(n: int, reps: int) -> np.ndarray:
    """The stationary-bootstrap resamples that stats.bootstrap_ci(seed=0, block=20) draws, computed once per (n, reps)
    and shared by all variants and IC keys of that length (common random numbers). Read-only by convention."""
    rng = np.random.default_rng(BOOT_SEED)
    out = np.array([stats.stationary_bootstrap_idx(n, BLOCK, rng) for _ in range(reps)], dtype=np.int32)
    out.setflags(write=False)
    return out


def sharpe_diff_ci(a: np.ndarray, b: np.ndarray, idx: np.ndarray, level: float = 0.95) -> tuple[float, float]:
    """Percentile CI of Sharpe(a) - Sharpe(b) over the given resamples (equal to stats.bootstrap_ci on the same idx)."""
    d = _sr_rows(a[idx]) - _sr_rows(b[idx])
    d = d[np.isfinite(d)]
    if not len(d):
        return float("nan"), float("nan")
    lo, hi = np.quantile(d, [(1 - level) / 2, 1 - (1 - level) / 2])
    return float(lo), float(hi)


def strategy_table(P: dict, df: pd.DataFrame, test_idx: np.ndarray, a: rc.Asset, reps: int,
                   asset_boot=None) -> tuple[pd.DataFrame, int, list]:
    """Returns (strategies table, number of distinct variants, skipped variant ids).

    A traded forecast must be finite on every evaluated row (test rows with a finite trade return). The only exception
    is a model with partial coverage (M5 Chronos, when run_chronos covered fewer rows): such a variant is skipped and
    listed, never flat-filled, so it cannot enter the trial set or the tables as if it covered the sample.
    Identical position vectors (e.g. M1b / M1c, which do not depend on h) are one trial: only the first is counted."""
    tr_full = targets.trade_returns(df, a.trade_mode).to_numpy(float)
    ev = test_idx[np.isfinite(tr_full[test_idx])]          # test rows with a finite trade return (contiguous)
    tr = tr_full[ev]
    variants, skipped = [], []
    for (task, h, model), arr in P.items():
        if task == "return" and (model in RET_MODELS or model == "M5"):
            f = arr[ev]
        elif task == "sign" and model in SIGN_MODELS:
            f = arr[ev] - 0.5
        else:
            continue
        if not np.all(np.isfinite(f)):
            if model != "M5":
                raise ValueError(f"{a.name} {task}:{model}:h{h}: forecast missing on "
                                 f"{int((~np.isfinite(f)).sum())} evaluated rows; traded models must cover every row")
            skipped.append(f"{task}:{model}:h{h}")
            continue
        for kind in ("LS", "LF"):
            pos = np.sign(f) if kind == "LS" else (f > 0).astype(float)
            variants.append({"task": task, "h": h, "model": model, "kind": kind, "pos": pos})
    if not variants:
        return pd.DataFrame(), 0, skipped
    # distinct strategies: identical position vectors give identical P&L, so only the first is a trial
    seen: set = set()
    for v in variants:
        key = v["pos"].tobytes()
        v["counted"] = key not in seen
        seen.add(key)
    counted = [v for v in variants if v["counted"]]
    idx = asset_boot if asset_boot is not None else boot_indices(len(ev), reps)
    bh_pnl, pnl, exc = {}, {}, {}
    for c in rc.COSTS_BP:
        bh_pnl[c] = targets.strategy_pnl(np.ones(len(ev)), tr, c).to_numpy(float)
        for j, v in enumerate(variants):
            p_ = targets.strategy_pnl(v["pos"], tr, c).to_numpy(float)
            pnl[(j, c)] = p_
            exc[(j, c)] = p_ - bh_pnl[c]
    rows = []
    for c in rc.COSTS_BP:
        trial = [stats.sharpe(exc[(j, c)], periods=1) for j, v in enumerate(variants) if v["counted"]]
        bh_sr = stats.sharpe(bh_pnl[c])
        for j, v in enumerate(variants):
            e = exc[(j, c)]
            if c == rc.BASE_COST_BP:
                lo, hi = sharpe_diff_ci(pnl[(j, c)], bh_pnl[c], idx)
            else:
                lo, hi = float("nan"), float("nan")
            rows.append({"asset": a.name, "task": v["task"], "model": v["model"], "h": v["h"], "kind": v["kind"],
                         "cost_bp": c, "n_rows": len(ev), "n_variants": len(counted), "counted_trial": v["counted"],
                         "sharpe": stats.sharpe(pnl[(j, c)]), "maxdd": stats.max_drawdown(pnl[(j, c)]),
                         "excess_sharpe": stats.sharpe(e), "excess_sr_per_period": stats.sharpe(e, periods=1),
                         "dsr": stats.deflated_sr(e, trial), "ci_lo": lo, "ci_hi": hi,
                         "bh_sharpe": bh_sr})
    return pd.DataFrame(rows), len(counted), skipped


# ----------------------------------------------------------------------------- per asset
def run_asset(a: rc.Asset, args, out: Path, settings: dict) -> dict:
    t0 = time.time()
    df = rc.load(a)
    inp = build_inputs(df, a.name)
    failed = inp["failed"]
    causal = causality_guard(df, a.name)
    splits = walk_forward(df, a)
    P, is_test = fit_ladder(df, inp, splits)
    chronos = add_chronos(P, df, is_test, a.name, args.run)
    test_idx = np.flatnonzero(is_test)
    long = long_table(P, inp, df, is_test)
    long.to_parquet(out / f"preds_{a.name}.parquet", index=False)
    (out / f"feature_lab_failed_{a.name}.json").write_text(json.dumps(failed, indent=1, sort_keys=True),
                                                           encoding="utf-8")
    reps = settings["bootstrap_reps"]
    ic = ic_table(P, inp, df, is_test, a.name, reps)
    cls = classif_table(P, inp, df, is_test, a.name)
    vol = vol_table(P, inp, df, is_test, a.name, reps)
    t_strat = time.time()
    strat, n_var, skipped = strategy_table(P, df, test_idx, a, reps)
    t_end = time.time()
    return {"asset": a, "ic": ic, "classif": cls, "vol": vol, "strat": strat, "n_variants": n_var,
            "skipped": skipped, "causal": causal, "failed": failed, "chronos": chronos,
            "runtime_s": {"total": round(t_end - t0, 1), "strategies": round(t_end - t_strat, 1)},
            "n_test_rows": int(is_test.sum()), "n_splits": len(splits)}


# ----------------------------------------------------------------------------- decisions
def _clean(o):
    if isinstance(o, dict):
        return {str(k): _clean(v) for k, v in o.items()}
    if isinstance(o, (list, tuple)):
        return [_clean(v) for v in o]
    if isinstance(o, (np.bool_, bool)):
        return bool(o)
    if isinstance(o, (np.integer,)):
        return int(o)
    if isinstance(o, (np.floating, float)):
        return None if not np.isfinite(float(o)) else float(o)
    return o


def _intersect(per_asset: dict, primary: list[str]) -> list[str]:
    sets = [set(per_asset.get(p, [])) for p in primary]
    return sorted(set.intersection(*sets)) if sets else []


def decide(results: list[dict], assets: list[rc.Asset]) -> dict:
    primary = [a.name for a in assets if a.primary]
    names = [a.name for a in assets]
    ic_all = pd.concat([r["ic"] for r in results], ignore_index=True)
    cls_all = pd.concat([r["classif"] for r in results], ignore_index=True)
    vol_all = pd.concat([r["vol"] for r in results], ignore_index=True)
    strat_all = pd.concat([r["strat"] for r in results if len(r["strat"])], ignore_index=True)

    # H4: BH-significant IC > 0 (return and sign) and DM log-loss gain vs M0 (sign), per asset family
    ic_sig, dm_sig = {}, {}
    for nm in names:
        s = ic_all[(ic_all.asset == nm) & (ic_all.period == "all") & ic_all.bh_sig_ic & (ic_all.ic_mean > 0)]
        ic_sig[nm] = [f"{r.task}:{r.model}:h{r.h}" for r in s.itertuples()]
        d = cls_all[(cls_all.asset == nm) & cls_all.bh_sig_dm & (cls_all.mean_logloss_gain > 0)]
        dm_sig[nm] = [f"{r.model}:h{r.h}" for r in d.itertuples()]
    viol = []
    for fam, per in (("IC", ic_sig), ("DM", dm_sig)):
        for key in _intersect(per, primary):
            if fam == "IC":
                t, m, h = key.split(":")
                viol.append({"family": fam, "task": t, "model": m, "h": int(h[1:]), "assets": primary})
            else:
                m, h = key.split(":")
                viol.append({"family": fam, "task": "sign", "model": m, "h": int(h[1:]), "assets": primary})
    h4 = {"ic_bh_significant": ic_sig, "dm_bh_significant": dm_sig, "violations": viol, "pass": len(viol) == 0,
          "primary_evaluated": primary}

    # H5: DSR > 0.95 at 2 bp on every primary asset
    dsr_gate, bh_sr = {}, {}
    for nm in names:
        s2 = strat_all[(strat_all.asset == nm) & (strat_all.cost_bp == rc.BASE_COST_BP)]
        if not len(s2):
            continue
        bh_sr[nm] = float(s2["bh_sharpe"].iloc[0])
        g = s2[s2.dsr > DSR_GATE]
        dsr_gate[nm] = [f"{r.task}:{r.model}:h{r.h}:{r.kind}" for r in g.itertuples()]
    v5 = _intersect(dsr_gate, primary)
    h5 = {"bh_sharpe": bh_sr, "dsr_gt_095_2bp": dsr_gate, "violations": v5, "pass": len(v5) == 0,
          "primary_evaluated": primary}

    # H6 positive control: HAR IC >= 0.30 at h = 5, 20; ridge on F3 within 0.05 of HAR; per asset, all must pass
    per6, ok6 = {}, True
    for nm in names:
        v = vol_all[vol_all.asset == nm]
        g = lambda model, h: float(v[(v.model == model) & (v.h == h)]["ic_mean"].iloc[0])  # noqa: E731
        har5, har20, rdg5, rdg20 = g("V0", 5), g("V0", 20), g("V2", 5), g("V2", 20)
        passed = bool(har5 >= IC_GATE and har20 >= IC_GATE and abs(rdg5 - har5) <= HAR_RIDGE_TOL
                      and abs(rdg20 - har20) <= HAR_RIDGE_TOL)
        ok6 = ok6 and passed
        per6[nm] = {"har_ic_h5": har5, "har_ic_h20": har20, "ridge_ic_h5": rdg5, "ridge_ic_h20": rdg20,
                    "diff_h5": rdg5 - har5, "diff_h20": rdg20 - har20, "pass": passed}
    h6 = {"per_asset": per6, "pass": bool(ok6), "benchmark_void": not ok6}

    # H8 hook: Chronos-2 post-release IC, BH across assets and horizons
    h8 = {"present": any(r["chronos"] for r in results), "per_asset": {}, "post_release_bh_significant": [],
          "testable_post_release": [], "note": None, "pass": None}
    if h8["present"]:
        m5 = ic_all[ic_all.model == "M5"]
        post = m5[m5.period == "post_release"]
        pre = m5[m5.period == "pre_release"]
        for nm in names:
            pp = post[post.asset == nm]
            pr = pre[pre.asset == nm]
            h8["per_asset"][nm] = {f"h{int(r.h)}": {"post_ic_mean": r.ic_mean, "post_ic_t": r.ic_t,
                                                    "post_p": r.p_one_sided, "post_n_years": r.n_years,
                                                    "post_n_rows": r.n_rows, "post_coverage": r.coverage}
                                   for r in pp.itertuples()}
            h8["per_asset"][nm].update({f"pre_h{int(r.h)}": {"pre_ic_mean": r.ic_mean, "pre_p": r.p_one_sided,
                                                             "pre_n_rows": r.n_rows, "possibly_contaminated": True}
                                        for r in pr.itertuples()})
        # testable = at least one post-release row and a finite p-value (n_years >= 2 for the yearly t-test); an
        # empty post-release sample must not produce pass = True
        testable = post[(post.n_rows > 0) & np.isfinite(post.p_one_sided.astype(float))]
        h8["testable_post_release"] = [f"{r.asset}:h{int(r.h)}" for r in testable.itertuples()]
        if len(testable):
            sig = stats.bh(testable["p_one_sided"].to_numpy(float), q=BH_Q)
            h8["post_release_bh_significant"] = [f"{r.asset}:h{int(r.h)}" for r, s_ in zip(testable.itertuples(), sig)
                                                  if s_ and r.ic_mean > 0]
            h8["pass"] = len(h8["post_release_bh_significant"]) == 0
        else:
            h8["note"] = ("no testable post-release Chronos observations (n_rows = 0 or fewer than 2 years); "
                          "H8 is not evaluated")
    return {"H4": h4, "H5": h5, "H6": h6, "H8": h8}


def main():
    args = rc.parse_args("bench/run_ml.py: return/sign/vol model ladder (PROTOCOL 2-5, 7, 9)")
    out = rc.out_dir(args.run, NAME)
    settings = rc.settings(args.run)
    assets = rc.assets(args.run, args.assets)
    t0 = time.time()
    results = [run_asset(a, args, out, settings) for a in assets]
    ic = pd.concat([r["ic"] for r in results], ignore_index=True)
    cls = pd.concat([r["classif"] for r in results], ignore_index=True)
    vol = pd.concat([r["vol"] for r in results], ignore_index=True)
    strat = pd.concat([r["strat"] for r in results if len(r["strat"])], ignore_index=True)
    ic.to_csv(out / "ic.csv", index=False)
    cls.to_csv(out / "classif.csv", index=False)
    vol.to_csv(out / "vol.csv", index=False)
    strat.to_csv(out / "strategies.csv", index=False)
    dec = decide(results, assets)
    summary = {"run": args.run, "assets": [a.name for a in assets],
               "primary": [a.name for a in assets if a.primary], "horizons": list(rc.HORIZONS),
               "vol_horizons": list(rc.VOL_HORIZONS), "costs_bp": list(rc.COSTS_BP),
               "base_cost_bp": rc.BASE_COST_BP, "bootstrap_reps": settings["bootstrap_reps"], "settings": settings,
               "runtime_s": {r["asset"].name: r["runtime_s"] for r in results},
               "total_runtime_s": round(time.time() - t0, 1),
               "n_test_rows": {r["asset"].name: r["n_test_rows"] for r in results},
               "n_splits": {r["asset"].name: r["n_splits"] for r in results},
               "n_variants": {r["asset"].name: r["n_variants"] for r in results},
               "strategy_skipped_partial_coverage": {r["asset"].name: r["skipped"] for r in results},
               "causality": {r["asset"].name: r["causal"] for r in results},
               "feature_lab_failed_count": {r["asset"].name: len(r["failed"]) for r in results},
               "chronos_present": {r["asset"].name: r["chronos"] for r in results}, **dec}
    rc.write_json(out / "summary.json", _clean(summary))
    print(f"run_ml {args.run}: {len(assets)} assets in {summary['total_runtime_s']} s -> {out}")


if __name__ == "__main__":
    main()
