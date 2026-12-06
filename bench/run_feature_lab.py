"""feature_lab full-mode runner (PROTOCOL.md section 6; hypotheses H1, H2; interpretation rule DEVIATIONS.md D5).

Usage:  cd ~/research/portfolio/repo && .venv/Scripts/python.exe bench/run_feature_lab.py --run dev [--assets A B]

Batch A (F1): every top-level *.py in ALGOTRADING_NEW feature_lab/features (failed/ is not read) except META names in
run_common.EXCLUDE (hour, ny_rollover_window_flag). A file is skipped (recorded in summary.json "skipped_features") if
it fails to load, compute or validate, has a duplicate META name, or is excluded.
Batch B (DR): one generated feature_lab module per column of bench.lib.features.dr_features (dr_dir, dr_ev_ms,
dr_ev_flip, dr_bars_since_event, dr_last_disp). Each module's compute(df) rebuilds the daily OHLC frame (session date =
New York date of ts) and returns its column. The module memoises the last full-frame result keyed on the exact OHLC
bytes (a pure cache; prefixes used by the leakage test are recomputed).

Outputs, all under bench/results/<run>/run_feature_lab/:
  fl_data/d1/<ASSET>/data.parquet   feature_lab frame from bench.lib.data.to_feature_lab_frame (ts, OHLCV, symbol)
  config_<run>.yaml                 feature_lab configs/default.yaml with the benchmark overrides (shared.horizons
                                    [1, 5, 20], shared.block 20, full.embargo 20, full.folds / leak_samples /
                                    permutation_n from run_common.settings(run)); everything else unchanged
  dr_modules/<col>.py               generated feature_lab modules for batch B (META + compute)
  fl_runs/<feature>_<sha6>/         feature_lab write_run output per feature and asset (results.json, report.md,
                                    config.yaml, data_manifest.json, plots/); sha6 = dataset manifest sha1 prefix
  verdicts.csv                      one row per asset x batch x feature x horizon with columns:
                                    asset, batch (A = F1, B = DR), feature, kind, horizon, verdict (PASS/WARN/FAIL as
                                    written by feature_lab), label (PASS, PASS(weak), WARN, FAIL), ic (feature_lab
                                    pooled IC), p-value (block permutation p as written by feature_lab, 4 dp),
                                    p_exact (the same permutation p, unrounded, recomputed with feature_lab's
                                    block_permutation_pvalue and the same seed; round(p_exact, 4) must equal p-value),
                                    fdr_passed (BH per horizon within asset x batch on p_exact, as cli.run_check does),
                                    categorical (kind == categorical),
                                    bh_all (BH over all horizons x features of the ASSET, both batches, on p_exact;
                                    DEVIATIONS D5 wording, see note), weak (PASS and (categorical or not bh_all)),
                                    reasons (feature_lab reasons joined)
  summary.json                      keys listed below

summary.json keys:
  run                 "dev" or "run1"
  assets              asset names run, in order
  primary_assets      subset with primary=True (H1/H2 use these)
  horizons            [1, 5, 20]
  settings            run_common.settings(run) used for folds / leak_samples / permutation_n
  config_path         path of the written feature_lab config yaml
  n_features          {asset: {"A": n, "B": n}} features actually checked by feature_lab
  skipped_features    {asset: {feature_file_or_name: error text}} batch A files not checked (see above)
  excluded_features   [META names removed by run_common.EXCLUDE]
  datasets            {asset: feature_lab dataset manifest (symbol, tf, rows, start, end, sha1)}
  counts              {asset: {batch: {horizon: {"PASS": n, "PASS(weak)": n, "WARN": n, "FAIL": n}}}}
                      PASS counts non-weak PASS only; PASS(weak) counts weak PASS (D5)
  pass_features       {asset: {batch: {horizon: [names of non-weak PASS]}}}
  pass_weak_features  {asset: {batch: {horizon: [names of PASS(weak)]}}}
  H1_violations       batch A feature names with a non-weak PASS at h = 5 or 20 on every primary asset
                      (null if fewer than two primary assets were run)
  H2_violations       [{"batch": "A"|"B", "feature": name}] of DR features (batch B, and batch A names starting
                      with "dr_") with a non-weak PASS at any horizon on every primary asset (null if fewer than two)
  pvalue_recompute_mismatches  rows where round(p_exact, 4) differs from the written p-value (expected 0; shows that
                      the recomputed permutation p is the one feature_lab used)
  fdr_reason_checked  rows whose feature_lab FDR outcome is determinable from the written verdict/reasons: FAIL with
                      "IC not significant after FDR" -> False; PASS or WARN -> True (fdr is checked before them)
  fdr_reason_mismatches  checked rows where the reconstructed fdr_passed differs from that outcome, in EITHER direction
                      (expected 0)
  dr_modules          list of generated batch B module files
  runtime_s           wall time of this run in seconds

Notes on the statistics:
  - bh_all follows the frozen DEVIATIONS D5 text: BH over all horizons x features of the asset (batches A and B
    together), not per batch. The task spec wording "asset and batch" conflicts with D5; this runner implements D5
    (the stricter one: a smaller family makes more PASS survive). Owner to confirm.
  - feature_lab's own FDR is per horizon over the batch's features (cli.run_check) and uses unrounded p-values.
    fdr_passed and bh_all are therefore computed from p_exact (unrounded, same seed, same function), not from the
    4-dp p-value written to results.json. Reconstruction is checked against the written reasons
    (fdr_reason_checked / fdr_reason_mismatches) and p_exact against the written p-values (pvalue_recompute_mismatches).
  - Primary-asset rules use the asset's primary flag from run_common.assets (SPY, QQQ in run1; GSPC62 is reported
    but not used for H1/H2). GSPC62 'open' is flagged unreliable (DEVIATIONS D2).
"""
from __future__ import annotations

