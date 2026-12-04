"""run2 additions (PROTOCOL_run2.md): sample-start rule, run2 assets from the snapshot, naive PSR of I7."""
import json
import math

import numpy as np
import pandas as pd
import pytest

from bench import fetch_yahoo as fy
from bench import report_run2 as r2
from bench import run_common as rc


def _frame(years, bad=None, per_year=250):
    rows = []
    for y in years:
        dates = pd.bdate_range(f"{y}-01-01", periods=per_year)
        nbad = (bad or {}).get(y, 0)
        for i, d in enumerate(dates):
            lo = 100.0 if i < nbad else 99.0
            rows.append({"date": d, "open": 100.0, "high": 100.0 if i < nbad else 101.0, "low": lo, "close": 100.0})
    return pd.DataFrame(rows)


def test_sample_start_skips_years_with_flat_bars_and_keeps_the_rest():
    d = _frame(range(1980, 1990), bad={1980: 200, 1983: 10})       # 1983: 4% flat bars -> fails
    start, per = fy.sample_start(d, last_year=2026)
    assert start == 1984
    assert int(per.loc[1983, "bad"]) == 10


def test_sample_start_one_percent_is_allowed_and_last_year_not_judged():
    d = _frame(range(2000, 2005), bad={2002: 2})                     # 0.8% -> passes
    d = pd.concat([d, _frame([2005], bad={2005: 100}, per_year=120)])  # partial last year, not judged
    start, _ = fy.sample_start(d.reset_index(drop=True), last_year=2005)
    assert start == 2000


def test_sample_start_short_year_fails():
    d = pd.concat([_frame([1990], per_year=150), _frame(range(1991, 1995))]).reset_index(drop=True)
    start, _ = fy.sample_start(d, last_year=2026)
    assert start == 1991


def test_run2_assets_read_first_test_year_from_snapshot(tmp_path, monkeypatch):
    snap = {"files": {n: {"first_test_year": 1990 + i} for i, n in enumerate(rc.RUN2_NAMES)}}
    (tmp_path / "SNAPSHOT_run2.json").write_text(json.dumps(snap))
    monkeypatch.setattr(rc.data, "DATA", tmp_path)
    a = rc.assets("run2")
    assert [x.name for x in a] == ["N225", "GDAXI", "FTSE"]
    assert [x.first_test_year for x in a] == [1990, 1991, 1992]
    assert all(x.trade_mode == "next_close" and x.primary and not x.tradable for x in a)
    assert rc.settings("run2")["fl_permutation_n"] == 5000


def test_naive_psr_matches_normal_formula():
    sr, n = 0.368, 6748
    assert r2.naive_psr(sr, n) == pytest.approx(0.5 * (1 + math.erf(sr / np.sqrt(252) * np.sqrt(n - 1) / np.sqrt(2))))
    assert math.isnan(r2.naive_psr(float("nan"), 100))
    assert r2.naive_psr(0.0, 1000) == pytest.approx(0.5)
