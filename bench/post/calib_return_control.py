"""P8 (post-hoc, exploratory, written after run1): positive control for the return tests (RUN.md lesson 9).

Question: what is the smallest real predictive strength the benchmark's return tests detect?

  Level a (scoring, cheap). For each asset and horizon h the target is the benchmark's forward log return
     (bench.lib.targets.fwd_logret). A control ctrl = rho * g + sqrt(1 - rho^2) * eps is planted, with g the normal
     scores of the target's ranks over the whole sample and eps i.i.d. normal (seeded). Its population rank correlation
     with the target is 6/pi * arcsin(rho/2). ctrl is scored with bench.lib.stats.ic_summary (mean of yearly ICs, t over
     years, one-sided p) and with feature_lab's block permutation p (block 20, permutation_n from run_common.settings).
     Power = share of reps with p < 0.05. MDE = smallest pooled IC at which power reaches 0.8.
     SIDEDNESS: the ic_summary p is ONE-sided (IC > 0); the block-permutation p is TWO-sided (it compares |IC| with
     |IC| of the shuffles, as feature_lab does). mde.csv carries a p_sidedness column. The MDE gap between the two
     tests is therefore not, by itself, a gap in test strength.
     CAVEAT: this level uses the future target by construction. It measures the tests, not the pipeline.
     RUNTIME (estimate from component timings, not measured end to end): level a at run1 scale about 4 h
     (3 assets x 3 horizons x 200 reps x 7 rho block permutations of permutation_n = 500); level b not yet timed at run1.

  Level b (pipeline, heavier). A causal predictable component is injected into the prices and feature_lab full mode is
     run on a feature that knows it. s_t is a seeded planted series on a fixed business-day calendar (iid N(0,1), or AR(1)
     phi 0.9 rescaled to unit sample variance). The daily log return r_{t+1} becomes r_{t+1} + beta * sd(r) * s_t; the
     close is rebuilt and open/high/low of day t are multiplied by the same factor as close of day t (OHLC stay
     consistent, volume unchanged). The feature module returns s_t by New York session date (causal lookup).
     feature_lab runs through the same code path as run_feature_lab (config overrides from write_config, run_check,
     exact_pvalues, finalize_verdicts). One feature per frame: the FDR is BH over a batch of one per horizon, i.e. the
     feature passes if its exact permutation p <= alpha, exactly what cli.run_check does for one feature. The D5 label
     (PASS(weak) rule) is applied with the bh_all family = the feature's own horizons (1, 5, 20).

    python bench/lowprio.py bench/post/calib_return_control.py --run run1 --level a
    python bench/lowprio.py bench/post/calib_return_control.py --run dev --level both

Outputs: bench/results/<run>/post/calib_return/{power_scoring.csv, mde.csv, pipeline.csv, summary.json, config_<run>.yaml,
         series/, modules/, fl_data/, fl_runs/}. summary.json is merged across invocations (level a and b can run apart);
         level a's power_scoring.csv and mde.csv are merged by asset (one asset per invocation is fine).
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
import zlib
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats as st

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "dr"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bench import run_common as rc  # noqa: E402
from bench import run_feature_lab as rfl  # noqa: E402
from bench.lib import data, stats, targets  # noqa: E402
from feature_lab.cli import run_check  # noqa: E402
from feature_lab.config import load_config  # noqa: E402
from feature_lab.data import load_ohlcv  # noqa: E402
from feature_lab.report import dataset_manifest  # noqa: E402
from feature_lab.stats import block_permutation_pvalue  # noqa: E402

SEED_ROOT = 20261101
RHOS = (0.0, 0.01, 0.02, 0.03, 0.05, 0.08, 0.12)
BETAS = (0.0, 0.02, 0.04, 0.06, 0.1)
VARIANTS = ("iid", "ar1")
AR_PHI = 0.9
ALPHA = 0.05
POWER_TARGET = 0.8
HORIZONS = tuple(rc.HORIZONS)
BLOCK = rfl.BLOCK
DR_TF = rfl.DR_TF
CAL_START, CAL_END = "1960-01-01", "2030-12-31"       # fixed business-day calendar of the planted series
REPS_BY_RUN = {"run1": 200, "dev": 20}
DEFAULT_ASSETS = {("run1", "a"): ("SPY", "QQQ", "GSPC62"), ("run1", "b"): ("SPY",),
                  ("dev", "a"): ("DEVSYN",), ("dev", "b"): ("DEVSYN",)}
NOTE = ("P8 post-hoc positive control, written after run1; exploratory, changes no verdict. Level a uses the future "
        "target by construction (it measures the tests, not the pipeline). Level b injects a causal component into "
        "prices and runs feature_lab full mode.")


# ---------------------------------------------------------------- shared helpers

def ic_theory(rho: float) -> float:
    """Population Spearman correlation of two jointly normal variables with Pearson correlation rho."""
    return 6.0 / math.pi * math.asin(rho / 2.0)


def wilson(k: int, n: int, z: float = 1.959964) -> tuple[float, float]:
    if n == 0:
        return float("nan"), float("nan")
    p = k / n
    den = 1 + z * z / n
    c = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return c - half, c + half


def normal_scores(y: np.ndarray) -> np.ndarray:
    """Normal scores of the ranks over the finite entries; NaN where y is NaN."""
    g = np.full(len(y), np.nan)
    m = np.isfinite(y)
    g[m] = st.norm.ppf(st.rankdata(y[m]) / (m.sum() + 1))
    return g


def plant(g: np.ndarray, eps: np.ndarray, rho: float) -> np.ndarray:
    return rho * g + math.sqrt(1 - rho * rho) * eps


def finite_or_none(obj):
    """Recursively replace non-finite floats (NaN, inf) with None so that summary.json is strict JSON."""
    if isinstance(obj, dict):
        return {k: finite_or_none(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [finite_or_none(v) for v in obj]
    if isinstance(obj, (float, np.floating)) and not math.isfinite(float(obj)):
        return None
    return obj


def mde_interp(ic, power, target: float = POWER_TARGET) -> float:
    """Smallest pooled IC at which power reaches target: linear interpolation between the first grid point at or above
    target and its left neighbour. If the first grid point already reaches target, returns that IC (an upper bound).
    NaN if power never reaches target."""
    ic = np.asarray(ic, float)
    power = np.asarray(power, float)
    hit = np.flatnonzero(power >= target)
    if not len(hit):
        return float("nan")
    i = int(hit[0])
    if i == 0:
        return float(ic[0])
    x0, x1, y0, y1 = ic[i - 1], ic[i], power[i - 1], power[i]
    return float(x0 + (target - y0) * (x1 - x0) / (y1 - y0))


# ---------------------------------------------------------------- level a: scoring

def merge_by_asset(path: Path, new: pd.DataFrame) -> pd.DataFrame:
    """Rows of `new` replace the rows of the same assets in an existing csv; other assets are kept, so level a can run
    one asset at a time (one heavy job at a time) without losing earlier assets."""
    if not path.exists():
        return new
    old = pd.read_csv(path)
    return pd.concat([old[~old["asset"].isin(set(new["asset"]))], new], ignore_index=True)


def level_a(assets, horizons, reps: int, n_perm: int) -> tuple[pd.DataFrame, pd.DataFrame]:
    power_rows, mde_rows = [], []
    for a in assets:
        df = rc.load(a)
        dates = df["date"]
        a_seed = zlib.crc32(a.name.encode())
        for h in horizons:
            y = targets.fwd_logret(df, h).to_numpy(float)
            m = np.isfinite(y)
            g = normal_scores(y)
            y_s = pd.Series(y)
            acc = {rho: {"ic": [], "p_ic": [], "p_perm": []} for rho in RHOS}
            for rep in range(reps):
                eps = np.random.default_rng([SEED_ROOT, a_seed, h, rep]).standard_normal(len(y))
                for rho in RHOS:
                    ctrl = plant(g, eps, rho)
                    s = stats.ic_summary(dates[m], ctrl[m], y[m])
                    p_perm = block_permutation_pvalue(pd.Series(ctrl), y_s, "continuous", BLOCK, n_perm, rep)
                    acc[rho]["ic"].append(s["ic_pooled"])
                    acc[rho]["p_ic"].append(s["p_one_sided"])
                    acc[rho]["p_perm"].append(p_perm)
            for rho in RHOS:
                ic = np.asarray(acc[rho]["ic"], float)
                p_ic = np.asarray(acc[rho]["p_ic"], float)
                p_pm = np.asarray(acc[rho]["p_perm"], float)
                power_rows.append({
                    "asset": a.name, "horizon": h, "rho": rho, "reps": reps, "n_rows": int(m.sum()),
                    "ic_theory": ic_theory(rho), "ic_pooled_mean": float(np.nanmean(ic)),
                    "ic_pooled_sd": float(np.nanstd(ic, ddof=1)) if reps > 1 else float("nan"),
                    "power_ic_summary": float(np.mean(p_ic < ALPHA)),
                    "power_block_perm": float(np.mean(p_pm < ALPHA)), "alpha": ALPHA})
            grid = [r for r in power_rows if r["asset"] == a.name and r["horizon"] == h]
            ics = [r["ic_pooled_mean"] for r in grid]
            for test, key in (("ic_summary", "power_ic_summary"), ("block_perm", "power_block_perm")):
                pw = [r[key] for r in grid]
                mde_rows.append({"asset": a.name, "horizon": h, "test": test, "reps": reps,
                                 "p_sidedness": "one-sided (IC>0)" if test == "ic_summary" else "two-sided (|IC|)",
                                 "mde_pooled_ic": mde_interp(ics, pw),
                                 "mde_ic_theory": mde_interp([r["ic_theory"] for r in grid], pw),
                                 "power_at_rho0": pw[0], "power_at_max_rho": pw[-1]})
            print(f"  {a.name} h={h}: {reps} reps done", flush=True)
    return pd.DataFrame(power_rows), pd.DataFrame(mde_rows)


# ---------------------------------------------------------------- level b: pipeline

def planted_series(variant: str, seed: int) -> pd.Series:
    """Seeded planted series on the fixed business-day calendar; unit sample variance, mean 0."""
    cal = pd.bdate_range(CAL_START, CAL_END)
    rng = np.random.default_rng([SEED_ROOT, VARIANTS.index(variant), seed])
    n = len(cal)
    if variant == "iid":
        x = rng.standard_normal(n)
    elif variant == "ar1":
        e = rng.standard_normal(n) * math.sqrt(1 - AR_PHI ** 2)     # stationary variance 1 before rescaling
        x = np.empty(n)
        x[0] = rng.standard_normal()
        for t in range(1, n):
            x[t] = AR_PHI * x[t - 1] + e[t]
    else:
        raise ValueError(variant)
    s = (x - x.mean()) / x.std(ddof=1)
    return pd.Series(s, index=cal, name="s")


def inject(daily: pd.DataFrame, s_rows: np.ndarray, beta: float) -> pd.DataFrame:
    """Daily frame with r'_{t+1} = r_{t+1} + beta * sd(r) * s_t. beta = 0 returns the input unchanged (exact).
    close'_t = close_t * exp(sum_{k<=t} shift_k) with shift_k = beta * sd(r) * s_{k-1}; this equals close_0 * exp(cumsum r')
    up to rounding. open, high, low of day t are multiplied by the same factor as close of day t."""
    out = daily.copy()
    if beta == 0:
        return out
    c = daily["close"].to_numpy(float)
    r = np.diff(np.log(c))
    sd = float(r.std(ddof=1))
    shift = np.r_[0.0, beta * sd * np.asarray(s_rows, float)[:-1]]
    factor = np.exp(np.cumsum(shift))
    for col in ("open", "high", "low", "close"):
        out[col] = daily[col].to_numpy(float) * factor
    return out


MODULE_TEMPLATE = '''"""Generated by bench/post/calib_return_control.py (P8 pipeline control, not a research feature).