import hashlib
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import numpy as np  # noqa: E402
import pandas as pd  # noqa: E402
import yaml  # noqa: E402

from bench import run_common as rc  # noqa: E402
from bench.lib import data, features, stats  # noqa: E402
from feature_lab.cli import run_check  # noqa: E402
from feature_lab.config import load_config  # noqa: E402
from feature_lab.contract import load_feature, validate_output  # noqa: E402
from feature_lab.data import load_ohlcv  # noqa: E402
from feature_lab.report import dataset_manifest  # noqa: E402
from feature_lab.stats import block_permutation_pvalue  # noqa: E402
from feature_lab.target import forward_return  # noqa: E402

# identical to the file run1 read from the source repository (DEVIATIONS R12); env overrides.
FL_DEFAULT_CONFIG = Path(os.environ.get(
    "BENCH_FL_CONFIG", rc.ROOT / "packages" / "feature_lab" / "feature_lab" / "configs" / "default.yaml"))
DR_KINDS = {"dr_dir": "categorical", "dr_ev_ms": "binary", "dr_ev_flip": "binary",
            "dr_bars_since_event": "continuous", "dr_last_disp": "binary"}
DR_TF = "d1"
BLOCK = 20                       # PROTOCOL section 6: block 20
PRIMARY_HZ_H1 = (5, 20)          # H1 horizons
HZ_H2 = tuple(rc.HORIZONS)       # H2: any horizon
MODULE_TEMPLATE = '''"""Generated by bench/run_feature_lab.py (batch B, PROTOCOL section 5 F2).

META name = {col}. compute(df) rebuilds the daily OHLC frame (session date = New York date of ts) and returns the
column {col} of bench.lib.features.dr_features, which is causal (see its docstring). The memo below caches only the
result for the exact OHLC values of the last call; it carries no state between different inputs.
"""
import hashlib
import sys

import numpy as np
import pandas as pd

_ROOT = {root!r}
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from bench.lib import data as _data  # noqa: E402
from bench.lib import features as _features  # noqa: E402

META = {{"name": {col!r}, "kind": {kind!r}, "warmup": 1, "seed": None, "author": "bench"}}
_COL = {col!r}
_memo = {{}}


def _daily(df):
    ts = pd.to_datetime(df["ts"], utc=True).dt.tz_convert("America/New_York")
    return pd.DataFrame({{
        "date": ts.dt.tz_localize(None).dt.normalize().to_numpy(),
        "open": df["open"].to_numpy(float),
        "high": df["high"].to_numpy(float),
        "low": df["low"].to_numpy(float),
        "close": df["close"].to_numpy(float),
        "volume": df["volume"].to_numpy(float),
    }})


def compute(df):
    arr = np.ascontiguousarray(df[["open", "high", "low", "close", "volume"]].to_numpy(float))
    key = hashlib.sha1(arr.tobytes()).hexdigest()
    if key not in _memo:
        _memo.clear()
        full = _features.dr_features(_data.check_daily(_daily(df)))
        _memo[key] = full[_COL].to_numpy(float)
    return pd.Series(_memo[key].copy(), index=df.index, name=_COL)
'''


