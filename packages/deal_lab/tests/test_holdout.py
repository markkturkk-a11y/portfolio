"""Spec test 18 -- hold-out discipline, enforced in code rather than intention.

The confirmation window must be unreadable until a cell is pre-registered,
pre-registration must be possible exactly once, and a carved boundary must
never move. These are the rules that make the hold-out worth having; if any
of them is soft, every confirmation result is suspect.
"""
from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from deal_lab.data import Dataset, Holdout, HoldoutViolation


def _dataset(n_entry: int = 3600, seed: int = 0) -> Dataset:
    rng = np.random.default_rng(seed)
    t0 = pd.Timestamp("2022-01-03", tz="UTC")
    ets = pd.date_range(t0, periods=n_entry, freq="1h")
    price = 100 * np.exp(np.cumsum(rng.normal(0, 0.001, n_entry)))
    entry = pd.DataFrame({"ts": ets, "open": price, "high": price * 1.001,
                          "low": price * 0.999, "close": price,
                          "volume": np.ones(n_entry)})
    pts = pd.date_range(t0, periods=n_entry * 6, freq="10min")
    pp = np.repeat(price, 6)
    path = pd.DataFrame({"ts": pts, "open": pp, "high": pp * 1.001,
                         "low": pp * 0.999, "close": pp,
                         "volume": np.ones(n_entry * 6)})
    return Dataset(entry=entry, path=path, symbol="T")


def test_confirmation_refuses_before_preregistration(tmp_path):
    ds = _dataset()
    h = Holdout(tmp_path / "lock.json")
    h.carve(ds, months=1)
    with pytest.raises(HoldoutViolation):
        h.confirmation(ds)


def test_confirmation_opens_after_preregistration(tmp_path):
    ds = _dataset()
    h = Holdout(tmp_path / "lock.json")
    h.carve(ds, months=1)
    h.preregister({"k": 1.0, "H": 8, "side": "long"})
    conf = h.confirmation(ds)
    res = h.research(ds)
    # research and confirmation partition the entries with no overlap
    assert len(conf.entry) > 0 and len(res.entry) > 0
    assert res.entry["ts"].max() < conf.entry["ts"].min()
    assert len(res.entry) + len(conf.entry) == len(ds.entry)


def test_preregistration_happens_exactly_once(tmp_path):
    h = Holdout(tmp_path / "lock.json")
    h.carve(_dataset(), months=1)
    h.preregister({"k": 1.0, "H": 8})
    with pytest.raises(RuntimeError):
        h.preregister({"k": 2.0, "H": 4})


def test_carve_never_moves_an_existing_boundary(tmp_path):
    ds = _dataset()
    h = Holdout(tmp_path / "lock.json")
    first = h.carve(ds, months=1)
    # a second carve with different months must NOT re-carve
    second = h.carve(ds, months=2)
    assert second["research_end"] == first["research_end"]
    assert second["months"] == first["months"]


def test_lock_survives_reload(tmp_path):
    """The lock is the file, not the object: a fresh instance must enforce
    the same state."""
    p = tmp_path / "lock.json"
    ds = _dataset()
    h1 = Holdout(p)
    h1.carve(ds, months=1)
    h1.preregister({"k": 1.5, "H": 4})

    h2 = Holdout(p)              # new object, same file
    assert h2.preregistered == {"k": 1.5, "H": 4}
    with pytest.raises(RuntimeError):
        h2.preregister({"k": 3.0, "H": 8})
    # and the boundary is byte-identical
    assert h2.carve(ds)["research_end"] == h1.carve(ds)["research_end"]


# --------------------------------------------------------------------------
# 1.1: one boundary for all symbols, a checked research window, one opening
# (audit 2026-10 finding 9)
# --------------------------------------------------------------------------

def _shift_end(ds: Dataset, days: int) -> Dataset:
    """Same symbol data, cut ``days`` earlier."""
    end = ds.entry["ts"].iloc[-1] - pd.Timedelta(days=days)
    return Dataset(ds.entry[ds.entry["ts"] <= end], ds.path[ds.path["ts"] <= end],
                   ds.symbol + "_short")


def test_all_symbols_share_one_boundary(tmp_path):
    """A symbol ending later must not do research inside another's hold-out."""
    from deal_lab import Study
    a = _dataset(seed=1)
    b = _shift_end(_dataset(seed=2), 40)
    st = Study([a, b], workdir=tmp_path)
    with pytest.warns(UserWarning, match="common"):
        t = st.carve_holdout(months=1)
    assert t["research_end"].nunique() == 1
    boundary = pd.Timestamp(t["research_end"].iloc[0])
    assert boundary == b.entry["ts"].iloc[-1] - pd.DateOffset(months=1)
    for d in (a, b):
        r = st.holdout.research(d)
        assert r.entry["ts"].max() < boundary


def test_a_symbol_added_later_uses_the_existing_boundary(tmp_path):
    h = Holdout(tmp_path / "lock.json")
    first = h.carve(_dataset(seed=1), months=1)
    later = Holdout(tmp_path / "lock.json").carve(_shift_end(_dataset(seed=3), 5), months=6)
    assert later["research_end"] == first["research_end"]


def test_research_refuses_before_the_carve(tmp_path):
    with pytest.raises(HoldoutViolation, match="no hold-out carved"):
        Holdout(tmp_path / "lock.json").research(_dataset())


def test_revised_history_in_the_research_window_is_refused(tmp_path):
    ds = _dataset()
    h = Holdout(tmp_path / "lock.json")
    h.carve(ds, months=1)
    e = ds.entry.copy()
    e.loc[100, "close"] = e.loc[100, "low"]        # one revised bar, early on
    from deal_lab import DataError
    with pytest.raises(DataError, match="differs from the data it was carved on"):
        h.research(Dataset(e, ds.path, ds.symbol))


def test_appending_newer_bars_keeps_the_research_window_valid(tmp_path):
    full = _dataset(n_entry=4000)
    early = Dataset(full.entry.iloc[:3600], full.path[full.path["ts"] < full.entry["ts"].iloc[3600]],
                    "T")
    h = Holdout(tmp_path / "lock.json")
    h.carve(early, months=1)
    r_early = h.research(early)
    r_full = h.research(full)                      # newer data only lengthens the hold-out
    assert len(r_full.entry) == len(r_early.entry)


def test_confirmation_opens_once_and_reopening_is_recorded(tmp_path):
    ds = _dataset()
    h = Holdout(tmp_path / "lock.json")
    h.carve(ds, months=1)
    h.preregister({"k": 1.0, "H": 8})
    h.confirmation(ds)
    with pytest.raises(HoldoutViolation, match="already opened"):
        h.confirmation(ds)
    h2 = Holdout(tmp_path / "lock.json")           # the record is in the file
    with pytest.raises(HoldoutViolation):
        h2.confirmation(ds)
    h2.confirmation(ds, again=True)
    opened = Holdout(tmp_path / "lock.json")._d["symbols"]["T"]["confirmation_opened"]
    assert len(opened) == 2