META name = {name}. Causal: row t gets the planted series value of its New York session date, a lookup by date in a
fixed calendar file (no lag, no future dates). The planted series is seeded and independent of the prices.
"""
import pandas as pd

META = {{"name": {name!r}, "kind": "continuous", "warmup": 0, "seed": None, "author": "bench-calib"}}
_SERIES = {series!r}
_S = pd.read_parquet(_SERIES).set_index("date")["s"]


def compute(df):
    day = pd.to_datetime(df["ts"], utc=True).dt.tz_convert("America/New_York").dt.tz_localize(None).dt.normalize()
    vals = _S.reindex(pd.DatetimeIndex(day)).to_numpy(float)
    return pd.Series(vals, index=df.index, name={name!r})
'''


def write_series(path: Path, s: pd.Series) -> Path:
    if not path.exists():
        pd.DataFrame({"date": s.index, "s": s.to_numpy(float)}).to_parquet(path, index=False)
    return path


def write_module(path: Path, name: str, series_path: Path) -> Path:
    path.write_text(MODULE_TEMPLATE.format(name=name, series=str(series_path)), encoding="utf-8")
    return path


def pipeline_run(asset: str, daily: pd.DataFrame, variant: str, beta: float, seed: int, s_cal: pd.Series,
                 series_path: Path, cfg_path: Path, cfg: dict, dirs: dict) -> tuple[list[dict], dict]:
    """One feature_lab full-mode run on the modified frame. Returns (one record per horizon, run-level checks)."""
    t0 = time.time()
    dates = pd.DatetimeIndex(daily["date"])
    s_rows = s_cal.reindex(dates).to_numpy(float)
    if not np.isfinite(s_rows).all():
        raise ValueError("planted series does not cover the asset calendar")
    mod = inject(daily, s_rows, beta)
    fl = data.to_feature_lab_frame(mod, asset)
    tag = f"{asset}_{variant}_b{beta:g}_s{seed}"
    data_dir = dirs["fl_data"] / tag
    (data_dir / DR_TF / asset).mkdir(parents=True, exist_ok=True)
    fl.to_parquet(data_dir / DR_TF / asset / "data.parquet", index=False)
    fl_back = load_ohlcv(asset, DR_TF, data_dir=str(data_dir))   # exactly what feature_lab reads
    manifest = dataset_manifest(fl_back, asset, DR_TF)
    name = f"ctrl_{asset}_{variant}_b{beta:g}_s{seed}"
    mod_path = write_module(dirs["modules"] / f"{name}.py", name, series_path)
    run_check("full", [str(mod_path)], asset, DR_TF, config_path=str(cfg_path), data_dir=str(data_dir),
              runs_dir=str(dirs["fl_runs"]))
    exact = rfl.exact_pvalues(fl_back, [str(mod_path)], cfg)
    run_dir = dirs["fl_runs"] / f"{name}_{manifest['sha1'][:6]}"
    res = rfl.read_report(run_dir)
    rows = []
    for h_str, ph in res["per_horizon"].items():
        reasons = ph.get("reasons") or []
        rows.append({"asset": asset, "batch": "C", "feature": res["name"], "kind": res["kind"],
                     "horizon": int(h_str), "verdict": ph["verdict"], "ic": ph["ic_mean"],
                     "p-value": ph["pvalue"], "p_exact": exact[res["name"]][int(h_str)],
                     "reasons": " | ".join(reasons),
                     "_fdr_fail_reason": any("IC not significant after FDR" in r for r in reasons)})
    V, fdr_mismatch, fdr_checked = rfl.finalize_verdicts(rows, cfg["alpha"])
    checks = {"pvalue_recompute_mismatches": sum(0 if rfl.same_written_p(r["p_exact"], r["p-value"]) else 1
                                                  for r in rows),
              "fdr_reason_mismatches": fdr_mismatch, "fdr_reason_checked": fdr_checked}
    out = []
    for _, r in V.iterrows():
        out.append({"asset": asset, "variant": variant, "beta": beta, "seed": seed, "horizon": int(r["horizon"]),
                    "feature": r["feature"], "verdict": r["verdict"], "label": r["label"], "ic": r["ic"],
                    "p_written": r["p-value"], "p_exact": r["p_exact"], "fdr_passed": bool(r["fdr_passed"]),
                    "bh_all": bool(r["bh_all"]), "reasons": r["reasons"], "run_dir": run_dir.name,
                    "runtime_s": round(time.time() - t0, 2)})
    return out, checks


def pass_by_beta(P: pd.DataFrame) -> list[dict]:
    rows = []   # pass_rate = feature_lab PASS; the D5 counts use a 3-horizon family, NOT run1's asset-wide family
    for (asset, variant, beta, h), g in P.groupby(["asset", "variant", "beta", "horizon"]):
        n = len(g)
        k = int((g["verdict"] == "PASS").sum())             # feature_lab's own PASS (FDR batch of one, as run_check)
        lo, hi = wilson(k, n)
        rows.append({"asset": asset, "variant": variant, "beta": beta, "horizon": int(h), "n": n, "n_pass": k,
                     "pass_rate": k / n, "wilson_lo": lo, "wilson_hi": hi,
                     "n_pass_d5": int((g["label"] == "PASS").sum()),   # D5 label, family = own 3 horizons only
                     "n_pass_d5_weak": int((g["label"] == "PASS(weak)").sum()),
                     "ic_mean": float(g["ic"].mean()), "ic_sd": float(g["ic"].std(ddof=1)) if n > 1 else float("nan"),
                     "ic_gaussian_ref": ic_theory(beta / math.sqrt(1 + beta * beta)) if h == 1 else float("nan")})
    return rows


def level_b(assets, seeds: int, run: str, out: Path, s: dict) -> tuple[pd.DataFrame, list[dict], dict]:
    dirs = {k: out / k for k in ("series", "modules", "fl_data", "fl_runs")}
    for d in dirs.values():
        d.mkdir(parents=True, exist_ok=True)
    cfg_path = out / f"config_{run}.yaml"
    rfl.write_config(cfg_path, s)
    cfg = load_config("full", str(cfg_path))
    recs, checks = [], {"pvalue_recompute_mismatches": 0, "fdr_reason_mismatches": 0, "fdr_reason_checked": 0}
    for a in assets:
        daily = rc.load(a)
        for variant in VARIANTS:
            for seed in range(seeds):
                s_cal = planted_series(variant, seed)
                series_path = write_series(dirs["series"] / f"{variant}_s{seed}.parquet", s_cal)
                for beta in BETAS:
                    r, c = pipeline_run(a.name, daily, variant, beta, seed, s_cal, series_path, cfg_path, cfg, dirs)
                    recs += r
                    for key in checks:
                        checks[key] += c[key]
                print(f"  {a.name} {variant} seed {seed}: {len(BETAS)} betas done", flush=True)
    P = pd.DataFrame(recs)
    return P, pass_by_beta(P), checks


# ---------------------------------------------------------------- driver

def parse(argv=None):
    ap = argparse.ArgumentParser(description="P8 positive control for the return tests (post-hoc)")
    ap.add_argument("--run", default="dev", choices=["dev", "run1"])
    ap.add_argument("--level", default="both", choices=["a", "b", "both"])
    ap.add_argument("--assets", nargs="*", default=None, help="subset of asset names (default per level)")
    ap.add_argument("--seeds", type=int, default=10, help="level b: seeds per variant")
    ap.add_argument("--reps", type=int, default=None, help="level a: reps (default 200 run1 / 20 dev)")
    return ap.parse_args(argv)


def main(argv=None) -> None:
    args = parse(argv)
    run = args.run
    s = rc.settings(run)
    out = ROOT / "bench" / "results" / run / "post" / "calib_return"
    out.mkdir(parents=True, exist_ok=True)
    summary_path = out / "summary.json"
    summary = json.loads(summary_path.read_text()) if summary_path.exists() else {}
    summary.update({"note": NOTE, "run": run, "horizons": list(HORIZONS), "block": BLOCK, "alpha": ALPHA,
                    "power_target": POWER_TARGET, "rhos": list(RHOS), "betas": list(BETAS),
                    "variants": list(VARIANTS), "ar_phi": AR_PHI, "n_perm": s["fl_permutation_n"],
                    "leak_samples": s["fl_leak_samples"], "folds": s["fl_folds"]})
    summary.setdefault("runtime_s", {})
    levels = ("a", "b") if args.level == "both" else (args.level,)
    if "a" in levels:
        t0 = time.time()
        names = args.assets or DEFAULT_ASSETS[(run, "a")]
        reps = args.reps or REPS_BY_RUN[run]
        assets = rc.assets(run, names)
        print("level a: scoring only, uses the future target by construction (measures the tests, not the pipeline)")
        print(f"level a: assets {[a.name for a in assets]}, reps {reps}, n_perm {s['fl_permutation_n']}", flush=True)
        power, mde = level_a(assets, HORIZONS, reps, s["fl_permutation_n"])
        merge_by_asset(out / "power_scoring.csv", power).to_csv(out / "power_scoring.csv", index=False)
        mde_all = merge_by_asset(out / "mde.csv", mde)
        mde_all.to_csv(out / "mde.csv", index=False)
        summary["mde"] = mde_all.to_dict(orient="records")
        summary["assets_a"] = list(dict.fromkeys(mde_all["asset"]))
        summary.setdefault("reps_by_asset", {}).update({a.name: reps for a in assets})
        summary["reps"] = reps
        key = "level_a" if summary["runtime_s"].get("level_a") is None else "level_a_" + "_".join(a.name for a in assets)
        summary["runtime_s"][key] = round(time.time() - t0, 1)
        print(mde.to_string(index=False, float_format=lambda x: f"{x:.4g}"))
    if "b" in levels:
        t0 = time.time()
        names = args.assets or DEFAULT_ASSETS[(run, "b")]
        assets = rc.assets(run, names)
        print(f"level b: assets {[a.name for a in assets]}, seeds {args.seeds}, betas {BETAS}", flush=True)
        P, pr, checks = level_b(assets, args.seeds, run, out, s)
        P.to_csv(out / "pipeline.csv", index=False)
        summary["pass_rate_by_beta"] = pr
        summary["seeds"] = args.seeds
        summary["assets_b"] = [a.name for a in assets]
        summary.update(checks)
        summary["runtime_s"]["level_b"] = round(time.time() - t0, 1)
        print(pd.DataFrame(pr).to_string(index=False, float_format=lambda x: f"{x:.4g}"))
    rc.write_json(summary_path, finite_or_none(summary))     # NaN -> null: strict JSON
    print(f"done -> {out}  runtime_s {summary['runtime_s']}")


if __name__ == "__main__":
    main()