def write_config(path: Path, s: dict) -> None:
    raw = yaml.safe_load(FL_DEFAULT_CONFIG.read_text(encoding="utf-8"))
    raw["shared"]["horizons"] = list(rc.HORIZONS)
    raw["shared"]["block"] = BLOCK
    raw["full"]["embargo"] = rc.EMBARGO
    raw["full"]["folds"] = s["fl_folds"]
    raw["full"]["leak_samples"] = s["fl_leak_samples"]
    raw["full"]["permutation_n"] = s["fl_permutation_n"]
    path.write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")


def write_dr_modules(dr_dir: Path) -> list[Path]:
    dr_dir.mkdir(parents=True, exist_ok=True)
    paths = []
    for col, kind in DR_KINDS.items():
        p = dr_dir / f"{col}.py"
        p.write_text(MODULE_TEMPLATE.format(root=str(ROOT), col=col, kind=kind), encoding="utf-8")
        paths.append(p)
    return paths


def select_batch_a(fl_frame: pd.DataFrame, skipped: dict, excluded: list) -> list[str]:
    """Feature files of batch A that load, compute and validate on the feature_lab frame."""
    ok, seen = [], set()
    for p in sorted(rc.FEATURES_DIR.glob("*.py")):
        try:
            feat = load_feature(str(p))
        except Exception as e:  # noqa: BLE001 - recorded
            skipped[p.name] = f"load: {type(e).__name__}: {e}"
            continue
        if feat.name in rc.EXCLUDE:
            excluded.append(feat.name)
            continue
        if feat.name in seen:
            skipped[p.name] = f"duplicate META name {feat.name}"
            continue
        try:
            out = feat.compute(fl_frame)
            validate_output(fl_frame, out)
        except Exception as e:  # noqa: BLE001 - recorded
            skipped[p.name] = f"compute: {type(e).__name__}: {e}"
            continue
        seen.add(feat.name)
        ok.append(str(p))
    return ok


def read_report(run_dir: Path) -> dict:
    return json.loads((run_dir / "results.json").read_text(encoding="utf-8"))


def feature_lab_fdr_outcome(verdict: str, fdr_fail_reason: bool):
    """FDR outcome implied by feature_lab's written verdict: False if the FDR reason is present, True if the verdict
    is PASS or WARN (decide() checks FDR before every PASS/WARN branch), None if undeterminable (other FAIL)."""
    if fdr_fail_reason:
        return False
    if verdict in ("PASS", "WARN"):
        return True
    return None


def finalize_verdicts(rows: list[dict], alpha: float) -> tuple[pd.DataFrame, int, int]:
    """D5 labels and the FDR reconstruction on the unrounded p-values (column p_exact).

    Returns (verdicts table, FDR reason mismatches in either direction, number of rows checked against the reason)."""
    cols = ["asset", "batch", "feature", "kind", "horizon", "verdict", "label", "ic", "p-value", "p_exact",
            "fdr_passed", "categorical", "bh_all", "weak", "reasons"]
    V = pd.DataFrame(rows, columns=cols + ["_fdr_fail_reason"])
    V["p_exact"] = V["p_exact"].astype(float)
    V["categorical"] = V["kind"].eq("categorical")
    V["fdr_passed"] = False
    V["bh_all"] = False
    for _, g in V.groupby(["asset", "batch", "horizon"]):
        V.loc[g.index, "fdr_passed"] = stats.bh(g["p_exact"].to_numpy(float), alpha)
    for _, g in V.groupby(["asset"]):          # D5: family = all horizons x features of the asset
        V.loc[g.index, "bh_all"] = stats.bh(g["p_exact"].to_numpy(float), alpha)
    is_pass = V["verdict"].eq("PASS")
    V["weak"] = is_pass & (V["categorical"] | ~V["bh_all"])
    V["label"] = np.select([V["weak"], is_pass], ["PASS(weak)", "PASS"], default="")
    V["label"] = V["label"].where(V["label"] != "", V["verdict"])
    checked, mismatch = 0, 0
    for verdict, fl_reason, fdr in zip(V["verdict"], V["_fdr_fail_reason"], V["fdr_passed"]):
        outcome = feature_lab_fdr_outcome(verdict, bool(fl_reason))
        if outcome is None:
            continue
        checked += 1
        mismatch += int(outcome != bool(fdr))
    return V.drop(columns=["_fdr_fail_reason"]), mismatch, checked


