"""The timestamp contract (audit 2026-10 finding 10) and data hygiene.

1.0 silently read naive timestamps as UTC, never said whether ts was the bar
open or close, and let NaN prices through into the cumulative max/min.
"""
from __future__ import annotations

import warnings

import numpy as np
import pandas as pd
import pytest

from deal_lab import DataError, Dataset, DataWarning
from deal_lab.data import validate

from conftest import frames_from_path, random_walk


def _naive(df):
    out = df.copy()
    out["ts"] = out["ts"].dt.tz_localize(None)
    return out


def test_naive_timestamps_are_refused_without_a_zone():
    e, p = frames_from_path(random_walk(12 * 100, per=12), 3600, 300)
    with pytest.raises(DataError, match="no timezone"):
        Dataset(_naive(e), _naive(p), "X")


def test_naive_strings_are_refused_too():
    e, p = frames_from_path(random_walk(12 * 100, per=12), 3600, 300)
    e2, p2 = _naive(e), _naive(p)
    e2["ts"] = e2["ts"].astype(str)
    p2["ts"] = p2["ts"].astype(str)
    with pytest.raises(DataError, match="no timezone"):
        Dataset(e2, p2, "X")


def test_a_named_zone_is_converted_to_utc():
    e, p = frames_from_path(random_walk(12 * 100, per=12), 3600, 300,
                            start="2024-07-01 03:00")
    ds = Dataset(_naive(e), _naive(p), "X", tz="Europe/Moscow")   # UTC+3, no DST
    assert ds.entry["ts"].iloc[0] == pd.Timestamp("2024-07-01 00:00", tz="UTC")
    assert str(ds.entry["ts"].dt.tz) == "UTC"


def test_aware_non_utc_is_converted_so_hour_features_mean_utc():
    e, p = frames_from_path(random_walk(12 * 100, per=12), 3600, 300)
    e["ts"] = e["ts"].dt.tz_convert("Asia/Tokyo")
    p["ts"] = p["ts"].dt.tz_convert("Asia/Tokyo")
    ds = Dataset(e, p, "X")
    assert str(ds.entry["ts"].dt.tz) == "UTC"
    assert ds.entry["ts"].iloc[0] == pd.Timestamp("2024-01-01", tz="UTC")


def test_strings_with_mixed_offsets_parse_into_utc():
    df = pd.DataFrame({"ts": ["2024-03-30 23:00:00+02:00", "2024-03-31 05:00:00+03:00"],
                       "open": [1.0, 1.0], "high": [1.0, 1.0], "low": [1.0, 1.0],
                       "close": [1.0, 1.0]})
    out = validate(df, "x")
    assert list(out["ts"]) == [pd.Timestamp("2024-03-30 21:00", tz="UTC"),
                               pd.Timestamp("2024-03-31 02:00", tz="UTC")]


@pytest.mark.parametrize("scale", [1, 1000, 10 ** 9])
def test_epoch_numbers_are_utc_in_any_unit(scale):
    sec = np.array([1704067200, 1704070800], dtype=np.int64)       # 2024-01-01 00:00, 01:00
    df = pd.DataFrame({"ts": sec * scale, "open": [1.0, 1.0], "high": [1.0, 1.0],
                       "low": [1.0, 1.0], "close": [1.0, 1.0]})
    out = validate(df, "x")
    assert out["ts"].iloc[1] == pd.Timestamp("2024-01-01 01:00", tz="UTC")


def test_close_stamped_frames_are_shifted_to_open_stamps():
    e, p = frames_from_path(random_walk(12 * 100, per=12), 3600, 300)
    ec, pc = e.copy(), p.copy()
    ec["ts"] += pd.Timedelta(hours=1)
    pc["ts"] += pd.Timedelta(minutes=5)
    a = Dataset(e, p, "X")
    b = Dataset(ec, pc, "X", stamp="close")
    pd.testing.assert_frame_equal(a.entry, b.entry)
    pd.testing.assert_frame_equal(a.path, b.path)


def test_mixed_stamping_is_detected_and_can_be_declared():
    """Entry stamped at open, path at close: the labeller would see one path
    bar of the future. The alignment check must catch it."""
    e, p = frames_from_path(random_walk(12 * 400, seed=2, per=12), 3600, 300, wiggle=0.02)
    pc = p.copy()
    pc["ts"] += pd.Timedelta(minutes=5)
    with pytest.warns(DataWarning, match="stamped at bar close"):
        Dataset(e, pc, "X")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        ds = Dataset(e, pc, "X", stamp=("open", "close"))
    assert ds.alignment()["best_shift"] == 0
    assert ds.alignment()["match_rate"][0] == 1.0


def test_wrong_bar_length_is_reported():
    e, p = frames_from_path(random_walk(48 * 100, seed=4, per=48), 4 * 3600, 300, wiggle=0.02)
    with pytest.warns(DataWarning, match="reproduced"):
        Dataset(e, p, "X", entry_bar_seconds=3600)


def test_missing_prices_become_gaps_with_a_warning():
    e, p = frames_from_path(random_walk(12 * 100, per=12), 3600, 300)
    p.loc[[10, 11, 500], "close"] = np.nan
    with pytest.warns(DataWarning, match="3 bars with missing"):
        ds = Dataset(e, p, "X", check_alignment=False)
    assert len(ds.path) == len(p) - 3
    assert np.isfinite(ds.path[["open", "high", "low", "close"]].to_numpy()).all()


def test_hash_ignores_the_stored_time_resolution():
    e, p = frames_from_path(random_walk(12 * 100, per=12), 3600, 300)
    a = Dataset(e, p, "X")
    e2, p2 = e.copy(), p.copy()
    e2["ts"] = e2["ts"].astype("datetime64[ms, UTC]")
    p2["ts"] = p2["ts"].astype("datetime64[s, UTC]")
    b = Dataset(e2, p2, "X")
    assert a.meta["entry_sha"] == b.meta["entry_sha"]
    assert a.meta["path_sha"] == b.meta["path_sha"]


def test_local_time_across_a_dst_fall_back_keeps_the_repeated_hour():
    """MT5 exports are local server time; on the fall-back night 03:00 occurs
    twice. Both bars must survive and land an hour apart in UTC."""
    ts = ["2024-10-27 01:00", "2024-10-27 02:00", "2024-10-27 03:00",
          "2024-10-27 03:00", "2024-10-27 04:00"]
    df = pd.DataFrame({"ts": ts, "open": 1.0, "high": 1.0, "low": 1.0, "close": 1.0})
    out = validate(df, "x", tz="Europe/Athens")
    assert len(out) == 5
    assert (out["ts"].diff().dropna() == pd.Timedelta(hours=1)).all()
