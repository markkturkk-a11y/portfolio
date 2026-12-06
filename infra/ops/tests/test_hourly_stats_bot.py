from datetime import datetime, timezone
from types import SimpleNamespace

import hourly_stats_bot


def test_seconds_until_next_boundary_mid_interval():
    now = datetime(2026, 7, 22, 14, 23, 10, tzinfo=timezone.utc)
    result = hourly_stats_bot.seconds_until_next_boundary(now, interval_hours=2)
    # next 2h boundary after 14:23:10 is 16:00:00 -> 1h36m50s
    assert result == 5810.0


def test_seconds_until_next_boundary_exactly_on_a_boundary():
    now = datetime(2026, 7, 22, 14, 0, 0, tzinfo=timezone.utc)
    result = hourly_stats_bot.seconds_until_next_boundary(now, interval_hours=2)
    # 14:00 is itself a 2h boundary; next one strictly in the future is 16:00
    assert result == 7200.0


def test_seconds_until_next_boundary_wraps_to_next_day():
    now = datetime(2026, 7, 22, 23, 30, 0, tzinfo=timezone.utc)
    result = hourly_stats_bot.seconds_until_next_boundary(now, interval_hours=2)
    # next 2h boundary after 23:30 is 00:00 the next day
    assert result == 1800.0


def test_build_report_combines_all_strategies(monkeypatch):
    fake_account = SimpleNamespace(login=12345678, balance=1000.0)
    fake_symbol_info = SimpleNamespace(digits=2)

    fake_mt5 = SimpleNamespace(
        history_deals_get=lambda *a, **k: [],
        positions_get=lambda *a, **k: [],
        account_info=lambda: fake_account,
        symbol_info=lambda symbol: fake_symbol_info,
    )
    monkeypatch.setattr(hourly_stats_bot, "mt5", fake_mt5)
    monkeypatch.setattr(hourly_stats_bot, "get_account_label", lambda login: "MetaQuotes-Demo")

    report = hourly_stats_bot.build_report()

    assert "[Rules | Acc: MetaQuotes-Demo]" in report
    assert "[XGB | Acc: MetaQuotes-Demo]" in report
    assert "[Chronos | Acc: MetaQuotes-Demo]" in report
    assert "[CatBoost | Acc: MetaQuotes-Demo]" in report
    assert "Open positions (0):" in report
    assert "Trades (0):" in report
    assert report.startswith("=== Hourly Stats Report ===")


def test_build_small_report_positions_only_no_trade_history(monkeypatch):
    fake_account = SimpleNamespace(login=12345678, balance=1000.0)
    fake_symbol_info = SimpleNamespace(digits=2)

    fake_mt5 = SimpleNamespace(
        positions_get=lambda *a, **k: [],
        account_info=lambda: fake_account,
        symbol_info=lambda symbol: fake_symbol_info,
    )
    monkeypatch.setattr(hourly_stats_bot, "mt5", fake_mt5)
    monkeypatch.setattr(hourly_stats_bot, "get_account_label", lambda login: "MetaQuotes-Demo")

    report = hourly_stats_bot.build_small_report()

    assert report.startswith("=== Open Positions Update ===")
    assert "[Rules | Acc: MetaQuotes-Demo]" in report
    assert "[CatBoost | Acc: MetaQuotes-Demo]" in report
    assert "Open positions (0):" in report
    # the small report must never include trade history or metrics
    assert "Trades (" not in report
    assert "Metrics" not in report
