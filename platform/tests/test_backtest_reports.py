from __future__ import annotations

import uuid
from datetime import UTC, datetime

from algotrading_platform.runners.backtest import get_report_dir_name


class DummyStrategy:
    pass


def test_get_report_dir_name_with_class():
    started = datetime(2026, 5, 25, tzinfo=UTC)
    run_id = uuid.UUID("61ee7708-a341-4f12-a56b-68ed9cd9bf70")
    name = get_report_dir_name(
        started=started,
        strategy_class_or_name=DummyStrategy,
        symbol="EUR/USD",
        run_id=run_id,
    )
    assert name == "20260525_DummyStrategy_EURUSD_61ee7708"


def test_get_report_dir_name_with_dotted_path():
    started = datetime(2026, 5, 25, tzinfo=UTC)
    run_id = uuid.UUID("61ee7708-a341-4f12-a56b-68ed9cd9bf70")
    name = get_report_dir_name(
        started=started,
        strategy_class_or_name="examples.strategies.rsi_reversal:RSIReversal",
        symbol="EUR/USD",
        run_id=run_id,
    )
    assert name == "20260525_RSIReversal_EURUSD_61ee7708"


def test_get_report_dir_name_with_dots():
    started = datetime(2026, 5, 25, tzinfo=UTC)
    run_id = uuid.UUID("61ee7708-a341-4f12-a56b-68ed9cd9bf70")
    name = get_report_dir_name(
        started=started,
        strategy_class_or_name="examples.strategies.rsi_reversal.RSIReversal",
        symbol="EUR/USD",
        run_id=run_id,
    )
    assert name == "20260525_RSIReversal_EURUSD_61ee7708"


def test_get_report_dir_name_cleans_symbol():
    started = datetime(2026, 5, 25, tzinfo=UTC)
    run_id = uuid.UUID("61ee7708-a341-4f12-a56b-68ed9cd9bf70")
    name = get_report_dir_name(
        started=started,
        strategy_class_or_name="RSIReversal",
        symbol="USD\\JPY:foo",
        run_id=run_id,
    )
    assert name == "20260525_RSIReversal_USDJPYfoo_61ee7708"
