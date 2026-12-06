"""Tests for the detailed per-trade table in the HTML dashboard."""

from __future__ import annotations

from datetime import UTC, datetime

from algotrading_platform.reporting.dashboard_ru import (
    Trade,
    _build_trades_table,
    _fmt_duration,
    write_dashboard,
)


def _t(opened, closed, side, op, cp, pnl, qty=1.0) -> Trade:
    return Trade(
        ts_opened=datetime(*opened, tzinfo=UTC),
        ts_closed=datetime(*closed, tzinfo=UTC),
        side=side,
        avg_px_open=op,
        avg_px_close=cp,
        realized_pnl=pnl,
        quantity=qty,
    )


# ===== duration formatting ==================================================

def test_fmt_duration_minutes():
    assert _fmt_duration(125) == "02:05"


def test_fmt_duration_hours():
    assert _fmt_duration(3 * 3600 + 14 * 60 + 5) == "03:14:05"


def test_fmt_duration_days():
    assert _fmt_duration(2 * 86400 + 3 * 3600 + 14 * 60 + 5) == "2д 03:14:05"


# ===== trades table =========================================================

def test_table_has_second_precision_and_loss_flag():
    trades = [
        _t((2024, 7, 1, 1, 5, 30), (2024, 7, 1, 1, 35, 45), "SELL", 64156.4, 64200.0, -120.5),
        _t((2024, 7, 1, 2, 0, 0), (2024, 7, 1, 2, 10, 0), "BUY", 64000.0, 64100.0, 80.0),
    ]
    html = _build_trades_table(trades)
    # second precision present (HH:MM:SS)
    assert "2024-07-01 01:05:30" in html
    assert "2024-07-01 01:35:45" in html
    # the losing trade row is tagged for highlight/filter
    assert "tr class='loss'" in html
    assert "tr class='win'" in html
    # loss count surfaced in the header
    assert "убыточных 1" in html
    # filter control present
    assert "lossOnly" in html


def test_write_dashboard_embeds_table(tmp_path):
    out = tmp_path / "dashboard.html"
    trades = [
        _t((2024, 7, 1, 1, 5, 30), (2024, 7, 1, 1, 35, 45), "SELL", 64156.4, 64200.0, -120.5),
    ]
    res = write_dashboard(
        out_path=out,
        trades=trades,
        starting_balance=100000.0,
        metrics={"net_pnl": -120.5, "trade_stats": {"win_rate": 0.0}},
        title="RSIReversal · BTCUSDT",
    )
    assert res == out
    html = out.read_text(encoding="utf-8")
    assert "Журнал сделок" in html
    assert "toggleLossOnly" in html          # filter JS embedded
    assert "2024-07-01 01:05:30" in html     # second-precision timestamp
    assert "plotly" in html.lower()          # chart still present


def test_write_dashboard_empty_trades_still_writes(tmp_path):
    out = tmp_path / "dashboard.html"
    res = write_dashboard(
        out_path=out, trades=[], starting_balance=100000.0, metrics={}, title="empty"
    )
    assert res == out
    assert "Сделок не было" in out.read_text(encoding="utf-8")
