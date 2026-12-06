import uuid
from datetime import UTC, datetime, timedelta

import pytest

from algotrading_platform.persistence.models import Close, Order, Run
from algotrading_platform.telegram_bot.digest import (
    collect_summaries,
    render_digest,
)


def _add_run(session, *, status="running", digest_chat=-100123):
    run_id = uuid.uuid4()
    session.add(
        Run(
            run_id=run_id,
            config_yaml={
                "strategy": {"class": "RSI"},
                "data": {"symbol": "EURUSD", "timeframes": ["M5"]},
                "live": {"telegram": {"digest_chat": digest_chat}},
            },
            config_hash="x",
            strategy_name="RSI",
            symbol="EURUSD",
            timeframes=["M5"],
            mode="live",
            status=status,
            started_at=datetime.now(UTC) - timedelta(hours=12),
        )
    )
    return run_id


def _add_close(session, run_id, *, pnl_usd: float, hours_ago=2):
    order_id = uuid.uuid4()
    session.add(
        Order(
            order_id=order_id,
            run_id=run_id,
            side="buy",
            symbol="EURUSD",
            qty=1000,
            opened_at=datetime.now(UTC) - timedelta(hours=hours_ago + 1),
        )
    )
    session.add(
        Close(
            close_id=uuid.uuid4(),
            order_id=order_id,
            run_id=run_id,
            closed_at=datetime.now(UTC) - timedelta(hours=hours_ago),
            exit_price=1.1,
            pnl_usd=pnl_usd,
            pnl_pips=10,
            reason="tp_hit",
        )
    )


def test_render_digest_formats_summaries():
    summaries = [
        {"run_id_short": "abcd1234", "strategy": "RSI", "symbol": "EURUSD", "trades": 3, "win_rate": 66.6, "pnl": 120.5},
        {"run_id_short": "deadbeef", "strategy": "MeanRev", "symbol": "GBPUSD", "trades": 1, "win_rate": 0.0, "pnl": -50.0},
    ]
    out = render_digest("2026-05-24", summaries)
    assert "#digest" in out
    assert "#2026-05-24" in out
    assert "#run_abcd1234" in out
    assert "+$70.50" in out  # total


def test_collect_summaries_groups_by_digest_chat(sqlite_session):
    run_id = _add_run(sqlite_session, digest_chat=-1)
    _add_close(sqlite_session, run_id, pnl_usd=50)
    _add_close(sqlite_session, run_id, pnl_usd=-20)
    _add_close(sqlite_session, run_id, pnl_usd=30, hours_ago=48)  # older than 24h, excluded
    sqlite_session.commit()

    sf = lambda: sqlite_session  # noqa: E731 (test: single session)
    all_s, by_chat = collect_summaries(sf)
    assert len(all_s) == 1
    assert -1 in by_chat
    summary = by_chat[-1][0]
    assert summary["trades"] == 2
    assert summary["pnl"] == pytest.approx(30.0)


def test_collect_summaries_skips_runs_without_digest_chat(sqlite_session):
    run_id = _add_run(sqlite_session, digest_chat=None)
    _add_close(sqlite_session, run_id, pnl_usd=50)
    sqlite_session.commit()
    sf = lambda: sqlite_session  # noqa: E731
    all_s, by_chat = collect_summaries(sf)
    assert len(all_s) == 1
    assert by_chat == {}