def exact_pvalues(fl_frame: pd.DataFrame, paths: list[str], cfg: dict) -> dict:
    """{feature name: {horizon: unrounded block permutation p}}, the same call cli.run_check makes for its FDR
    (same target, block, permutation_n and seed = META seed or 0)."""
    out: dict = {}
    for p in paths:
        feat = load_feature(p)
        vals = feat.compute(fl_frame)
        seed = feat.seed if feat.seed is not None else 0
        out[feat.name] = {}
        for h in cfg["horizons"]:
            tgt = forward_return(fl_frame, h)
            out[feat.name][int(h)] = block_permutation_pvalue(vals, tgt, feat.kind, cfg["block"],
                                                              cfg["permutation_n"], seed)
    return out


def same_written_p(p_exact: float, written) -> bool:
    """feature_lab writes None for NaN, else round(float(p), 4)."""
    if written is None:
        return bool(np.isnan(p_exact))
    return round(float(p_exact), 4) == written


def tally(V: pd.DataFrame) -> tuple[dict, dict, dict]:
    """Per asset / batch / horizon counts and the PASS and PASS(weak) feature lists."""
    counts: dict = {}
    pass_f: dict = {}
    pass_w: dict = {}
    for asset in V["asset"].unique():
        counts[asset], pass_f[asset], pass_w[asset] = {}, {}, {}
        for batch in ("A", "B"):
            counts[asset][batch], pass_f[asset][batch], pass_w[asset][batch] = {}, {}, {}
            for h in rc.HORIZONS:
                g = V[(V.asset == asset) & (V.batch == batch) & (V.horizon == h)]
                counts[asset][batch][str(h)] = {
                    "PASS": int((g.label == "PASS").sum()),
                    "PASS(weak)": int((g.label == "PASS(weak)").sum()),
                    "WARN": int((g.verdict == "WARN").sum()),
                    "FAIL": int((g.verdict == "FAIL").sum()),
                }
                pass_f[asset][batch][str(h)] = sorted(g.loc[g.label == "PASS", "feature"].tolist())
                pass_w[asset][batch][str(h)] = sorted(g.loc[g.label == "PASS(weak)", "feature"].tolist())
    return counts, pass_f, pass_w


def h_violations(V: pd.DataFrame, primary: list[str]):
    """H1 and H2 (PROTOCOL section 7) on non-weak PASS labels. None if fewer than two primary assets were run."""
    if len(primary) < 2:
        return None, None

    def nonweak_pass(asset: str, batch: str, name: str, hzs) -> bool:
        g = V[(V.asset == asset) & (V.batch == batch) & (V.feature == name) & V.horizon.isin(hzs)]
        return bool((g.label == "PASS").any())

    names_a = sorted(V.loc[V.batch == "A", "feature"].unique())
    h1 = [n for n in names_a if all(nonweak_pass(p, "A", n, PRIMARY_HZ_H1) for p in primary)]
    cand = sorted(set(V.loc[V.batch == "B", "feature"].unique()) | {n for n in names_a if n.startswith("dr_")})
    h2 = []
    for n in cand:
        for batch in ("B", "A"):
            if batch == "A" and not n.startswith("dr_"):
                continue
            if not ((V.batch == batch) & (V.feature == n)).any():
                continue
            if all(nonweak_pass(p, batch, n, HZ_H2) for p in primary):
                h2.append({"batch": batch, "feature": n})
    return h1, h2


