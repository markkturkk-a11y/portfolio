"""F2 (post-hoc follow-up, pre-registered in bench/post/PREREG_followups_2026-11-30.md): the P7 null calibration of
feature_lab rerun with 5,000 permutations and block lengths L in {20, 60, 120}.

The analysis is bench/post/calib_null_feature_lab.run_analysis (P7), unchanged: SPY, run1 frame, 200 noise features
(iid / ar09 / ar099 / rw, seeds 0..49), feature_lab full mode, write_config + run_check + exact_pvalues +
finalize_verdicts with the D5 labels. This wrapper changes only two keys of the feature_lab config that P7 writes:

    full.permutation_n = 5000        shared.block = L

(it wraps run_feature_lab.write_config; rfl.BLOCK is set to L so that summary.json "block" records the block used).

Speed, not a change of method. feature_lab computes the same block permutation p up to three times per feature x
horizon (run_check's batch FDR, check_feature, and the bench's exact_pvalues recompute). block_permutation_pvalue is a
pure function of (feature values, target values, kind, block, n_perm, seed). Before run_check runs, this wrapper
computes every (feature, horizon) p once, in a process pool over all CPU cores, with feature_lab's own
block_permutation_pvalue on the same frame feature_lab loads, and installs a memo in front of block_permutation_pvalue
in feature_lab.cli, feature_lab.check and bench.run_feature_lab. The memo key is the SHA-1 of the feature and target
arrays plus (kind, block, n_perm, seed); a key that is not in the memo is computed by the original function and
counted ("memo_misses", expected 0). Every p used is therefore the value the unpatched code computes.

    python bench/lowprio.py bench/post/calib_null_blocks.py --blocks 20 60 120 --data-dir <bench data dir>
    python bench/post/calib_null_blocks.py --run dev --per-kind 2 --kinds iid --assets DEVSYN --blocks 20   (smoke)
    python bench/post/calib_null_blocks.py --check-p7 8 --data-dir <...>   (reproduce P7 p_exact, 500 perms, block 20)

Outputs under bench/results/post_followups/f2/block_<L>/ (verdicts.csv, summary.json, config_run1.yaml as in P7,
plus f2_meta.json); F2_p7_rerun.csv in bench/results/post_followups/f2/ collects all finished block lengths.
"""
from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import platform
import subprocess
import sys
import time
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[2]
for p in (ROOT, ROOT / "dr"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bench import run_common as rc  # noqa: E402
from bench import run_feature_lab as rfl  # noqa: E402
from bench.lib import data  # noqa: E402
import feature_lab.check as fl_check  # noqa: E402
import feature_lab.cli as fl_cli  # noqa: E402
from feature_lab.config import load_config  # noqa: E402
from feature_lab.contract import load_feature  # noqa: E402
from feature_lab.data import load_ohlcv  # noqa: E402
from feature_lab.stats import block_permutation_pvalue as _orig_bpp  # noqa: E402
from feature_lab.target import forward_return  # noqa: E402

_spec = importlib.util.spec_from_file_location("calib_null_feature_lab",
                                               ROOT / "bench" / "post" / "calib_null_feature_lab.py")
cal = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(cal)

PERM_N = 5000
BLOCKS = (20, 60, 120)
OUT_ROOT = ROOT / "bench" / "results" / "post_followups" / "f2"
P7_DIR = ROOT / "bench" / "results" / "run1" / "post" / "calib_null"

_MEMO: dict = {}
_STATS = {"hits": 0, "misses": 0}
_WORKERS = max(1, (os.cpu_count() or 2) - 1)


def _key(feature: pd.Series, target: pd.Series, kind, block, n_perm, seed) -> str:
    h = hashlib.sha1()
    h.update(np.ascontiguousarray(feature.to_numpy(float)).tobytes())
    h.update(np.ascontiguousarray(target.to_numpy(float)).tobytes())
    h.update(repr((str(kind), int(block), int(n_perm), int(seed))).encode())
    return h.hexdigest()


def memo_bpp(feature, target, kind, block, n_perm, seed):
    k = _key(feature, target, kind, block, n_perm, seed)
    if k in _MEMO:
        _STATS["hits"] += 1
        return _MEMO[k]
    _STATS["misses"] += 1
    p = _orig_bpp(feature, target, kind, block, n_perm, seed)
    _MEMO[k] = p
    return p


def _pvalue_task(args):
    """Worker: all horizons of one feature on the frame feature_lab loads. Returns [(key, p), ...]."""
    path, symbol, tf, data_dir, horizons, block, n_perm = args
    df = load_ohlcv(symbol, tf, data_dir=data_dir)
    feat = load_feature(path)
    vals = feat.compute(df)
    seed = feat.seed if feat.seed is not None else 0
    out = []
    for h in horizons:
        tgt = forward_return(df, h)
        out.append((_key(vals, tgt, feat.kind, block, n_perm, seed),
                    _orig_bpp(vals, tgt, feat.kind, block, n_perm, seed)))
    return out


def _precompute(paths, symbol, tf, config_path, data_dir, log):
    cfg = load_config("full", config_path)
    tasks = [(p, symbol, tf, data_dir, list(cfg["horizons"]), cfg["block"], cfg["permutation_n"]) for p in paths]
    t0 = time.time()
    with ProcessPoolExecutor(max_workers=_WORKERS) as ex:
        for i, res in enumerate(ex.map(_pvalue_task, tasks), 1):
            _MEMO.update(res)
            if i % 10 == 0 or i == len(tasks):
                log(f"  p-values {i}/{len(tasks)} features, {time.time() - t0:.0f} s")
    return round(time.time() - t0, 1)


def _install(block: int, log, timing: dict):
    orig_write = rfl.write_config
    orig_run_check = rfl.run_check

    def write_config(path, s):
        orig_write(path, s)
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        raw["shared"]["block"] = block
        raw["full"]["permutation_n"] = PERM_N
        Path(path).write_text(yaml.safe_dump(raw, sort_keys=False), encoding="utf-8")

    def run_check(mode, paths, symbol, tf, config_path=None, data_dir=None, runs_dir=None, **kw):
        log(f"precomputing permutation p-values: {len(paths)} features, {_WORKERS} workers")
        timing["precompute_s"] = _precompute(paths, symbol, tf, config_path, data_dir, log)
        t0 = time.time()
        r = orig_run_check(mode, paths, symbol, tf, config_path=config_path, data_dir=data_dir,
                           runs_dir=runs_dir, **kw)
        timing["run_check_s"] = round(time.time() - t0, 1)
        log(f"run_check done in {timing['run_check_s']} s")
        return r

    rfl.write_config = write_config
    rfl.run_check = run_check
    rfl.BLOCK = block
    fl_cli.block_permutation_pvalue = memo_bpp
    fl_check.block_permutation_pvalue = memo_bpp
    rfl.block_permutation_pvalue = memo_bpp
    return orig_write, orig_run_check


def _sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _git_commit() -> str | None:
    try:
        return subprocess.run(["git", "-C", str(ROOT), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
    except Exception:  # noqa: BLE001
        return os.environ.get("F2_GIT_COMMIT")


def _versions() -> dict:
    import scipy
    return {"python": platform.python_version(), "numpy": np.__version__, "pandas": pd.__version__,
            "scipy": scipy.__version__, "yaml": yaml.__version__, "platform": platform.platform(),
            "cpu_count": os.cpu_count(), "workers": _WORKERS}


def collect(out_root: Path, blocks) -> pd.DataFrame:
    """One row per source (P7 block 20 at 500 perms, and each finished F2 block) x kind x horizon."""
    rows = []
    srcs = [("P7", 20, 500, P7_DIR / "summary.json")]
    srcs += [("F2", L, PERM_N, out_root / f"block_{L}" / "summary.json") for L in blocks]
    for src, L, nperm, path in srcs:
        if not path.exists():
            rows.append({"source": src, "block": L, "permutation_n": nperm, "status": "missing"})
            continue
        s = json.loads(path.read_text())
        for asset, by_kind in s["results"].items():
            for kind, by_h in by_kind.items():
                for h, c in by_h.items():
                    rows.append({
                        "source": src, "block": L, "permutation_n": nperm, "status": "done", "asset": asset,
                        "kind": kind, "horizon": int(h), "n": c["n"], "PASS": c["counts"]["PASS"],
                        "PASS_weak": c["counts"]["PASS(weak)"], "WARN": c["counts"]["WARN"],
                        "FAIL": c["counts"]["FAIL"],
                        "false_pass": c["counts"]["PASS"] + c["counts"]["PASS(weak)"],
                        "false_pass_rate": c["false_pass_rate"], "false_pass_lo": c["false_pass_ci95"][0],
                        "false_pass_hi": c["false_pass_ci95"][1], "share_p_lt_05": c["share_p_lt_05"],
                        "share_p_lt_05_lo": c["share_p_lt_05_ci95"][0],
                        "share_p_lt_05_hi": c["share_p_lt_05_ci95"][1], "ks_p_uniform": c["ks_p_uniform"],
                        "anti_conservative": c["anti_conservative"],
                    })
    df = pd.DataFrame(rows)
    df.to_csv(out_root / "F2_p7_rerun.csv", index=False)
    return df


def check_p7(n_feat: int, data_dir: str | None) -> int:
    """Reproduce P7 p_exact (block 20, 500 perms) for the first n_feat features of each kind, on the run1 SPY frame."""
    V = pd.read_csv(P7_DIR / "verdicts.csv")
    a = rc.assets("run1", ["SPY"])[0]
    fl = data.to_feature_lab_frame(rc.load(a), a.name)
    tmp = OUT_ROOT / "_check_p7"
    d = tmp / "fl_data" / rfl.DR_TF / a.name
    d.mkdir(parents=True, exist_ok=True)
    fl.to_parquet(d / "data.parquet", index=False)
    paths = [str(cal.write_noise_module(tmp / "mods", k, s)) for k in cal.KINDS for s in range(n_feat)]
    tasks = [(p, a.name, rfl.DR_TF, str(tmp / "fl_data"), list(rc.HORIZONS), 20, 500) for p in paths]
    with ProcessPoolExecutor(max_workers=_WORKERS) as ex:
        res = list(ex.map(_pvalue_task, tasks))
    bad = 0
    for p, r in zip(paths, res):
        name = Path(p).stem
        for h, (_, pv) in zip(rc.HORIZONS, r):
            ref = V[(V.feature == name) & (V.horizon == h)]["p_exact"].iloc[0]
            ok = abs(pv - ref) < 1e-12
            bad += not ok
            print(f"{name} h={h}: {pv:.6f} vs P7 {ref:.6f} {'ok' if ok else 'MISMATCH'}")
    print(f"check_p7: {len(paths) * len(rc.HORIZONS)} p-values, {bad} mismatches")
    return bad


def main(argv=None) -> None:
    global _WORKERS
    ap = argparse.ArgumentParser(description="F2: P7 null calibration with 5000 permutations and block L")
    ap.add_argument("--run", default="run1", choices=["dev", "run1"])
    ap.add_argument("--assets", nargs="*", default=None)
    ap.add_argument("--per-kind", type=int, default=50, dest="per_kind")
    ap.add_argument("--kinds", nargs="*", default=list(cal.KINDS), choices=list(cal.KINDS))
    ap.add_argument("--blocks", nargs="*", type=int, default=list(BLOCKS))
    ap.add_argument("--data-dir", default=None, help="bench data directory read in place (default bench/data)")
    ap.add_argument("--workers", type=int, default=None)
    ap.add_argument("--out-root", default=None)
    ap.add_argument("--check-p7", type=int, default=0, dest="check_p7")
    a = ap.parse_args(argv)
    if a.workers:
        _WORKERS = a.workers
    if a.data_dir:
        data.DATA = Path(a.data_dir)
    if a.check_p7:
        sys.exit(1 if check_p7(a.check_p7, a.data_dir) else 0)
    out_root = Path(a.out_root) if a.out_root else OUT_ROOT
    out_root.mkdir(parents=True, exist_ok=True)
    logf = open(out_root / "f2_log.txt", "a", encoding="utf-8")

    def log(msg):
        line = f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}"
        print(line, flush=True)
        logf.write(line + "\n")
        logf.flush()

    inputs = {}
    for name in ("SPY_D1.parquet", "SNAPSHOT.json"):
        p = data.DATA / name
        if p.exists():
            inputs[name] = _sha256(p)
    for L in a.blocks:
        out = out_root / f"block_{L}"
        out.mkdir(parents=True, exist_ok=True)
        timing: dict = {}
        _MEMO.clear()
        _STATS.update(hits=0, misses=0)
        saved = _install(L, log, timing)
        log(f"block {L}: start (permutation_n {PERM_N}, per_kind {a.per_kind}, kinds {a.kinds})")
        t0 = time.time()
        try:
            summary = cal.run_analysis(a.run, a.assets, a.per_kind, list(a.kinds), out)
        finally:
            rfl.write_config, rfl.run_check = saved
        cfg = yaml.safe_load((out / f"config_{a.run}.yaml").read_text(encoding="utf-8"))
        meta = {
            "analysis": "F2 (pre-registered post-hoc follow-up): P7 with permutation_n 5000 and block L",
            "prereg": "bench/post/PREREG_followups_2026-11-30.md",
            "block": L, "permutation_n": PERM_N,
            "config_block": cfg["shared"]["block"], "config_permutation_n": cfg["full"]["permutation_n"],
            "note_settings": "summary.json 'settings' is rc.settings(run) as P7 records it (fl_permutation_n 500); "
                             "the config actually used has permutation_n and block as above",
            "memo_hits": _STATS["hits"], "memo_misses": _STATS["misses"], "memo_size": len(_MEMO),
            "timing_s": {**timing, "total": round(time.time() - t0, 1)},
            "git_commit": _git_commit(), "versions": _versions(), "input_sha256": inputs,
            "dataset_sha1": {k: v["sha1"] for k, v in summary["datasets"].items()},
        }
        rc.write_json(out / "f2_meta.json", meta)
        log(f"block {L}: done in {meta['timing_s']['total']} s, memo hits {_STATS['hits']} misses "
            f"{_STATS['misses']}")
        for line in summary["reading"]:
            log("  " + line)
        collect(out_root, BLOCKS)
    log("all requested blocks done")


if __name__ == "__main__":
    main()
