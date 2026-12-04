"""EV pricing and model fitting (audit 2026-10 findings 2, 7, 8, 11, 12)."""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from deal_lab import CostModel, DataError
from deal_lab import audit as A
from deal_lab import ev as EV
from deal_lab import labeller as L
from deal_lab import models as M
from deal_lab import phase0 as P

from conftest import frames_from_path, random_walk

# ---- EV: stops fill where the price actually was ---------------------------

def _gap_frames():
    """Flat market, then a gap DOWN straight through any stop: the path bar
    that touches the lower barrier opens far below it."""
    per, n_bars = 12, 120
    price = np.full(per * n_bars, 100.0)
    entry, path = frames_from_path(price, 3600, 300, wiggle=0.02, seed=1)
    j = per * 61                                # first path bar of entry bar 61
    path.loc[j:, ["open", "high", "low", "close"]] -= 5.0
    path.loc[j, "high"] = path.loc[j, "open"] + 0.01
    g = np.arange(len(path)) // per
    entry["open"] = path.groupby(g)["open"].first().to_numpy()
    entry["high"] = path.groupby(g)["high"].max().to_numpy()
    entry["low"] = path.groupby(g)["low"].min().to_numpy()
    entry["close"] = path.groupby(g)["close"].last().to_numpy()
    return entry, path


def test_a_gapped_stop_costs_more_than_k():
    entry, path = _gap_frames()
    tab = L.build_tables(entry, path)
    k, H = 2.0, 8
    up_over, dn_over, exit_idx = EV.barrier_gaps(tab, path, k, H)
    t = 58                                       # fill at bar 59; the gap opens bar 61
    lab = L.label_cell(tab, k, H, path)
    assert lab["resolved"][t] and lab["y_up"][t] == 0
    gap_atr = (tab.fill[t] - k * tab.atr[t] - path["open"].iloc[12 * 61]) / tab.atr[t]
    assert dn_over[t] == pytest.approx(gap_atr) and dn_over[t] > 10
    assert path["ts"].iloc[exit_idx[t]] == entry["ts"].iloc[61]
    long_pnl = EV.realised_pnl(k, lab["y_up"][[t]], lab["resolved"][[t]], lab["ambiguous"][[t]],
                               np.zeros(1), np.array([1]), up_over[[t]], dn_over[[t]])
    short_pnl = EV.realised_pnl(k, lab["y_up"][[t]], lab["resolved"][[t]], lab["ambiguous"][[t]],
                                np.zeros(1), np.array([-1]), up_over[[t]], dn_over[[t]])
    assert long_pnl[0] == pytest.approx(-(k + dn_over[t]))
    assert short_pnl[0] == pytest.approx(k)      # take-profit: no gap credit


def test_without_gaps_pnl_is_plus_minus_k_as_before():
    y = np.array([1, 0, 1, 0])
    res = np.ones(4, bool)
    amb = np.zeros(4, bool)
    side = np.array([1, 1, -1, -1])
    np.testing.assert_allclose(EV.realised_pnl(2.0, y, res, amb, np.zeros(4), side),
                               [2.0, -2.0, -2.0, 2.0])


# ---- EV: costs for any symbol ------------------------------------------------

def test_unknown_symbols_need_a_cost_model():
    with pytest.raises(DataError, match="no cost model for 'SBER'"):
        EV.cost_per_row("SBER", np.array([300.0]), np.array([2.0]))
    c = EV.cost_per_row("SBER", np.array([300.0]), np.array([2.0]),
                        costs={"SBER": CostModel(spread=0.02, commission_bp_per_side=1.0)})
    assert c[0] == pytest.approx((0.02 + 2 * 1e-4 * 300.0) / 2.0)


def test_builtin_costs_are_unchanged():
    c = EV.cost_per_row("XAUUSD", np.array([2000.0]), np.array([5.0]))
    assert c[0] == pytest.approx((0.30 + 2 * 0.7e-4 * 2000.0) / 5.0)
    assert EV.SPREAD_PX["EURUSD"] == 0.00003


def test_slippage_and_carry():
    cm = CostModel(spread=0.0, commission_bp_per_side=0.0, slippage_atr=0.05,
                   carry_bp_per_day=1.0)
    assert cm.per_row(np.array([100.0]), np.array([1.0]))[0] == pytest.approx(0.10)
    assert cm.carry(np.array([100.0]), np.array([0.5]), np.array([3.0]))[0] == \
        pytest.approx(1e-4 * 100.0 * 3.0 / 0.5)


