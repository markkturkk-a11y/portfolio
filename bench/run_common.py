"""Shared runner settings (PROTOCOL.md). Every runner takes --run NAME: 'dev' (development fixture + synthetic,
reduced settings, for building and testing code), 'run1' (the single pre-registered run on public data) or 'run2'
(the second pre-registered run on non-US indices, PROTOCOL_run2.md).

    from bench.run_common import assets, out_dir, settings
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
for p in (ROOT, ROOT / "dr"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from bench.lib import data  # noqa: E402

# feature_lab features as frozen at 6e2c831; this copy has the identical tree (DEVIATIONS R12). env overrides.
FEATURES_DIR = Path(os.environ.get("BENCH_FEATURES_DIR", ROOT / "packages" / "feature_lab" / "features"))
EXCLUDE = ("hour", "ny_rollover_window_flag")
HORIZONS = (1, 5, 20)
VOL_HORIZONS = (5, 20)
COSTS_BP = (0, 1, 2, 5, 10)
BASE_COST_BP = 2.0
EMBARGO = 20
CHRONOS_RELEASE = pd.Timestamp("2025-11-01")


@dataclass(frozen=True)
class Asset:
    name: str
    first_test_year: int
    trade_mode: str          # 'next_open' or 'next_close' (DEVIATIONS D2)
    tradable: bool
    primary: bool            # hypotheses with "both SPY and QQQ" use primary assets


RUN1 = (Asset("SPY", 2000, "next_open", True, True),
        Asset("QQQ", 2003, "next_open", True, True),
        Asset("GSPC62", 1970, "next_close", False, False))
RUN2_NAMES = ("N225", "GDAXI", "FTSE")    # first test years come from data/SNAPSHOT_run2.json (PROTOCOL_run2.md section 1)
DEV = (Asset("DEVGOLD", 2022, "next_open", True, True),
       Asset("DEVSYN", 2005, "next_open", True, True))

SETTINGS = {
    "run1": {"fl_leak_samples": 5000, "fl_permutation_n": 500, "fl_folds": 8, "bootstrap_reps": 2000},
    "run2": {"fl_leak_samples": 5000, "fl_permutation_n": 5000, "fl_folds": 8, "bootstrap_reps": 2000},
    "dev": {"fl_leak_samples": 200, "fl_permutation_n": 50, "fl_folds": 4, "bootstrap_reps": 200},
}


def parse_args(desc: str, configure=None):
    ap = argparse.ArgumentParser(description=desc)
    ap.add_argument("--run", default="dev", choices=["dev", "run1", "run2"])
    ap.add_argument("--assets", nargs="*", default=None, help="subset of asset names")
    if configure is not None:          # runner-specific opt-in flags (added after run2; defaults unchanged)
        configure(ap)
    return ap.parse_args()


def run2_assets() -> tuple:
    """Indices, not tradable: next-close fills, gross P&L; all three are primary (PROTOCOL_run2.md sections 1-2)."""
    snap = json.loads((data.DATA / "SNAPSHOT_run2.json").read_text())["files"]
    return tuple(Asset(n, int(snap[n]["first_test_year"]), "next_close", False, True) for n in RUN2_NAMES)


def assets(run: str, names=None):
    a = RUN1 if run == "run1" else run2_assets() if run == "run2" else DEV
    return [x for x in a if names is None or x.name in names]


def settings(run: str) -> dict:
    return SETTINGS[run]


def load(asset: Asset) -> pd.DataFrame:
    """run1 and run2 assets read bench/data; dev assets read the development fixture or a synthetic frame."""
    if asset.name == "DEVGOLD":
        return data.check_daily(pd.read_parquet(ROOT / "bench" / "tests" / "fixtures" / "dev_xauusd_D1.parquet"))
    if asset.name == "DEVSYN":
        from bench.tests.conftest import synthetic_daily
        return data.check_daily(synthetic_daily(n=6000, seed=7, drift=0.0002))
    return data.load_daily(asset.name)


def out_dir(run: str, runner: str) -> Path:
    p = ROOT / "bench" / "results" / run / runner
    p.mkdir(parents=True, exist_ok=True)
    return p


def write_json(path: Path, obj) -> None:
    def conv(o):
        if isinstance(o, (np.floating, np.integer)):
            return o.item()
        if isinstance(o, (pd.Timestamp,)):
            return str(o)
        raise TypeError(type(o))
    path.write_text(json.dumps(obj, indent=1, default=conv))
