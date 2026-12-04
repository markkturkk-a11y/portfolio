from datetime import datetime, timezone
from types import SimpleNamespace

import pandas as pd

import trade_notifier


class FakeAccount:
    login = 12345678
    balance = 100130.0


class FakeSymbolInfo:
    digits = 2
    trade_tick_value = 1.0
    trade_tick_size = 0.01


class FakeDeal:
    def __init__(self, entry, reason, profit, swap, commission, price, time):
        self.entry = entry
        self.reason = reason
        self.profit = profit
        self.swap = swap
        self.commission = commission
        self.price = price
        self.time = time


def _fake_order_calc_profit(order_type, symbol, volume, price_open, price_close):
    diff = price_close - price_open
    if order_type == 1:  # ORDER_TYPE_SELL
        diff = -diff
    return diff * 100 * volume  # arbitrary contract_size=100 for test purposes


def _fake_mt5(deals=None, order_calc_profit=None):
    return SimpleNamespace(
        account_info=lambda: FakeAccount(),
        symbol_info=lambda symbol: FakeSymbolInfo(),
        history_deals_get=lambda position: deals or [],
        order_calc_profit=order_calc_profit or _fake_order_calc_profit,
        DEAL_ENTRY_OUT=1,
        DEAL_REASON_SL=4,
        DEAL_REASON_TP=5,
        ORDER_TYPE_BUY=0,
        ORDER_TYPE_SELL=1,
    )


def test_notify_trade_opened_sends_chart_and_persists_message_id(monkeypatch):
    monkeypatch.setattr(trade_notifier, "mt5", _fake_mt5())
    monkeypatch.setattr(trade_notifier, "_get_candles", lambda symbol, count=100: pd.DataFrame())
    monkeypatch.setattr(trade_notifier.chart_renderer, "render_chart", lambda *a, **k: b"PNGDATA")
    monkeypatch.setattr(trade_notifier.account_config, "get_account_label", lambda login: "Demo account")

    captured = {}

    def fake_send_photo(photo_bytes, caption, reply_to_message_id=None):
        captured["photo_bytes"] = photo_bytes
        captured["caption"] = caption
        captured["reply_to_message_id"] = reply_to_message_id
        return 4821

    monkeypatch.setattr(trade_notifier.telegram_client, "send_photo", fake_send_photo)

    saved = {}
    monkeypatch.setattr(
        trade_notifier.state_store, "set_open_trade",
        lambda login, ticket, message_id, chat_id: saved.update(
            login=login, ticket=ticket, message_id=message_id
        ),
    )

    trade_notifier.notify_trade_opened(
        symbol="XAUUSD", direction="Sell", lot=0.75,
        entry_price=2418.50, sl_price=2421.80, tp_price=2415.20,
        strategy_name="XGB", ticket=999,
    )

    assert captured["photo_bytes"] == b"PNGDATA"
    assert captured["reply_to_message_id"] is None
    assert "[XGB | Acc: Demo account]" in captured["caption"]
    assert "XAUUSD SELL 0.75" in captured["caption"]

    expected_sl_dollars = _fake_order_calc_profit(1, "XAUUSD", 0.75, 2418.50, 2421.80)
    expected_tp_dollars = _fake_order_calc_profit(1, "XAUUSD", 0.75, 2418.50, 2415.20)
    assert trade_notifier.formatting.format_dollars(expected_sl_dollars) in captured["caption"]
    assert trade_notifier.formatting.format_dollars(expected_tp_dollars) in captured["caption"]

    assert saved == {"login": 12345678, "ticket": 999, "message_id": 4821}


def test_notify_trade_opened_order_calc_profit_failure_logs_and_does_not_send(monkeypatch):
    monkeypatch.setattr(trade_notifier, "mt5", _fake_mt5(order_calc_profit=lambda *a, **k: None))
    logged = {}
    monkeypatch.setattr(trade_notifier, "_log_error", lambda msg: logged.setdefault("msg", msg))

    sent = {"called": False}
    monkeypatch.setattr(
        trade_notifier.telegram_client, "send_photo",
        lambda *a, **k: sent.update(called=True),
    )

    trade_notifier.notify_trade_opened(
        symbol="XAUUSD", direction="Sell", lot=0.75,
        entry_price=2418.50, sl_price=2421.80, tp_price=2415.20,
        strategy_name="XGB", ticket=999,
    )

    assert sent["called"] is False
    assert "msg" in logged


