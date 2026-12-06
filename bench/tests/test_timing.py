"""Independent timing / look-ahead tests for bench/lib/data.py, targets.py, walkforward.py (PROTOCOL.md sections 2-4).

Synthetic frames only (conftest.synthetic_daily) plus hand-built frames with known numbers. Never reads bench/data/.
"""
import numpy as np
import pandas as pd
import pytest

from bench.lib import data, targets, walkforward
from bench.tests.conftest import synthetic_daily


def _frame(opens, highs, lows, closes, start="2024-01-02"):
    n = len(closes)
    return pd.DataFrame({"date": pd.bdate_range(start, periods=n), "open": opens, "high": highs,
                         "low": lows, "close": closes, "volume": np.ones(n)})


# ---------------------------------------------------------------- targets: forward labels

@pytest.mark.parametrize("h", [1, 5, 20])
def test_fwd_logret_matches_direct(daily, h):
    r = targets.fwd_logret(daily, h).to_numpy()
    c = daily["close"].to_numpy()
    for i in [0, 1, 7, 100, len(c) - h - 1]:
        assert r[i] == pytest.approx(np.log(c[i + h] / c[i]), rel=1e-12)
    assert np.isnan(r[-h:]).all()
    assert np.isfinite(r[:-h]).all()


@pytest.mark.parametrize("h", [1, 5, 20])
def test_fwd_sign_matches_direct_and_nan_tail(daily, h):
    s = targets.fwd_sign(daily, h).to_numpy()
    c = daily["close"].to_numpy()
    for i in [0, 3, 50, len(c) - h - 1]:
        assert s[i] == float(np.log(c[i + h] / c[i]) > 0)
    assert np.isnan(s[-h:]).all()
    assert set(np.unique(s[:-h])) <= {0.0, 1.0}


def test_fwd_logret_hand_numbers():
    df = _frame([1.0] * 4, [1.0] * 4, [1.0] * 4, [100.0, 110.0, 99.0, 99.0])
    r = targets.fwd_logret(df, 2).to_numpy()
    assert r[0] == pytest.approx(np.log(99 / 100))
    assert r[1] == pytest.approx(np.log(99 / 110))
    assert np.isnan(r[2]) and np.isnan(r[3])
    s = targets.fwd_sign(df, 2).to_numpy()
    assert s[0] == 0.0 and s[1] == 0.0 and np.isnan(s[2:]).all()


# ---------------------------------------------------------------- targets: volatility

def test_parkinson_formula():
    df = _frame([100.0] * 3, [110.0, 101.0, 100.0], [100.0, 100.0, 100.0], [105.0] * 3)
    pv = targets.parkinson_var(df).to_numpy()
    assert pv[0] == pytest.approx(np.log(1.1) ** 2 / (4 * np.log(2)), rel=1e-14)
    assert pv[1] == pytest.approx(np.log(1.01) ** 2 / (4 * np.log(2)), rel=1e-14)
    assert pv[2] == 0.0  # high == low


@pytest.mark.parametrize("h", [5, 20])
def test_fwd_logvol_matches_direct(daily, h):
    lv = targets.fwd_logvol(daily, h).to_numpy()
    pv = targets.parkinson_var(daily).to_numpy()
    n = len(pv)
    for i in [0, 4, 99, n - h - 1]:
        expect = np.log(np.mean(pv[i + 1: i + h + 1]))
        assert lv[i] == pytest.approx(expect, rel=1e-9)
    assert np.isnan(lv[-h:]).all()
    assert np.isfinite(lv[: n - h]).all()


def test_fwd_logvol_excludes_current_session():
    # Row i's own range must not enter fwd_logvol[i]: only sessions i+1..i+h count.
    df = synthetic_daily(n=200, seed=5)
    h = 5
    base = targets.fwd_logvol(df, h).to_numpy()
    d2 = df.copy()
    d2.loc[50, "high"] = d2.loc[50, "low"] * 50.0   # huge range on row 50 only
    changed = targets.fwd_logvol(d2, h).to_numpy()
    assert changed[50] == pytest.approx(base[50])   # own bar excluded
    unaffected = np.r_[0:45, 50:len(df) - h]        # windows i+1..i+h not containing row 50
    np.testing.assert_allclose(changed[unaffected], base[unaffected], rtol=1e-12)
    affected = np.arange(45, 50)                    # windows that contain row 50
    assert np.all(changed[affected] != base[affected])


