"""Command line for deal_lab.

    deal-lab calendar   --entry h1.csv --path m10.csv --symbol SBER --tz UTC
    deal-lab calibrate  --entry h1.csv --path m10.csv --symbol SBER --tz UTC --out runs
    deal-lab run        --entry h1.csv --path m10.csv --symbol SBER --tz UTC --out runs
    deal-lab audit      --trades trades.csv --pnl-col pnl

Timestamps without a zone need --tz (the zone they were recorded in); files
stamped at bar close need --stamp close.

The ``run`` command performs the full sequence in the only order that makes
the result interpretable: carve the hold-out, calibrate the instrument, then
measure. It refuses to skip the calibration gate.
"""
from __future__ import annotations

import argparse
import json
import sys

import pandas as pd


def _load(a):
    from .data import Dataset
    stamp = a.stamp if a.path_stamp is None else (a.stamp, a.path_stamp)
    return Dataset.from_csv(a.entry, a.path, a.symbol, tz=a.tz, stamp=stamp,
                            entry_bar_seconds=a.bar_seconds)


def _calibrate(st, a):
    return st.calibrate(n_null=a.n_null, n_entry=a.n_entry,
                        synthetic=a.synthetic_null)


def cmd_calendar(a) -> int:
    ds = _load(a)
    print(json.dumps({**ds.calendar(), "alignment": ds.alignment()}, indent=2))
    return 0


def cmd_calibrate(a) -> int:
    from .study import Study
    st = Study([_load(a)], workdir=a.out)
    st.carve_holdout(months=a.holdout_months)
    cal = _calibrate(st, a)
    print("\n=== null (should read zero on nothing) ===")
    print(cal.null.to_string(index=False))
    print("\n=== power (should find a planted effect) ===")
    print(cal.curve.to_string(index=False))
    bad = cal.null[~cal.null["eligible"]]
    if len(bad):
        print(f"\n{len(bad)} cells are INELIGIBLE: their nominal test misfires "
              f"too often to carry a verdict at any effect size.")
    return 0


def cmd_run(a) -> int:
    from .study import Study
    st = Study([_load(a)], workdir=a.out)
    print("== 1. carve hold-out (before anything is measured)")
    print(st.carve_holdout(months=a.holdout_months).to_string(index=False))
    print("\n== 2. calibrate the instrument (GATE)")
    _calibrate(st, a)
    print("\n== 3. measure")
    cells = st.phase0()
    v = st.verdict(cells)
    print("\n== verdict")
    print(json.dumps(v, indent=2))
    if v["verdict"] == "FAIL":
        print("\nFAIL stops the work: the EV gate is not run and the hold-out "
              "stays closed. A negative result written up is a successful "
              "outcome for this pipeline, not a failed one.")
    return 0


def cmd_audit(a) -> int:
    from . import audit as A
    df = pd.read_csv(a.trades)
    if a.pnl_col not in df:
        print(f"column {a.pnl_col!r} not in {list(df.columns)}")
        return 2
    pnl = df[a.pnl_col].to_numpy(dtype=float)
    ci, pw = A.widest(pnl), A.power(pnl)
    conc, be = A.concentration(pnl), A.breakeven(pnl)
    print(json.dumps({"n": int(len(pnl)), "total": float(pnl.sum()),
                      "expectancy": float(pnl.mean()),
                      "ci": ci.get("gating"), "power": pw,
                      "concentration": conc, "breakeven": be,
                      "verdict": A.verdict(pw, ci, conc)},
                     indent=2, default=str))
    return 0


def main(argv=None) -> int:
    from . import __version__
    p = argparse.ArgumentParser(prog="deal-lab", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--version", action="version", version=f"deal-lab {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    def common(sp):
        sp.add_argument("--entry", required=True, help="entry-timeframe CSV (e.g. h1)")
        sp.add_argument("--path", required=True, help="finer path-timeframe CSV")
        sp.add_argument("--symbol", required=True)
        sp.add_argument("--tz", default=None,
                        help="zone of timestamps that carry none (e.g. UTC, Europe/Moscow)")
        sp.add_argument("--stamp", choices=("open", "close"), default="open",
                        help="what ts marks in the files (default: bar open)")
        sp.add_argument("--path-stamp", choices=("open", "close"), default=None,
                        help="override --stamp for the path file")
        sp.add_argument("--bar-seconds", type=int, default=None,
                        help="entry bar length; measured from the data by default")

    def calib(sp):
        sp.add_argument("--n-null", type=int, default=20)
        sp.add_argument("--n-entry", type=int, default=None,
                        help="calibrate on the last N research bars (default: all)")
        sp.add_argument("--synthetic-null", action="store_true",
                        help="1.0 behaviour: synthetic 1h market instead of the data")

    c = sub.add_parser("calendar", help="describe the data and its calendar")
    common(c)
    c.set_defaults(fn=cmd_calendar)

    c = sub.add_parser("calibrate", help="null + power curve for this data")
    common(c)
    c.add_argument("--out", default="runs")
    c.add_argument("--holdout-months", type=int, default=12)
    calib(c)
    c.set_defaults(fn=cmd_calibrate)

    c = sub.add_parser("run", help="hold-out, calibration and measurement")
    common(c)
    c.add_argument("--out", default="runs")
    c.add_argument("--holdout-months", type=int, default=12)
    calib(c)
    c.set_defaults(fn=cmd_run)

    c = sub.add_parser("audit", help="audit a realised trade record")
    c.add_argument("--trades", required=True)
    c.add_argument("--pnl-col", default="pnl")
    c.set_defaults(fn=cmd_audit)

    a = p.parse_args(argv)
    from .data import DataError, HoldoutViolation
    from .study import CalibrationRequired
    try:
        return a.fn(a)
    except (DataError, HoldoutViolation, CalibrationRequired) as e:
        print(f"deal-lab: {type(e).__name__}: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