def main() -> None:
    t0 = time.time()
    args = rc.parse_args("feature_lab full runner (PROTOCOL section 6)")
    run = args.run
    s = rc.settings(run)
    out = rc.out_dir(run, "run_feature_lab")
    fl_data = out / "fl_data"
    fl_runs = out / "fl_runs"
    dr_dir = out / "dr_modules"
    fl_runs.mkdir(parents=True, exist_ok=True)
    cfg_path = out / f"config_{run}.yaml"
    write_config(cfg_path, s)
    dr_paths = write_dr_modules(dr_dir)
    fl_cfg = load_config("full", str(cfg_path))          # exactly the merged config cli.run_check uses
    alpha = fl_cfg["alpha"]

    asset_list = rc.assets(run, args.assets)
    skipped_all: dict = {}
    excluded: list = []
    datasets: dict = {}
    n_features: dict = {}
    rows: list[dict] = []
    pv_mismatch = 0

    for a in asset_list:
        df = rc.load(a)
        fl = data.to_feature_lab_frame(df, a.name)
        d_dir = fl_data / DR_TF / a.name
        d_dir.mkdir(parents=True, exist_ok=True)
        fl.to_parquet(d_dir / "data.parquet", index=False)
        fl_back = load_ohlcv(a.name, DR_TF, data_dir=str(fl_data))   # exactly what feature_lab will read
        manifest = dataset_manifest(fl_back, a.name, DR_TF)
        datasets[a.name] = manifest
        sha6 = manifest["sha1"][:6]

        skipped: dict = {}
        a_paths = select_batch_a(fl_back, skipped, excluded)
        skipped_all[a.name] = skipped
        n_features[a.name] = {"A": len(a_paths), "B": len(dr_paths)}

        for batch, paths in (("A", a_paths), ("B", [str(p) for p in dr_paths])):
            reports = run_check("full", paths, a.name, DR_TF, config_path=str(cfg_path),
                                data_dir=str(fl_data), runs_dir=str(fl_runs))
            exact = exact_pvalues(fl_back, paths, fl_cfg)
            for rep in reports:
                run_dir = fl_runs / f"{rep.name}_{sha6}"
                res = read_report(run_dir)
                for h_str, ph in res["per_horizon"].items():
                    reasons = ph.get("reasons") or []
                    p_exact = exact[res["name"]][int(h_str)]
                    if not same_written_p(p_exact, ph["pvalue"]):
                        pv_mismatch += 1
                    rows.append({
                        "asset": a.name, "batch": batch, "feature": res["name"], "kind": res["kind"],
                        "horizon": int(h_str), "verdict": ph["verdict"], "ic": ph["ic_mean"],
                        "p-value": ph["pvalue"], "p_exact": p_exact, "reasons": " | ".join(reasons),
                        "_fdr_fail_reason": any("IC not significant after FDR" in r for r in reasons),
                    })

    V, fdr_mismatch, fdr_checked = finalize_verdicts(rows, alpha)
    V.to_csv(out / "verdicts.csv", index=False)
    counts, pass_f, pass_w = tally(V)
    primary = [a.name for a in asset_list if a.primary]
    h1, h2 = h_violations(V, primary)

    summary = {
        "run": run,
        "assets": [a.name for a in asset_list],
        "primary_assets": primary,
        "horizons": list(rc.HORIZONS),
        "settings": s,
        "config_path": str(cfg_path),
        "n_features": n_features,
        "skipped_features": skipped_all,
        "excluded_features": sorted(set(excluded)),
        "datasets": datasets,
        "counts": counts,
        "pass_features": pass_f,
        "pass_weak_features": pass_w,
        "H1_violations": h1,
        "H2_violations": h2,
        "pvalue_recompute_mismatches": pv_mismatch,
        "fdr_reason_checked": fdr_checked,
        "fdr_reason_mismatches": fdr_mismatch,
        "dr_modules": [str(p) for p in dr_paths],
        "runtime_s": round(time.time() - t0, 1),
    }
    rc.write_json(out / "summary.json", summary)
    print(f"done in {summary['runtime_s']} s -> {out}")


if __name__ == "__main__":
    main()