def test_fwd_logvol_truncation_past_rows_do_not_change_value():
    df = synthetic_daily(n=300, seed=6)
    h = 20
    base = targets.fwd_logvol(df, h).to_numpy()
    rng = np.random.default_rng(0)
    for i in rng.choice(np.arange(0, 280), size=25, replace=False):
        d2 = df.copy()
        d2.loc[: i, "high"] *= 1.7        # alter past and current bars only
        d2.loc[: i, "low"] *= 0.6
        out = targets.fwd_logvol(d2, h).to_numpy()
        # tolerance 1e-8: fwd_logvol uses a cumulative-sum difference, which carries ~1e-11 float cancellation
        # when the prefix sums change; this is rounding, not a causal leak (a leak would be O(1e-1) or larger)
        assert out[i] == pytest.approx(base[i], abs=1e-8), f"row {i} read past/own bars"


# ---------------------------------------------------------------- trade returns

def test_trade_returns_next_open_hand_numbers():
    df = _frame([100.0, 101.0, 103.0, 102.0], [200.0] * 4, [1.0] * 4, [100.0, 100.0, 100.0, 100.0])
    tr = targets.trade_returns(df, "next_open").to_numpy()
    assert tr[0] == pytest.approx(np.log(103.0 / 101.0))   # open[2]/open[1]
    assert tr[1] == pytest.approx(np.log(102.0 / 103.0))
    assert np.isnan(tr[2]) and np.isnan(tr[3])


def test_trade_returns_next_close_hand_numbers():
    df = _frame([1.0] * 4, [2.0] * 4, [0.5] * 4, [100.0, 105.0, 110.0, 99.0])
    tr = targets.trade_returns(df, "next_close").to_numpy()
    assert tr[0] == pytest.approx(np.log(110.0 / 105.0))
    assert tr[1] == pytest.approx(np.log(99.0 / 110.0))
    assert np.isnan(tr[2:]).all()


def test_trade_returns_causal_and_fill_at_open_t_plus_1(daily):
    tr = targets.trade_returns(daily, "next_open").to_numpy()
    o = daily["open"].to_numpy()
    i = 300
    assert tr[i] == pytest.approx(np.log(o[i + 2] / o[i + 1]), rel=1e-12)
    # changing bars <= i must not change the return earned on i+1 .. i+2
    d2 = daily.copy()
    d2.loc[: i, ["open", "high", "low", "close"]] *= 3.0
    assert targets.trade_returns(d2, "next_open").to_numpy()[i] == pytest.approx(tr[i], rel=1e-12)


# ---------------------------------------------------------------- strategy P&L

def test_strategy_pnl_turnover_enter_hold_flip_exit():
    # flat -> enter long -> hold -> flip to short -> exit to flat; 2 bp per side
    pos = np.array([0.0, 1.0, 1.0, -1.0, -1.0, 0.0])
    tr = np.full(6, 0.01)
    pnl = targets.strategy_pnl(pos, tr, cost_bp=2.0).to_numpy()
    c = 2e-4
    expect = [0.0,
              0.01 - 1 * c,        # enter: one side
              0.01,                # hold: no cost
              -0.01 - 2 * c,       # flip +1 -> -1: two sides
              -0.01,               # hold short
              -1 * c]              # exit: one side
    np.testing.assert_allclose(pnl, expect, atol=1e-12)
    assert np.isclose(-np.sum(np.array(expect)) + np.sum(pos * tr), 4 * c)   # total cost = 4 sides


def test_strategy_pnl_default_cost_and_nan_handling():
    pos = pd.Series([1.0, 1.0])
    tr = pd.Series([0.0, np.nan], index=[10, 11])
    pnl = targets.strategy_pnl(pos, tr)
    assert pnl.index.tolist() == [10, 11]
    assert pnl.iloc[0] == pytest.approx(-2e-4)  # default 2 bp, entry only
    assert np.isnan(pnl.iloc[1])
    pnl_nan_pos = targets.strategy_pnl(np.array([np.nan, 1.0]), np.array([0.0, 0.0]), cost_bp=0)
    assert pnl_nan_pos.iloc[0] == 0.0 and pnl_nan_pos.iloc[1] == 0.0


# ---------------------------------------------------------------- weekly bars

def test_weekly_thursday_holiday_week_ends_thursday():
    # Good Friday 2025-04-18 is a NYSE holiday: the week ends on Thursday 2025-04-17.
    dates = [d for d in pd.bdate_range("2025-04-07", "2025-04-25") if d != pd.Timestamp("2025-04-18")]
    n = len(dates)
    df = pd.DataFrame({"date": dates, "open": np.arange(1, n + 1, dtype=float),
                       "high": np.arange(1, n + 1, dtype=float) + 1, "low": np.arange(1, n + 1, dtype=float) - 0.5,
                       "close": np.arange(1, n + 1, dtype=float) + 0.25, "volume": np.ones(n)})
    wk = data.weekly(df)
    ends = wk["week_end"].tolist()
    assert pd.Timestamp("2025-04-17") in ends
    assert pd.Timestamp("2025-04-11") in ends and pd.Timestamp("2025-04-25") in ends
    row = wk[wk["week_end"] == pd.Timestamp("2025-04-17")].iloc[0]
    assert row["n_days"] == 4
    # Monday 2025-04-14 .. Thursday 2025-04-17 => indices 5..8 in df (Apr 7,8,9,10,11,14,15,16,17)
    sub = df[(df["date"] >= "2025-04-14") & (df["date"] <= "2025-04-17")]
    assert row["open"] == sub["open"].iloc[0]
    assert row["close"] == sub["close"].iloc[-1]
    assert row["high"] == sub["high"].max() and row["low"] == sub["low"].min()
    assert row["volume"] == sub["volume"].sum()


