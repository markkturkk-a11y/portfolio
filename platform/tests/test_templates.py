from algotrading_platform.telegram_bot.templates import (
    fmt_order_close,
    fmt_order_open,
    fmt_prediction,
)


def test_prediction_has_hashtags():
    msg = fmt_prediction(
        strategy="rsi_reversal",
        symbol="EURUSD",
        timeframe="M5",
        run_id_short="a3f2",
        decision="buy_signal",
        features={"RSI": 28.4, "ATR": 12},
        output={"prob": 0.74, "exp_return_pips": 18},
    )
    assert "#prediction" in msg
    assert "#rsi_reversal" in msg
    assert "#EURUSD" in msg
    assert "#M5" in msg
    assert "#run_a3f2" in msg
    assert "buy_signal" in msg


def test_order_open_has_hashtags():
    msg = fmt_order_open(
        strategy="rsi_reversal",
        symbol="EURUSD",
        run_id_short="a3f2",
        ticket=7281,
        side="buy",
        entry=1.08524,
        sl=1.08324,
        tp=1.08924,
    )
    assert "#order_open" in msg
    assert "#buy" in msg
    assert "#ticket_7281" in msg
    assert "1.08524" in msg


def test_order_close_has_reason_hashtag():
    msg = fmt_order_close(
        strategy="rsi_reversal",
        symbol="EURUSD",
        run_id_short="a3f2",
        ticket=7281,
        side="buy",
        held="47m",
        exit_price=1.08924,
        pnl_usd=201.30,
        pnl_pips=40.2,
        reason="tp_hit",
    )
    assert "#order_close" in msg
    assert "#tp_hit" in msg
    assert "#ticket_7281" in msg
    assert "201.30" in msg