def test_run_ev_cell_accepts_a_cost_model_for_any_symbol():
    entry, path = frames_from_path(random_walk(12 * 7000, seed=9, per=12), 3600, 300,
                                   wiggle=0.005, seed=9)
    tab = L.build_tables(entry, path)
    from deal_lab import features as F
    X = F.compute(entry).to_numpy(float)
    r = EV.run_ev_cell("ANY", tab, path, X, 1.0, 8, 12, train=3000, test=1000,
                       costs=CostModel(spread=0.001))
    assert r["status"] in ("OK", "NO_DEALS")


# ---- models ------------------------------------------------------------------

def test_catboost_does_not_choose_trees_on_the_test_fold(monkeypatch):
    cb = pytest.importorskip("catboost")
    seen = {}
    orig = cb.CatBoostClassifier.fit

    def spy(self, X, *a, **kw):
        seen.update(kw)
        seen["n_args"] = len(a)
        return orig(self, X, *a, **kw)

    monkeypatch.setattr(cb.CatBoostClassifier, "fit", spy)
    rng = np.random.default_rng(0)
    X = rng.normal(size=(1500, 3))
    y = rng.integers(0, 2, 1500).astype(float)
    w, off = np.ones(1500), np.zeros(1500)
    M.fit_boosted(X[:1000], y[:1000], w[:1000], off[:1000],
                  X[1000:], y[1000:], w[1000:], off[1000:])
    assert "eval_set" not in seen and seen["n_args"] == 0


def test_select_lambda_purges_bars_not_rows(monkeypatch):
    """Rows 10 bars apart: a 48-bar purge drops 4 rows, not 48."""
    sizes = []
    orig = M.OffsetLogistic.fit

    def spy(self, X, y, w, offset):
        sizes.append(len(y))
        return orig(self, X, y, w, offset)

    monkeypatch.setattr(M.OffsetLogistic, "fit", spy)
    rng = np.random.default_rng(1)
    n = 1000
    X = rng.normal(size=(n, 2))
    y = rng.integers(0, 2, n).astype(float)
    M.select_lambda(X, y, np.ones(n), np.zeros(n), ts_idx=np.arange(n) * 10,
                    lams=(1.0,), n_inner=3, purge=48)
    v0 = int(np.linspace(0, n, 5).astype(int)[1])
    assert sizes[0] == v0 - 4          # bars 2460..2490 lie within 48 bars of 2500


def test_resolve_target_does_not_look_at_later_folds():
    """Changing labels in the last fold must not move the first fold's dLL."""
    entry, path = frames_from_path(random_walk(12 * 7000, seed=3, per=12, vol_rho=0.9), 3600,
                                   300, wiggle=0.01, seed=3)
    tab = L.build_tables(entry, path)
    from deal_lab import features as F
    X = F.compute(entry).to_numpy(float)
    kw = dict(train=2500, test=800, boosted=None, target="resolve")
    a = P.run_cell(tab, path, X, 1.0, 8, 12, **kw)
    later = 2500 + 96 + 800 + 200
    tab.t_up[later:] = tab.no_touch
    tab.t_dn[later:] = tab.no_touch
    b = P.run_cell(tab, path, X, 1.0, 8, 12, **kw)
    # equal up to float rounding (weights are rescaled twice). In 1.0 this edit
    # moved fold 0 from dLL -0.000672 to -0.000801 and its offset 2.54 -> 2.31.
    assert a["per_fold"][0]["dLL"] == pytest.approx(b["per_fold"][0]["dLL"], rel=1e-9)
    assert a["per_fold"][0]["offset"] == pytest.approx(b["per_fold"][0]["offset"], rel=1e-12)


# ---- audit -------------------------------------------------------------------

def test_negative_autocorrelation_never_inflates_the_sample():
    pnl = np.tile([1.0, -1.0], 20) + np.random.default_rng(0).normal(0, 0.01, 40)
    pw = A.power(pnl)
    assert pw["autocorr_lag1"] < -0.9
    assert pw["n_effective"] <= pw["n"]


def test_trade_fingerprint_ignores_size_and_order():
    from deal_lab.power import effective_trials, trade_fingerprint
    t = pd.date_range("2024-01-01", periods=5, freq="1D", tz="UTC")
    a = trade_fingerprint(t, [1, -1, 1, 1, -1])
    b = trade_fingerprint(t[::-1], [-1, 1, 1, -1, 1])
    c = trade_fingerprint(t, [1, 1, 1, 1, -1])
    assert a == b != c
    assert effective_trials([a, b, c]) == 2