def test_weekly_ohlc_aggregation_and_week_end_is_last_session(daily):
    wk = data.weekly(daily)
    d = daily.copy()
    d["wk"] = d["date"].dt.to_period("W-FRI")
    for _, r in wk.iterrows():
        g = d[d["date"] == r["week_end"]]
        assert len(g) == 1, "week_end must be an actual session"
        assert r["close"] == g["close"].iloc[0]
        ws = d[d["wk"] == d.loc[g.index[0], "wk"]]
        assert ws["date"].max() == r["week_end"]
        assert r["open"] == ws["open"].iloc[0]
        assert r["high"] == ws["high"].max() and r["low"] == ws["low"].min()
        assert r["n_days"] == len(ws)
        assert r["week_end"].weekday() in (3, 4)   # Friday, or Thursday when Friday is a holiday
    assert wk["week_end"].is_monotonic_increasing and wk["week_end"].is_unique


# ---------------------------------------------------------------- weekly_asof

def test_weekly_asof_wednesday_gives_previous_week_and_friday_gives_same():
    dates = list(pd.bdate_range("2025-04-07", "2025-04-25"))
    dates = [d for d in dates if d != pd.Timestamp("2025-04-18")]
    n = len(dates)
    df = pd.DataFrame({"date": dates, "open": np.ones(n), "high": np.ones(n), "low": np.ones(n),
                       "close": np.arange(1, n + 1, dtype=float), "volume": np.ones(n)})
    wk = data.weekly(df)
    asof = data.weekly_asof(df, wk, cols=["close"])
    d = pd.DatetimeIndex(df["date"])
    wed = np.flatnonzero(d == pd.Timestamp("2025-04-09"))[0]
    fri = np.flatnonzero(d == pd.Timestamp("2025-04-11"))[0]
    thu_hol = np.flatnonzero(d == pd.Timestamp("2025-04-17"))[0]
    # Wednesday 2025-04-09 sees the PREVIOUS completed week (ending Fri 2025-04-04), not the open week ending 04-11.
    # The frame starts Mon 2025-04-07, so the first completed week is the one ending 2025-04-11; no earlier week exists.
    # Use an earlier-starting frame to test the previous-week case explicitly.
    assert np.isnan(asof["w_close"].iloc[wed])
    dates2 = [x for x in pd.bdate_range("2025-03-31", "2025-04-11")]
    df2 = pd.DataFrame({"date": dates2, "open": np.ones(len(dates2)), "high": np.ones(len(dates2)),
                        "low": np.ones(len(dates2)), "close": np.arange(1, len(dates2) + 1, dtype=float),
                        "volume": np.ones(len(dates2))})
    wk2 = data.weekly(df2)
    a2 = data.weekly_asof(df2, wk2, cols=["close"])
    wed2 = np.flatnonzero(pd.DatetimeIndex(df2["date"]) == pd.Timestamp("2025-04-09"))[0]
    assert a2["w_close"].iloc[wed2] == wk2.loc[wk2["week_end"] == pd.Timestamp("2025-04-04"), "close"].iloc[0]
    assert a2["w_close"].iloc[wed2] != wk2.loc[wk2["week_end"] == pd.Timestamp("2025-04-11"), "close"].iloc[0]
    # On the week's last session (Friday) the week itself is complete
    assert asof["w_close"].iloc[fri] == wk.loc[wk["week_end"] == pd.Timestamp("2025-04-11"), "close"].iloc[0]
    # Thursday holiday week is complete on its last session 2025-04-17
    assert asof["w_close"].iloc[thu_hol] == wk.loc[wk["week_end"] == pd.Timestamp("2025-04-17"), "close"].iloc[0]


def test_weekly_asof_never_uses_week_ending_after_row_date(daily):
    wk = data.weekly(daily)
    wk = wk.assign(k=np.arange(len(wk), dtype=float))
    asof = data.weekly_asof(daily, wk, cols=["k"])["w_k"].to_numpy()
    dates = daily["date"].to_numpy()
    week_end = wk["week_end"].to_numpy()
    for i in range(len(daily)):
        k = asof[i]
        if np.isnan(k):
            # no completed week yet: the first week must end after this row
            assert week_end[0] > dates[i]
            continue
        k = int(k)
        assert week_end[k] <= dates[i], f"row {i} uses a week ending after its date"
        if k + 1 < len(wk):
            assert week_end[k + 1] > dates[i], f"row {i} skipped a completed week"