def test_notify_trade_opened_swallows_exceptions(monkeypatch):
    def boom():
        raise RuntimeError("mt5 down")

    monkeypatch.setattr(trade_notifier, "mt5", SimpleNamespace(account_info=boom))
    logged = {}
    monkeypatch.setattr(trade_notifier, "_log_error", lambda msg: logged.setdefault("msg", msg))

    trade_notifier.notify_trade_opened(
        symbol="XAUUSD", direction="Sell", lot=0.75,
        entry_price=2418.50, sl_price=2421.80, tp_price=2415.20,
        strategy_name="XGB", ticket=999,
    )

    assert "msg" in logged


def test_notify_trade_closed_computes_pnl_and_replies_to_open_message(monkeypatch):
    close_deal = FakeDeal(
        entry=1, reason=5, profit=130.0, swap=0.0, commission=0.0,
        price=2415.20, time=int(datetime(2026, 1, 1, tzinfo=timezone.utc).timestamp()),
    )
    monkeypatch.setattr(trade_notifier, "mt5", _fake_mt5(deals=[close_deal]))
    monkeypatch.setattr(trade_notifier, "_get_candles", lambda symbol, count=100: pd.DataFrame())
    monkeypatch.setattr(trade_notifier.chart_renderer, "render_chart", lambda *a, **k: b"PNGDATA")
    monkeypatch.setattr(trade_notifier.state_store, "add_realized_pnl", lambda login, amount: 1450.0)
    monkeypatch.setattr(
        trade_notifier.state_store, "pop_open_trade",
        lambda login, ticket: {"message_id": 4821, "chat_id": 0},
    )

    captured = {}

    def fake_send_photo(photo_bytes, caption, reply_to_message_id=None):
        captured["caption"] = caption
        captured["reply_to_message_id"] = reply_to_message_id
        return 4900

    monkeypatch.setattr(trade_notifier.telegram_client, "send_photo", fake_send_photo)

    trade_notifier.notify_trade_closed(
        symbol="XAUUSD", ticket=999, strategy_name="XGB",
        entry_price=2418.50, sl_price=2421.80, tp_price=2415.20,
    )

    assert captured["reply_to_message_id"] == 4821
    assert "Result: TP" in captured["caption"]
    assert "+130$" in captured["caption"]
    assert "Account PnL: +1,450$" in captured["caption"]


def test_log_error_swallows_its_own_failures(monkeypatch):
    """_log_error is called from inside except-blocks whose whole purpose is
    to keep failures from reaching the trading loop. If the log write itself
    fails (disk full, permissions, logs/ unwritable), _log_error must not
    let that exception propagate -- otherwise a logging failure becomes a
    new trading-loop crash.
    """
    def boom(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(trade_notifier, "open", boom, raising=False)

    # Must not raise.
    trade_notifier._log_error("something went wrong")


def test_notify_trade_closed_no_deal_found_logs_and_does_not_send(monkeypatch):
    monkeypatch.setattr(trade_notifier, "mt5", _fake_mt5(deals=[]))
    logged = {}
    monkeypatch.setattr(trade_notifier, "_log_error", lambda msg: logged.setdefault("msg", msg))

    sent = {"called": False}
    monkeypatch.setattr(
        trade_notifier.telegram_client, "send_photo",
        lambda *a, **k: sent.update(called=True),
    )

    trade_notifier.notify_trade_closed(
        symbol="XAUUSD", ticket=999, strategy_name="XGB",
        entry_price=2418.50, sl_price=2421.80, tp_price=2415.20,
    )

    assert sent["called"] is False
    assert "msg" in logged
