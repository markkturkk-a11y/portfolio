"""Calibration on the data being studied (audit 2026-10 finding 5).

1.0 calibrated every study on a constant-volatility random walk with a 24h
calendar and one-hour bars, so its null threshold described a market unlike
the real one. Directional targets are now calibrated on sign-flipped copies of
the real data: same calendar, gaps, volatility clustering and bar shapes; only
the direction of the next bar is made unpredictable.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from deal_lab import Dataset, Study
from deal_lab import features as F
from deal_lab import labeller as L
from deal_lab.power import calibrate, signflip_market

from conftest import frames_from_path, random_walk


def _clustered(n_entry=6000, seed=0):
    """Hourly bars on 10-minute paths with strong volatility clustering."""
    e, p = frames_from_path(random_walk(n_entry * 6, seed=seed, per=6, vol_rho=0.97),
                            3600, 600, wiggle=0.0, seed=seed)
    ts = e["ts"]
    keep = ts.dt.day_of_week < 5                          # a 24/5 calendar with weekend gaps
    e = e[keep].reset_index(drop=True)
    p = p[p["ts"].dt.floor("1h").isin(set(e["ts"]))].reset_index(drop=True)
    return e, p


def test_signflip_keeps_calendar_magnitudes_and_consistency():
    e, p = _clustered()
    E, Pf = signflip_market(e, p, seed=3)
    assert list(Pf["ts"]) == list(p["ts"]) and list(E["ts"]) == list(e["ts"])
    a0 = np.abs(np.diff(np.log(p["close"].to_numpy())))
    a1 = np.abs(np.diff(np.log(Pf["close"].to_numpy())))
    np.testing.assert_allclose(a0, a1, atol=1e-9)
    ds = Dataset(E, Pf, "SF")
    assert ds.alignment()["match_rate"][0] == 1.0     # entry bars = their path bars
    np.testing.assert_allclose(Pf["volume"], p["volume"])


def test_signflip_null_is_fair_across_seeds():
    e, p = _clustered(seed=1)
    ups = []
    for s in range(8):
        E, Pf = signflip_market(e, p, seed=s)
        tab = L.build_tables(E, Pf)
        lab = L.label_cell(tab, 1.0, 8, Pf)
        m = lab["resolved"] & lab["valid"] & ~lab["ambiguous"]
        ups.append(lab["y_up"][m].mean())
    ups = np.array(ups)
    se = ups.std(ddof=1) / np.sqrt(len(ups))
    assert abs(ups.mean() - 0.5) < 4 * se + 1e-3, ups


def test_signflip_effect_plants_mean_reversion():
    e, p = _clustered(seed=2)
    E, _ = signflip_market(e, p, effect=1.0, seed=0)
    cl = ((E["close"] - E["low"]) / (E["high"] - E["low"])).to_numpy()
    nxt_up = (E["close"] > E["open"]).to_numpy()[1:]
    hi = cl[:-1] > 0.8
    lo = cl[:-1] < 0.2
    # after closing near the high the next bar falls far more often, and vice versa
    assert nxt_up[hi].mean() < 0.35 and nxt_up[lo].mean() > 0.65


def test_calibrate_on_real_layout_reads_zero_and_finds_a_planted_effect():
    e, p = _clustered(n_entry=7000, seed=4)
    ds = Dataset(e, p, "C")
    cal = calibrate([(0.5, 4)], lambda df: F.compute(df).to_numpy(float), source=ds,
                    n_null=6, effects=(0.0, 0.6), seeds=(0, 1), train=2500, test=800,
                    verbose=False)
    assert cal.meta["mode"] == "signflip" and cal.meta["bar_seconds"] == 3600
    row = cal.null.iloc[0]
    assert row["n"] == 6 and bool(row["eligible"])
    assert row["null_mean"] < 2e-3                        # reads ~zero on nothing
    det = cal.curve.set_index("effect")["detection"]
    assert det.loc[0.6] == 1.0                             # finds what was planted
    assert det.loc[0.0] <= 0.5


def test_amplitude_target_uses_constant_vol_on_the_real_calendar():
    e, p = _clustered(n_entry=4000, seed=5)
    ds = Dataset(e, p, "C")
    cal = calibrate([(1.0, 8)], lambda df: F.compute(df).to_numpy(float), source=ds,
                    target="resolve", n_null=2, effects=(0.0,), seeds=(0,),
                    train=1500, test=500, verbose=False)
    assert cal.meta["mode"] == "synthetic_on_calendar"


def test_study_calibrates_on_its_research_slice(tmp_path):
    e, p = _clustered(n_entry=6000, seed=6)
    st = Study([Dataset(e, p, "C")], workdir=tmp_path, cells=[(1.0, 8)],
               train=2500, test=800)
    st.carve_holdout(months=1)
    cal = st.calibrate(n_null=2, effects=(0.0,), seeds=(0,), verbose=False)
    research_bars = int(st.holdout._d["symbols"]["C"]["research_bars"])
    assert cal.meta["entry_bars"] == research_bars
    assert (tmp_path / "calibration.json").exists()
    df = st.phase0(verbose=False)
    assert df["calibrated"].all()


def test_study_per_symbol_calibration_is_looked_up_by_symbol(tmp_path):
    a, b = _clustered(n_entry=5000, seed=7), _clustered(n_entry=5000, seed=8)
    st = Study([Dataset(*a, "A"), Dataset(*b, "B")], workdir=tmp_path,
               cells=[(1.0, 8)], train=2000, test=700)
    st.carve_holdout(months=1)
    cals = st.calibrate(per_symbol=True, n_null=2, effects=(0.0,), seeds=(0,),
                        verbose=False)
    assert set(cals) == {"A", "B"}
    null = pd.read_csv(tmp_path / "null.csv")
    assert set(null["symbol"]) == {"A", "B"}