def test_weekly_asof_nan_before_first_week_end(daily):
    wk = data.weekly(daily)
    asof = data.weekly_asof(daily, wk)
    first_end = wk["week_end"].iloc[0]
    before = daily["date"] < first_end
    assert before.any()
    assert asof.loc[before, "w_close"].isna().all()
    assert asof.loc[~before, "w_close"].notna().all()


# ---------------------------------------------------------------- feature_lab frame

@pytest.mark.parametrize("date,utc_hour", [("2024-01-16", 21), ("2024-07-16", 20)])
def test_to_feature_lab_frame_is_16_new_york(date, utc_hour):
    df = _frame([1.0], [2.0], [0.5], [1.5], start=date)
    out = data.to_feature_lab_frame(df, "SPY")
    ts = out["ts"]
    assert str(ts.dt.tz) == "UTC"
    assert ts.iloc[0] == pd.Timestamp(f"{date} {utc_hour:02d}:00", tz="UTC")
    assert ts.dt.tz_convert("America/New_York").dt.hour.iloc[0] == 16
    assert out["symbol"].iloc[0] == "SPY"
    assert list(out.columns) == ["ts", "open", "high", "low", "close", "volume", "symbol"]


def test_to_feature_lab_frame_rejects_tz_aware_input():
    df = _frame([1.0], [2.0], [0.5], [1.5])
    df["date"] = df["date"].dt.tz_localize("UTC")
    with pytest.raises(ValueError):
        data.to_feature_lab_frame(df, "SPY")


# ---------------------------------------------------------------- walk-forward splits

@pytest.mark.parametrize("max_h,embargo", [(20, 20), (5, 20), (1, 0)])
def test_yearly_splits_gap_and_calendar_years(max_h, embargo):
    df = synthetic_daily(n=5200, seed=7)   # about 2000-2020
    dates = pd.DatetimeIndex(df["date"])
    years = dates.year.to_numpy()
    splits = walkforward.yearly_splits(dates, first_test_year=2001, embargo=embargo, max_h=max_h)
    assert splits, "expected at least one split"
    prev_len = -1
    for y, tr, te in splits:
        assert np.array_equal(te, np.flatnonzero(years == y)), "test must be exactly the calendar year"
        assert np.array_equal(tr, np.arange(0, len(tr))), "train must start at row 0"
        assert len(tr) > prev_len, "train window must expand"
        prev_len = len(tr)
        assert tr.max() + max_h + embargo < te.min()
        # exact boundary: the last allowed training row is one step before the gap
        assert tr.max() == te.min() - 1 - embargo - max_h
        assert np.all(years[tr] < y), "no training row from the test year or later"


def test_yearly_splits_skips_years_without_enough_history():
    df = synthetic_daily(n=5200, seed=8)
    dates = pd.DatetimeIndex(df["date"])
    splits = walkforward.yearly_splits(dates, first_test_year=2000, embargo=20, max_h=20)
    years_out = [y for y, _, _ in splits]
    assert 2000 not in years_out            # 2000 starts at row 0: no training history
    assert years_out[0] == 2001
    assert years_out == sorted(years_out)
    last_year = int(pd.DatetimeIndex(df["date"]).year.max())   # 2019 for this synthetic frame
    assert years_out == list(range(2001, last_year + 1))       # every later year present


def test_yearly_splits_boundary_year_kept_exactly_when_history_suffices():
    # First test year starts at row 41 (= 20 + 20 + 1): exactly one training row (row 0) satisfies the gap.
    d41 = list(pd.bdate_range("2000-01-03", periods=41))
    assert all(x.year == 2000 for x in d41)
    dates = pd.DatetimeIndex(d41 + list(pd.bdate_range("2001-01-02", periods=30)))
    splits = walkforward.yearly_splits(dates, first_test_year=2000, embargo=20, max_h=20)
    assert [y for y, _, _ in splits] == [2001]
    _, tr, te = splits[0]
    assert list(tr) == [0] and te[0] == 41
    # one row earlier (2001 starts at row 40): no training row can satisfy the gap, 2001 must be skipped
    d40 = list(pd.bdate_range("2000-01-03", periods=40))
    dates2 = pd.DatetimeIndex(d40 + list(pd.bdate_range("2001-01-02", periods=30)))
    assert all(y != 2001 for y, _, _ in walkforward.yearly_splits(dates2, 2000, 20, 20))
