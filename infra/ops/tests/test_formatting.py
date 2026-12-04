from formatting import (
    format_price,
    format_dollars,
    format_balance,
    format_open_caption,
    format_close_caption,
)


def test_format_price_uses_symbol_digits():
    assert format_price(2415.2, 2) == "2415.20"
    assert format_price(1.23456, 5) == "1.23456"


def test_format_dollars_positive_has_plus_sign():
    assert format_dollars(130) == "+130$"


def test_format_dollars_negative_has_minus_sign():
    assert format_dollars(-100) == "-100$"


def test_format_dollars_rounds_to_whole_number():
    assert format_dollars(129.6) == "+130$"


def test_format_balance_uses_thousands_separator():
    assert format_balance(100130) == "100,130"


def test_format_open_caption_matches_template():
    caption = format_open_caption(
        strategy_name="XGB",
        account_label="Demo account",
        symbol="XAUUSD",
        direction="Sell",
        lot=0.75,
        entry=2418.50,
        sl=2421.80,
        tp=2415.20,
        sl_dollars=-100,
        tp_dollars=300,
        digits=2,
    )
    assert caption == (
        "[XGB | Acc: Demo account]\n"
        "XAUUSD SELL 0.75\n"
        "Entry: 2418.50\n"
        "TP: 2415.20 (+300$)\n"
        "SL: 2421.80 (-100$)"
    )


def test_format_close_caption_matches_template():
    caption = format_close_caption(
        reason="TP",
        symbol="XAUUSD",
        trade_pnl=130,
        exit_price=2415.20,
        digits=2,
        balance=100130,
        running_pnl=1450,
    )
    assert caption == (
        "Result: TP\n"
        "XAUUSD --> +130$\n"
        "Exit: 2415.20\n"
        "Balance: 100,130\n"
        "Account PnL: +1,450$"
    )
