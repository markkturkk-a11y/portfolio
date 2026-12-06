from datetime import datetime, timezone
from types import SimpleNamespace

import pandas as pd

import data_collector


def test_csv_path_uses_data_dir_and_symbol():
    path = data_collector.csv_path("EURUSD")
    assert path.name == "EURUSD_M1.csv"
    assert path.parent == data_collector.DATA_DIR


def test_last_saved_time_returns_none_when_file_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(data_collector, "DATA_DIR", tmp_path)
    assert data_collector.last_saved_time("EURUSD") is None


def test_last_saved_time_reads_last_row(tmp_path, monkeypatch):
    monkeypatch.setattr(data_collector, "DATA_DIR", tmp_path)
    df = pd.DataFrame([
        {"time": pd.Timestamp("2026-07-20 10:00:00", tz="UTC"), "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "volume": 100, "spread": 1, "real_volume": 0},
        {"time": pd.Timestamp("2026-07-20 10:01:00", tz="UTC"), "open": 1.05, "high": 1.15, "low": 0.95, "close": 1.10, "volume": 110, "spread": 1, "real_volume": 0},
    ])
    df.to_csv(data_collector.csv_path("EURUSD"), index=False)

    result = data_collector.last_saved_time("EURUSD")

    assert result == datetime(2026, 7, 20, 10, 1, 0, tzinfo=timezone.utc)


def test_last_saved_time_empty_file_returns_none(tmp_path, monkeypatch):
    monkeypatch.setattr(data_collector, "DATA_DIR", tmp_path)
    pd.DataFrame(columns=data_collector.CSV_COLUMNS).to_csv(data_collector.csv_path("EURUSD"), index=False)
    assert data_collector.last_saved_time("EURUSD") is None


def _bar(time_str, **overrides):
    row = {"time": pd.Timestamp(time_str, tz="UTC"), "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "volume": 100, "spread": 1, "real_volume": 0}
    row.update(overrides)
    return row


def test_filter_closed_new_bars_excludes_still_forming_bar():
    now = datetime(2026, 7, 20, 10, 5, 30, tzinfo=timezone.utc)
    df = pd.DataFrame([
        _bar("2026-07-20 10:03:00"),  # closed: 10:04:00 <= now
        _bar("2026-07-20 10:05:00"),  # still forming: 10:06:00 > now
    ])

    result = data_collector.filter_closed_new_bars(df, now, last_saved=None)

    assert list(result["time"]) == [pd.Timestamp("2026-07-20 10:03:00", tz="UTC")]


def test_filter_closed_new_bars_excludes_already_saved():
    now = datetime(2026, 7, 20, 10, 10, 0, tzinfo=timezone.utc)
    last_saved = datetime(2026, 7, 20, 10, 3, 0, tzinfo=timezone.utc)
    df = pd.DataFrame([
        _bar("2026-07-20 10:02:00"),  # already saved
        _bar("2026-07-20 10:03:00"),  # already saved (== last_saved)
        _bar("2026-07-20 10:04:00"),  # new and closed
    ])

    result = data_collector.filter_closed_new_bars(df, now, last_saved)

    assert list(result["time"]) == [pd.Timestamp("2026-07-20 10:04:00", tz="UTC")]


def test_filter_closed_new_bars_no_last_saved_keeps_all_closed():
    now = datetime(2026, 7, 20, 10, 10, 0, tzinfo=timezone.utc)
    df = pd.DataFrame([_bar("2026-07-20 10:02:00"), _bar("2026-07-20 10:03:00")])

    result = data_collector.filter_closed_new_bars(df, now, last_saved=None)

    assert len(result) == 2


def test_filter_closed_new_bars_empty_input():
    now = datetime(2026, 7, 20, 10, 10, 0, tzinfo=timezone.utc)
    df = pd.DataFrame(columns=data_collector.CSV_COLUMNS)
    result = data_collector.filter_closed_new_bars(df, now, last_saved=None)
    assert len(result) == 0


def test_rates_to_df_converts_and_renames():
    rates = [
        {"time": int(datetime(2026, 7, 20, 10, 0, tzinfo=timezone.utc).timestamp()), "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "tick_volume": 100, "spread": 1, "real_volume": 0},
    ]
    df = data_collector.rates_to_df(rates)

    assert list(df.columns) == data_collector.CSV_COLUMNS
    assert df["time"].iloc[0] == pd.Timestamp("2026-07-20 10:00:00", tz="UTC")
    assert df["volume"].iloc[0] == 100


def test_rates_to_df_none_returns_empty_with_columns():
    df = data_collector.rates_to_df(None)
    assert len(df) == 0
    assert list(df.columns) == data_collector.CSV_COLUMNS


def test_rates_to_df_empty_list_returns_empty_with_columns():
    df = data_collector.rates_to_df([])
    assert len(df) == 0
    assert list(df.columns) == data_collector.CSV_COLUMNS


def test_fetch_backfill_stops_after_two_empty_chunks_and_concatenates(monkeypatch):
    now = datetime(2026, 7, 20, 12, 0, 0, tzinfo=timezone.utc)
    call_log = []

    def fake_copy_rates_range(symbol, timeframe, start, end):
        call_log.append((start, end))
        if len(call_log) == 1:
            return [
                {"time": int(datetime(2026, 7, 10, 9, 0, tzinfo=timezone.utc).timestamp()), "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "tick_volume": 100, "spread": 1, "real_volume": 0},
                {"time": int(datetime(2026, 7, 10, 9, 1, tzinfo=timezone.utc).timestamp()), "open": 1.05, "high": 1.15, "low": 0.95, "close": 1.10, "tick_volume": 90, "spread": 1, "real_volume": 0},
            ]
        return []

    fake_mt5 = SimpleNamespace(copy_rates_range=fake_copy_rates_range, TIMEFRAME_M1=1)
    monkeypatch.setattr(data_collector, "mt5", fake_mt5)

    df = data_collector.fetch_backfill("EURUSD", now=now)

    assert len(call_log) == 3  # 1 chunk with data, then 2 consecutive empty chunks to trigger the stop
    assert len(df) == 2
    assert list(df["time"]) == [
        pd.Timestamp("2026-07-10 09:00:00", tz="UTC"),
        pd.Timestamp("2026-07-10 09:01:00", tz="UTC"),
    ]


def test_fetch_backfill_dedupes_and_sorts(monkeypatch):
    now = datetime(2026, 7, 20, 12, 0, 0, tzinfo=timezone.utc)
    call_log = []

    def fake_copy_rates_range(symbol, timeframe, start, end):
        call_log.append((start, end))
        if len(call_log) == 1:
            return [
                {"time": int(datetime(2026, 7, 15, 9, 1, tzinfo=timezone.utc).timestamp()), "open": 2.0, "high": 2.1, "low": 1.9, "close": 2.05, "tick_volume": 50, "spread": 1, "real_volume": 0},
                {"time": int(datetime(2026, 7, 15, 9, 0, tzinfo=timezone.utc).timestamp()), "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "tick_volume": 100, "spread": 1, "real_volume": 0},
            ]
        if len(call_log) == 2:
            return [
                {"time": int(datetime(2026, 7, 15, 9, 0, tzinfo=timezone.utc).timestamp()), "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "tick_volume": 100, "spread": 1, "real_volume": 0},
            ]
        return []

    fake_mt5 = SimpleNamespace(copy_rates_range=fake_copy_rates_range, TIMEFRAME_M1=1)
    monkeypatch.setattr(data_collector, "mt5", fake_mt5)

    df = data_collector.fetch_backfill("EURUSD", now=now)

    assert len(df) == 2  # the duplicate 09:00 bar (present in both chunk 1 and chunk 2) collapses to one
    assert list(df["time"]) == [
        pd.Timestamp("2026-07-15 09:00:00", tz="UTC"),
        pd.Timestamp("2026-07-15 09:01:00", tz="UTC"),
    ]


def test_fetch_backfill_empty_chunk_streak_resets_on_data(monkeypatch):
    now = datetime(2026, 7, 20, 12, 0, 0, tzinfo=timezone.utc)
    call_log = []

    def fake_copy_rates_range(symbol, timeframe, start, end):
        call_log.append((start, end))
        call_number = len(call_log)
        if call_number == 1:  # Most recent chunk: has data
            return [
                {"time": int(datetime(2026, 7, 16, 9, 0, tzinfo=timezone.utc).timestamp()), "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "tick_volume": 100, "spread": 1, "real_volume": 0},
                {"time": int(datetime(2026, 7, 16, 9, 1, tzinfo=timezone.utc).timestamp()), "open": 1.05, "high": 1.15, "low": 0.95, "close": 1.10, "tick_volume": 90, "spread": 1, "real_volume": 0},
            ]
        elif call_number == 2:  # Empty (empty_streak = 1)
            return []
        elif call_number == 3:  # Has data (empty_streak resets to 0)
            return [
                {"time": int(datetime(2026, 7, 10, 10, 0, tzinfo=timezone.utc).timestamp()), "open": 2.0, "high": 2.1, "low": 1.9, "close": 2.05, "tick_volume": 110, "spread": 1, "real_volume": 0},
                {"time": int(datetime(2026, 7, 10, 10, 1, tzinfo=timezone.utc).timestamp()), "open": 2.05, "high": 2.15, "low": 1.95, "close": 2.10, "tick_volume": 100, "spread": 1, "real_volume": 0},
            ]
        elif call_number == 4:  # Empty (empty_streak = 1)
            return []
        elif call_number == 5:  # Empty (empty_streak = 2, stops after this)
            return []
        return []

    fake_mt5 = SimpleNamespace(copy_rates_range=fake_copy_rates_range, TIMEFRAME_M1=1)
    monkeypatch.setattr(data_collector, "mt5", fake_mt5)

    df = data_collector.fetch_backfill("EURUSD", now=now)

    assert len(call_log) == 5  # Proves it continued past the single empty chunk at call 2
    assert len(df) == 4  # 2 bars from chunk 1 + 2 bars from chunk 3
    assert set(df["time"]) == {
        pd.Timestamp("2026-07-16 09:00:00", tz="UTC"),
        pd.Timestamp("2026-07-16 09:01:00", tz="UTC"),
        pd.Timestamp("2026-07-10 10:00:00", tz="UTC"),
        pd.Timestamp("2026-07-10 10:01:00", tz="UTC"),
    }


def test_save_initial_writes_full_csv(tmp_path, monkeypatch):
    monkeypatch.setattr(data_collector, "DATA_DIR", tmp_path)
    df = pd.DataFrame([_bar("2026-07-20 10:00:00")])

    data_collector.save_initial("EURUSD", df)

    saved = pd.read_csv(data_collector.csv_path("EURUSD"))
    assert len(saved) == 1


def test_backfill_if_needed_skips_when_csv_already_exists(tmp_path, monkeypatch):
    monkeypatch.setattr(data_collector, "DATA_DIR", tmp_path)
    monkeypatch.setattr(data_collector, "_last_saved_cache", {})
    path = data_collector.csv_path("EURUSD")
    path.parent.mkdir(exist_ok=True)
    pd.DataFrame([_bar("2026-07-20 10:00:00")]).to_csv(path, index=False)

    called = {"fetch": False}
    monkeypatch.setattr(data_collector, "fetch_backfill", lambda symbol, now=None: called.update(fetch=True))

    data_collector.backfill_if_needed("EURUSD")

    assert called["fetch"] is False


def test_backfill_if_needed_fetches_and_saves_when_missing(tmp_path, monkeypatch):
    monkeypatch.setattr(data_collector, "DATA_DIR", tmp_path)
    monkeypatch.setattr(data_collector, "_last_saved_cache", {})
    fake_df = pd.DataFrame([_bar("2026-07-20 10:00:00")])
    monkeypatch.setattr(data_collector, "fetch_backfill", lambda symbol, now=None: fake_df)

    data_collector.backfill_if_needed("EURUSD")

    assert data_collector.csv_path("EURUSD").exists()
    saved = pd.read_csv(data_collector.csv_path("EURUSD"))
    assert len(saved) == 1


def test_append_new_bars_appends_without_rewriting_existing(tmp_path, monkeypatch):
    monkeypatch.setattr(data_collector, "DATA_DIR", tmp_path)
    path = data_collector.csv_path("EURUSD")
    path.parent.mkdir(exist_ok=True)
    pd.DataFrame([_bar("2026-07-20 10:00:00")]).to_csv(path, index=False)

    new_bars = pd.DataFrame([_bar("2026-07-20 10:01:00")])
    data_collector.append_new_bars("EURUSD", new_bars)

    saved = pd.read_csv(path)
    assert len(saved) == 2
    assert saved["time"].iloc[-1] == "2026-07-20 10:01:00+00:00"


def test_append_new_bars_noop_when_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(data_collector, "DATA_DIR", tmp_path)
    path = data_collector.csv_path("EURUSD")
    path.parent.mkdir(exist_ok=True)
    pd.DataFrame([_bar("2026-07-20 10:00:00")]).to_csv(path, index=False)

    empty = pd.DataFrame(columns=data_collector.CSV_COLUMNS)
    data_collector.append_new_bars("EURUSD", empty)

    saved = pd.read_csv(path)
    assert len(saved) == 1


def test_catch_up_appends_only_new_closed_bars(tmp_path, monkeypatch):
    monkeypatch.setattr(data_collector, "DATA_DIR", tmp_path)
    monkeypatch.setattr(data_collector, "_last_saved_cache", {})
    path = data_collector.csv_path("EURUSD")
    path.parent.mkdir(exist_ok=True)
    pd.DataFrame([_bar("2026-07-20 10:00:00")]).to_csv(path, index=False)

    now = datetime(2026, 7, 20, 10, 2, 30, tzinfo=timezone.utc)
    rates = [
        {"time": int(datetime(2026, 7, 20, 10, 0, tzinfo=timezone.utc).timestamp()), "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "tick_volume": 100, "spread": 1, "real_volume": 0},   # already saved
        {"time": int(datetime(2026, 7, 20, 10, 1, tzinfo=timezone.utc).timestamp()), "open": 1.05, "high": 1.15, "low": 0.95, "close": 1.10, "tick_volume": 90, "spread": 1, "real_volume": 0},  # new, closed
        {"time": int(datetime(2026, 7, 20, 10, 2, tzinfo=timezone.utc).timestamp()), "open": 1.10, "high": 1.2, "low": 1.0, "close": 1.15, "tick_volume": 80, "spread": 1, "real_volume": 0},   # new, still forming (closes 10:03:00 > now)
    ]
    fake_mt5 = SimpleNamespace(copy_rates_from_pos=lambda symbol, timeframe, start_pos, count: rates, TIMEFRAME_M1=1)
    monkeypatch.setattr(data_collector, "mt5", fake_mt5)

    data_collector.catch_up("EURUSD", now=now)

    saved = pd.read_csv(path)
    assert len(saved) == 2
    assert saved["time"].iloc[-1] == "2026-07-20 10:01:00+00:00"


def test_catch_up_no_new_bars_is_a_noop(tmp_path, monkeypatch):
    monkeypatch.setattr(data_collector, "DATA_DIR", tmp_path)
    monkeypatch.setattr(data_collector, "_last_saved_cache", {})
    path = data_collector.csv_path("EURUSD")
    path.parent.mkdir(exist_ok=True)
    pd.DataFrame([_bar("2026-07-20 10:00:00")]).to_csv(path, index=False)

    now = datetime(2026, 7, 20, 10, 0, 30, tzinfo=timezone.utc)
    rates = [
        {"time": int(datetime(2026, 7, 20, 10, 0, tzinfo=timezone.utc).timestamp()), "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "tick_volume": 100, "spread": 1, "real_volume": 0},
    ]
    fake_mt5 = SimpleNamespace(copy_rates_from_pos=lambda symbol, timeframe, start_pos, count: rates, TIMEFRAME_M1=1)
    monkeypatch.setattr(data_collector, "mt5", fake_mt5)

    data_collector.catch_up("EURUSD", now=now)

    saved = pd.read_csv(path)
    assert len(saved) == 1


def test_server_now_reads_from_symbol_tick(monkeypatch):
    tick_time = int(datetime(2026, 7, 20, 15, 30, 0, tzinfo=timezone.utc).timestamp())
    fake_tick = SimpleNamespace(time=tick_time)
    fake_mt5 = SimpleNamespace(symbol_info_tick=lambda symbol: fake_tick)
    monkeypatch.setattr(data_collector, "mt5", fake_mt5)

    result = data_collector.server_now("EURUSD")

    assert result == datetime(2026, 7, 20, 15, 30, 0, tzinfo=timezone.utc)


def test_server_now_raises_clear_error_when_no_tick(monkeypatch):
    fake_mt5 = SimpleNamespace(symbol_info_tick=lambda symbol: None)
    monkeypatch.setattr(data_collector, "mt5", fake_mt5)

    try:
        data_collector.server_now("EURUSD")
        assert False, "expected RuntimeError"
    except RuntimeError as e:
        assert "EURUSD" in str(e)


def test_fetch_backfill_excludes_unclosed_boundary_bar(monkeypatch):
    now = datetime(2026, 7, 20, 12, 0, 30, tzinfo=timezone.utc)
    call_log = []

    def fake_copy_rates_range(symbol, timeframe, start, end):
        call_log.append((start, end))
        if len(call_log) == 1:
            return [
                {"time": int(datetime(2026, 7, 20, 11, 59, tzinfo=timezone.utc).timestamp()), "open": 1.0, "high": 1.1, "low": 0.9, "close": 1.05, "tick_volume": 100, "spread": 1, "real_volume": 0},  # closed: 12:00:00 <= now
                {"time": int(datetime(2026, 7, 20, 12, 0, tzinfo=timezone.utc).timestamp()), "open": 1.05, "high": 1.15, "low": 0.95, "close": 1.10, "tick_volume": 90, "spread": 1, "real_volume": 0},  # still forming: 12:01:00 > now
            ]
        return []

    fake_mt5 = SimpleNamespace(copy_rates_range=fake_copy_rates_range, TIMEFRAME_M1=1)
    monkeypatch.setattr(data_collector, "mt5", fake_mt5)

    df = data_collector.fetch_backfill("EURUSD", now=now)

    assert list(df["time"]) == [pd.Timestamp("2026-07-20 11:59:00", tz="UTC")]


def test_backfill_if_needed_does_not_save_when_backfill_empty(tmp_path, monkeypatch):
    monkeypatch.setattr(data_collector, "DATA_DIR", tmp_path)
    monkeypatch.setattr(data_collector, "_last_saved_cache", {})
    empty_df = pd.DataFrame(columns=data_collector.CSV_COLUMNS)
    monkeypatch.setattr(data_collector, "fetch_backfill", lambda symbol, now=None: empty_df)

    data_collector.backfill_if_needed("EURUSD")

    assert not data_collector.csv_path("EURUSD").exists()


def test_get_last_saved_reads_disk_once_then_caches(tmp_path, monkeypatch):
    monkeypatch.setattr(data_collector, "DATA_DIR", tmp_path)
    monkeypatch.setattr(data_collector, "_last_saved_cache", {})
    path = data_collector.csv_path("EURUSD")
    path.parent.mkdir(exist_ok=True)
    pd.DataFrame([_bar("2026-07-20 10:00:00")]).to_csv(path, index=False)

    first = data_collector.get_last_saved("EURUSD")
    assert first == datetime(2026, 7, 20, 10, 0, 0, tzinfo=timezone.utc)

    # Mutate the file directly -- if get_last_saved re-read disk, it would see this;
    # the cached value must win instead.
    pd.DataFrame([_bar("2026-07-20 10:00:00"), _bar("2026-07-20 10:05:00")]).to_csv(path, index=False)

    second = data_collector.get_last_saved("EURUSD")
    assert second == first


def test_set_last_saved_updates_cache(monkeypatch):
    monkeypatch.setattr(data_collector, "_last_saved_cache", {})
    data_collector.set_last_saved("EURUSD", datetime(2026, 7, 20, 11, 0, 0, tzinfo=timezone.utc))
    assert data_collector.get_last_saved("EURUSD") == datetime(2026, 7, 20, 11, 0, 0, tzinfo=timezone.utc)


def test_catch_up_uses_and_updates_cache_not_disk(tmp_path, monkeypatch):
    monkeypatch.setattr(data_collector, "DATA_DIR", tmp_path)
    monkeypatch.setattr(data_collector, "_last_saved_cache", {})
    path = data_collector.csv_path("EURUSD")
    path.parent.mkdir(exist_ok=True)
    pd.DataFrame([_bar("2026-07-20 10:00:00")]).to_csv(path, index=False)

    now = datetime(2026, 7, 20, 10, 2, 30, tzinfo=timezone.utc)
    rates = [
        {"time": int(datetime(2026, 7, 20, 10, 1, tzinfo=timezone.utc).timestamp()), "open": 1.05, "high": 1.15, "low": 0.95, "close": 1.10, "tick_volume": 90, "spread": 1, "real_volume": 0},
    ]
    fake_mt5 = SimpleNamespace(copy_rates_from_pos=lambda symbol, timeframe, start_pos, count: rates, TIMEFRAME_M1=1)
    monkeypatch.setattr(data_collector, "mt5", fake_mt5)

    data_collector.catch_up("EURUSD", now=now)

    assert data_collector._last_saved_cache["EURUSD"] == datetime(2026, 7, 20, 10, 1, 0, tzinfo=timezone.utc)

    fake_mt5_2 = SimpleNamespace(copy_rates_from_pos=lambda symbol, timeframe, start_pos, count: rates, TIMEFRAME_M1=1)
    monkeypatch.setattr(data_collector, "mt5", fake_mt5_2)
    data_collector.catch_up("EURUSD", now=now)  # same rates again -- must not re-append

    saved = pd.read_csv(path)
    assert len(saved) == 2  # original + the one appended bar, not duplicated


def test_catch_up_default_now_uses_server_now(tmp_path, monkeypatch):
    monkeypatch.setattr(data_collector, "DATA_DIR", tmp_path)
    monkeypatch.setattr(data_collector, "_last_saved_cache", {})
    path = data_collector.csv_path("EURUSD")
    path.parent.mkdir(exist_ok=True)
    pd.DataFrame([_bar("2026-07-20 10:00:00")]).to_csv(path, index=False)

    server_tick_time = int(datetime(2026, 7, 20, 10, 2, 30, tzinfo=timezone.utc).timestamp())
    rates = [
        {"time": int(datetime(2026, 7, 20, 10, 1, tzinfo=timezone.utc).timestamp()), "open": 1.05, "high": 1.15, "low": 0.95, "close": 1.10, "tick_volume": 90, "spread": 1, "real_volume": 0},
    ]
    fake_mt5 = SimpleNamespace(
        copy_rates_from_pos=lambda symbol, timeframe, start_pos, count: rates,
        symbol_info_tick=lambda symbol: SimpleNamespace(time=server_tick_time),
        TIMEFRAME_M1=1,
    )
    monkeypatch.setattr(data_collector, "mt5", fake_mt5)

    data_collector.catch_up("EURUSD")  # no now= passed -- must derive it from server_now via mt5.symbol_info_tick

    saved = pd.read_csv(path)
    assert len(saved) == 2
    assert saved["time"].iloc[-1] == "2026-07-20 10:01:00+00:00"
