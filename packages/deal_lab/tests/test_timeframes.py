"""Entry frames other than h1 (audit 2026-10 finding 1).

1.0 assumed every entry bar lasted one hour, so on h4 the fill was taken
three hours BEFORE the bar closed while the features already used that bar's
full high, low and close. These tests pin the fill to the real close on every
timeframe, and the touch tables to the right width for long paths.
"""
from __future__ import annotations

import warnings

import numpy as np
import pandas as pd
import pytest

from deal_lab import Dataset
from deal_lab import labeller as L

from conftest import frames_from_path, random_walk


@pytest.mark.parametrize("bar_seconds", [900, 3600, 4 * 3600, 86400])
def test_fill_is_the_first_path_open_at_the_bar_close(bar_seconds):
    path_seconds = 300
    per = bar_seconds // path_seconds
    entry, path = frames_from_path(random_walk(per * 80, seed=1, per=per),
                                   bar_seconds, path_seconds)
    tab = L.build_tables(entry, path)
    assert tab.bar_seconds == bar_seconds
    t = 20
    close = entry["ts"].iloc[t] + pd.Timedelta(seconds=bar_seconds)
    np.testing.assert_array_equal(tab.close[t], int(close.timestamp()))
    j = int(np.searchsorted(path["ts"], close))
    assert path["ts"].iloc[j] == close                      # aligned by construction
    assert tab.fill[t] == path["open"].iloc[j]
    # the fill is the entry bar's close: nothing inside bar t is traded on
    assert tab.fill[t] == entry["close"].iloc[t]


def test_h4_fill_no_longer_trades_inside_the_bar():
    """The audit's reproduction: an h4 bar opening at 20:00 closes at 00:00,
    and 1.0 filled at 21:00."""
    entry, path = frames_from_path(random_walk(48 * 100, seed=2, per=48), 4 * 3600, 300,
                                   start="2024-01-01 20:00")
    tab = L.build_tables(entry, path)
    fill_time = path["ts"].iloc[int(np.searchsorted(path["ts"],
                                                    pd.to_datetime(tab.close[0], unit="s", utc=True)))]
    assert fill_time == pd.Timestamp("2024-01-02 00:00", tz="UTC")


def test_a_bar_never_closes_after_the_next_one_opens():
    ts = pd.to_datetime(["2024-01-01 00:00", "2024-01-01 01:00", "2024-01-01 01:30",
                         "2024-01-01 05:00"], utc=True)
    close = L.bar_close_times(ts, 3600)
    assert list(pd.to_datetime(close, unit="s", utc=True).strftime("%H:%M")) == \
        ["01:00", "01:30", "02:30", "06:00"]


def test_bar_length_is_the_mode_not_the_median():
    # 24/5 hourly bars: weekends make long gaps, the bar is still one hour
    ts = pd.date_range("2024-01-01", periods=24 * 30, freq="1h", tz="UTC")
    ts = ts[ts.day_of_week < 5]
    assert L.infer_bar_seconds(ts) == 3600


def test_long_paths_get_int32_tables_and_keep_late_touches():
    """d1 on m1 is 48 x 1440 = 69120 path bars per horizon: int16 would turn
    every touch after index 32767 into "never"."""
    per = 1440
    n_days = 60
    # flat for 30 days after each entry, then a jump: the first touch is late
    price = np.full(per * n_days, 100.0)
    price[per * 35:] = 103.0
    entry, path = frames_from_path(price, 86400, 60, wiggle=0.05, seed=3)
    tab = L.build_tables(entry, path)
    assert tab.t_up.dtype == np.int32 and tab.no_touch == np.iinfo(np.int32).max
    t = 2
    li = L.level_index(4.0)
    assert tab.valid[t]
    touch = int(tab.t_up[t, li])
    assert 32767 < touch < tab.no_touch, touch
    lab = L.label_cell(tab, 4.0, 48, path)
    assert lab["resolved"][t] and lab["y_up"][t] == 1


def test_short_paths_keep_int16_tables():
    entry, path = frames_from_path(random_walk(12 * 200, per=12), 3600, 300)
    assert L.build_tables(entry, path).t_up.dtype == np.int16


def test_tables_round_trip_with_their_bar_length(tmp_path):
    entry, path = frames_from_path(random_walk(48 * 80, per=48), 4 * 3600, 300)
    tab = L.build_tables(entry, path)
    tab.save(tmp_path / "t.npz")
    back = L.LabelTables.load(tmp_path / "t.npz")
    assert back.bar_seconds == 4 * 3600
    np.testing.assert_array_equal(back.close, tab.close)


def test_tables_saved_by_1_0_load_with_a_warning(tmp_path):
    entry, path = frames_from_path(random_walk(12 * 80, per=12), 3600, 300)
    tab = L.build_tables(entry, path)
    np.savez_compressed(tmp_path / "old.npz", ts=tab.ts, atr=tab.atr, fill=tab.fill,
                        t_up=tab.t_up, t_dn=tab.t_dn, px_at_H=tab.px_at_H,
                        valid=tab.valid)
    with pytest.warns(UserWarning, match="one-hour"):
        old = L.LabelTables.load(tmp_path / "old.npz")
    np.testing.assert_array_equal(old.close, tab.close)


def test_dataset_measures_the_bar_length_and_study_tables_use_it(tmp_path):
    from deal_lab import Study
    entry, path = frames_from_path(random_walk(48 * 400, seed=5, per=48), 4 * 3600, 300)
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        ds = Dataset(entry, path, "H4")
    assert ds.bar_seconds == 4 * 3600 and ds.sub_per_entry == 48
    st = Study([ds], workdir=tmp_path)
    st.carve_holdout(months=1)
    tab = st.tables(ds)[0]
    assert tab.bar_seconds == 4 * 3600
