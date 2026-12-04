"""Compare a freshly computed result CSV with the committed one, cell by cell, with a float tolerance.

A rerun on the same data can change the last binary digit of a float (a different numpy or BLAS build sums in
a different order), so `git diff` shows edits that are not real differences. This script reports a mismatch
only when a numeric cell differs by more than the tolerance, or a text cell differs at all.

    python bench/compare_results.py NEW.csv COMMITTED.csv
    python bench/compare_results.py NEW.csv git:HEAD:path/to/NEW.csv     # the committed version, read with git show
    python bench/compare_results.py NEW.csv COMMITTED.csv --drop bug=I7 --show bug=I3,asset=SPY --cols ic_mean,sharpe_ann

--drop removes matching rows from both files before comparing (repeatable). --show prints the matching rows of the
new file. Exit code: 0 = match, 1 = mismatch, 2 = a file is missing.
"""
from __future__ import annotations

import argparse
import io
import subprocess
import sys
from pathlib import Path

import numpy as np
import pandas as pd


def _mask(df: pd.DataFrame, spec: str) -> pd.Series:
    m = pd.Series(True, index=df.index)
    for part in spec.split(","):
        col, _, val = part.partition("=")
        m &= df[col].astype(str) == val
    return m


def compare(new: pd.DataFrame, ref: pd.DataFrame, rtol: float, atol: float) -> list[str]:
    """Return one line per difference (empty list = the two frames match)."""
    if list(new.columns) != list(ref.columns):
        return [f"columns differ: {list(new.columns)} vs {list(ref.columns)}"]
    if len(new) != len(ref):
        return [f"row count differs: {len(new)} vs {len(ref)}"]
    out = []
    for col in new.columns:
        a, b = new[col], ref[col]
        if pd.api.types.is_numeric_dtype(a) and pd.api.types.is_numeric_dtype(b):
            x, y = a.to_numpy(float), b.to_numpy(float)
            same = np.isclose(x, y, rtol=rtol, atol=atol, equal_nan=True) | (x == y)
            bad = np.flatnonzero(~same)
            if len(bad):
                rel = np.abs(x[bad] - y[bad]) / np.maximum(np.abs(y[bad]), atol)
                out.append(f"column {col}: {len(bad)} cells differ, largest relative difference "
                           f"{np.nanmax(rel):.3g} (row {bad[np.nanargmax(rel)]}: {x[bad][np.nanargmax(rel)]!r} "
                           f"vs {y[bad][np.nanargmax(rel)]!r})")
        else:
            sa, sb = a.astype(object).where(a.notna(), ""), b.astype(object).where(b.notna(), "")
            same = (sa.astype(str) == sb.astype(str)).to_numpy()
            bad = np.flatnonzero(~same)
            if len(bad):
                out.append(f"column {col}: {len(bad)} cells differ (row {bad[0]}: {a.iloc[bad[0]]!r} "
                           f"vs {b.iloc[bad[0]]!r})")
    return out


def read(spec: str) -> pd.DataFrame | None:
    """Read a CSV path, or 'git:REV:PATH' through git show. None if it does not exist."""
    if spec.startswith("git:"):
        proc = subprocess.run(["git", "show", spec[4:]], capture_output=True, text=True)
        return pd.read_csv(io.StringIO(proc.stdout)) if proc.returncode == 0 else None
    return pd.read_csv(spec) if Path(spec).exists() else None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Compare a recomputed result CSV with the committed one.")
    ap.add_argument("new", help="freshly computed CSV")
    ap.add_argument("ref", help="committed CSV to compare against, or git:REV:PATH")
    ap.add_argument("--drop", action="append", default=[], metavar="COL=VAL[,COL=VAL]",
                    help="drop matching rows from both files first (repeatable)")
    ap.add_argument("--show", default=None, metavar="COL=VAL[,COL=VAL]", help="print matching rows of NEW")
    ap.add_argument("--cols", default=None, help="comma-separated columns for --show")
    ap.add_argument("--rtol", type=float, default=1e-9)
    ap.add_argument("--atol", type=float, default=1e-12)
    args = ap.parse_args(argv)
    new, ref = read(args.new), read(args.ref)
    for spec, df in ((args.new, new), (args.ref, ref)):
        if df is None:
            print(f"compare_results: cannot read {spec}", file=sys.stderr)
            return 2
    for spec in args.drop:
        new = new[~_mask(new, spec)].reset_index(drop=True)
        ref = ref[~_mask(ref, spec)].reset_index(drop=True)
    if args.show:
        sel = new[_mask(new, args.show)]
        cols = args.cols.split(",") if args.cols else list(new.columns)
        print(sel[cols].to_string(index=False))
    diffs = compare(new, ref, args.rtol, args.atol)
    for d in diffs:
        print("DIFF", d)
    n_cells = new.shape[0] * new.shape[1]
    if diffs:
        print(f"MISMATCH {args.new} vs {args.ref}: {len(diffs)} column(s) differ beyond rtol {args.rtol:g}")
        return 1
    print(f"MATCH {args.new} vs {args.ref}: {new.shape[0]} rows, {n_cells} cells within rtol {args.rtol:g}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
