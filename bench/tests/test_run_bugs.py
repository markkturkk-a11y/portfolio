"""Regression checks for bench/run_bugs.py (synthetic frames only; never reads bench/data)."""
import numpy as np
import pandas as pd

from bench import run_bugs as rb
from bench.bugs import i1_dropna_positional, i6_optimistic_intrabar
from bench.lib import walkforward
from bench.tests.conftest import synthetic_daily


def test_walk_forward_embargo_is_20_rows_after_label_end():
    df = synthetic_daily(n=3000, seed=3)
    dates = pd.DatetimeIndex(df["date"])
    first = int(dates.year.min()) + 3
    for y, tr, te in walkforward.yearly_splits(dates, first, embargo=rb.rc.EMBARGO, max_h=rb.MAX_H):
        label_end = tr[-1] + rb.H                      # last training label reads rows up to j + H
        assert te[0] - label_end - 1 == rb.rc.EMBARGO, y


def test_i1_positional_join_pairs_features_of_later_rows():
    df = synthetic_daily(n=200, seed=1)
    feats = pd.DataFrame({"f": df["close"].to_numpy(float)})
    feats.iloc[:3, 0] = np.nan                         # warm-up rows dropped by dropna()
    target = pd.Series(np.arange(200, dtype=float))
    X = i1_dropna_positional.join_features_to_targets(feats, target).drop(columns=["target"])
    # target row k carries the features of raw row k + 3
    assert np.allclose(X["f"].iloc[:-3].to_numpy(), feats["f"].iloc[3:].to_numpy())
    assert X["f"].iloc[-3:].isna().all()


def test_i6_optimistic_win_rate_never_below_clean():
    df = synthetic_daily(n=800, seed=5, vol=0.02)
    atr = rb.atr20(df)
    buggy = i6_optimistic_intrabar.simulate_barrier_trades_optimistic(df, atr, max_days=5)
    clean = rb.barrier_trades_clean(df, atr, max_days=5)
    assert len(buggy) == len(clean)
    assert (buggy["outcome"] == "tp").sum() >= (clean["outcome"] == "tp").sum()


def test_strategy_from_pos_matches_sign_strategy():
    rng = np.random.default_rng(0)
    pred = rng.standard_normal(300)
    pred[:20] = np.nan
    trade = rng.standard_normal(300) * 0.01
    trade[-2:] = np.nan
    a = rb.strategy(pred, trade)
    mask = np.isfinite(pred)
    b = rb.strategy_from_pos(np.sign(np.where(mask, pred, 0.0)), mask, trade)
    assert np.isclose(a["sharpe"], b["sharpe"]) and a["n"] == b["n"]


def test_bug_modules_name_an_audit_origin():
    import importlib
    import pathlib
    root = pathlib.Path(rb.__file__).resolve().parent / "bugs"
    for f in sorted(root.glob("i[1-8]_*.py")):
        mod = importlib.import_module(f"bench.bugs.{f.stem}")
        assert "Audit origin" in (mod.__doc__ or ""), f.name
