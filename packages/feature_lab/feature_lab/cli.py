# feature_lab/feature_lab/cli.py
from __future__ import annotations
import argparse, glob, sys, tempfile
from pathlib import Path
import pandas as pd
from .config import load_config
from .contract import load_feature
from .data import load_ohlcv
from .target import forward_return
from .stats import block_permutation_pvalue, benjamini_hochberg
from .check import check_feature
from .report import write_run, dataset_manifest

def _expand(paths: list[str]) -> list[str]:
    out: list[str] = []
    for p in paths:
        out.extend(sorted(glob.glob(p)) if any(c in p for c in "*?[") else [p])
    return out

def run_check(mode, feature_paths, symbol, tf, config_path=None,
              data_dir=None, runs_dir=None, reference_dir=None):
    config = load_config(mode, config_path)
    df = load_ohlcv(symbol, tf, data_dir=data_dir)
    manifest = dataset_manifest(df, symbol, tf)
    feats = [load_feature(p) for p in _expand(feature_paths)]

    reference = None
    if mode == "full":
        ref_dir = Path(reference_dir) if reference_dir is not None else (
            Path(__file__).resolve().parent.parent / "reference_features")
        ref_paths = sorted(ref_dir.glob("*.py")) if ref_dir.is_dir() else []
        if ref_paths:
            ref_feats = [load_feature(str(p)) for p in ref_paths]
            reference = pd.DataFrame({rf.name: rf.compute(df) for rf in ref_feats},
                                     index=df.index)

    # batch FDR across features, per horizon (full mode with permutations only)
    fdr_maps = {f.name: None for f in feats}
    if mode == "full" and config["permutation_n"] > 0:
        per_h_pass: dict[int, dict[str, bool]] = {}
        for h in config["horizons"]:
            tgt = forward_return(df, h)
            names, pvals = [], []
            for f in feats:
                vals = f.compute(df)
                p = block_permutation_pvalue(vals, tgt, f.kind, config["block"],
                                             config["permutation_n"],
                                             f.seed if f.seed is not None else 0)
                names.append(f.name); pvals.append(p)
            flags = benjamini_hochberg(pvals, config["alpha"])
            per_h_pass[h] = dict(zip(names, flags, strict=True))
        fdr_maps = {f.name: {h: per_h_pass[h][f.name] for h in config["horizons"]}
                    for f in feats}

    reports = []
    for f in feats:
        rep = check_feature(f, df, mode, config, reference=reference,
                            fdr_passed_by_horizon=fdr_maps[f.name])
        reports.append(rep)
        prim = config["horizons"][0]
        ph = rep.per_horizon[prim]
        if mode == "full":
            out = Path(runs_dir or (Path(__file__).resolve().parent.parent / "runs"))
            run_dir = out / f"{f.name}_{manifest['sha1'][:6]}"
            write_run(str(run_dir), rep, config, manifest)
            print(f"{f.name:20s} {rep.verdict.level:5s} "
                  f"IC(h={prim})={ph['ic_mean']} -> {run_dir}")
        else:
            leak = "ok" if rep.leakage.passed else "LEAK"
            print(f"{f.name:20s} FAST  IC(h={prim})={ph['ic_mean']} "
                  f"leak:{leak}  (indicative)")
    return reports

def main(argv=None) -> int:
    ap = argparse.ArgumentParser(
        prog="featurecheck",
        description="Check whether candidate features carry real, non-leaked information "
                    "about future returns. 'demo' runs fast mode on bundled synthetic data.",
        epilog="examples:\n"
               "  featurecheck demo\n"
               "  featurecheck fast features/example_dist_ema20.py --symbol EURUSD --tf h1\n"
               "  featurecheck full \"features/*.py\" --symbol EURUSD --tf h1 --data-root data",
        formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("mode", choices=["fast", "full", "demo"],
                    help="fast = quick indicative check; full = authoritative check with "
                         "permutations and FDR; demo = fast mode on bundled synthetic data")
    ap.add_argument("features", nargs="*",
                    help="feature files or globs (demo: defaults to two bundled features, "
                         "one honest and one with a planted look-ahead)")
    ap.add_argument("--symbol", default=None, help="symbol folder under the data root "
                    "(required for fast and full)")
    ap.add_argument("--tf", default="h1", choices=["m1", "m5", "h1", "d1", "w1"])
    ap.add_argument("--data-root", default=None, metavar="DIR",
                    help="folder holding <tf>/<symbol>/*.parquet (default: the data/ folder "
                         "next to the package)")
    ap.add_argument("--config", default=None)
    a = ap.parse_args(argv)
    if a.mode == "demo":
        from . import demo
        feats = a.features or sorted(str(p) for p in demo.FEATURES_DIR.glob("*.py"))
        mode, symbol, tf = "fast", demo.SYMBOL, demo.TF
        print(f"demo: fast mode on synthetic daily data ({symbol}, {tf}); "
              "it is not market data, so a real-looking IC here means nothing")
    else:
        if not a.features:
            ap.error("give at least one feature file")
        if not a.symbol:
            ap.error("--symbol is required for fast and full")
        feats, mode, symbol, tf, data_root = a.features, a.mode, a.symbol, a.tf, a.data_root
    missing = [f for f in feats if not _expand([f]) or not all(Path(p).is_file() for p in _expand([f]))]
    if missing:
        print(f"featurecheck: error: no feature file matches {', '.join(missing)}", file=sys.stderr)
        return 2
    try:
        if a.mode == "demo":
            with tempfile.TemporaryDirectory() as tmp:
                run_check(mode, feats, symbol, tf, config_path=a.config,
                          data_dir=str(demo.write_data_root(tmp)))
        else:
            run_check(mode, feats, symbol, tf, config_path=a.config, data_dir=data_root)
    except FileNotFoundError as e:
        print(f"featurecheck: error: {e}. Put OHLCV parquet files under <data root>/{tf}/{symbol}/, "
              "pass --data-root DIR, or try 'featurecheck demo'.", file=sys.stderr)
        return 2
    return 0

if __name__ == "__main__":
    sys.exit(main())
