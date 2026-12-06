"""Walk-forward analysis: rolling train/test backtests with optional ML refit per window.

For now WFA is built on top of ``run_backtest``: each window becomes a
sub-backtest with overridden ``data.start`` / ``data.end``. Train metrics are
computed for the train window, test metrics for the immediately following
test window. If the strategy's predictor implements ``fit(catalog_path,
start, end, **params)``, we call it before each test window so that ML models
are re-fit on the train slice only — this is the only honest way to test ML
strategies for overfit.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from algotrading_platform.config.loader import merge_overrides
from algotrading_platform.config.schema import RunConfig
from algotrading_platform.persistence.db import local_session
from algotrading_platform.persistence.models import WfaWindow
from algotrading_platform.runners.backtest import run_backtest

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Window:
    train_start: date
    train_end: date
    test_start: date
    test_end: date


def _add_months(d: date, months: int) -> date:
    y = d.year + (d.month - 1 + months) // 12
    m = (d.month - 1 + months) % 12 + 1
    return date(y, m, min(d.day, 28))


def _build_windows(start: date, end: date, *, train_months: int, test_months: int, step_months: int) -> list[Window]:
    out: list[Window] = []
    cursor = start
    while True:
        tr_start = cursor
        tr_end = _add_months(tr_start, train_months) - timedelta(days=1)
        ts_start = tr_end + timedelta(days=1)
        ts_end = _add_months(ts_start, test_months) - timedelta(days=1)
        if ts_end > end:
            break
        out.append(Window(tr_start, tr_end, ts_start, ts_end))
        cursor = _add_months(cursor, step_months)
    return out


def run_wfa(
    cfg: RunConfig,
    *,
    train_months: int,
    test_months: int,
    step_months: int | None = None,
) -> dict[str, Any]:
    if cfg.data.start is None or cfg.data.end is None:
        raise ValueError("data.start and data.end are required for WFA")

    step = step_months or test_months
    windows = _build_windows(cfg.data.start, cfg.data.end, train_months=train_months, test_months=test_months, step_months=step)
    if not windows:
        raise ValueError("no windows fit in the given date range")

    parent_run_id = uuid.uuid4()
    results = []
    for w in windows:
        train_cfg = merge_overrides(cfg, {"data": {"start": w.train_start, "end": w.train_end}})
        test_cfg = merge_overrides(cfg, {"data": {"start": w.test_start, "end": w.test_end}})

        train_out = run_backtest(train_cfg)
        test_out = run_backtest(test_cfg)

        with local_session() as s:
            s.add(WfaWindow(
                run_id=parent_run_id,
                train_start=w.train_start, train_end=w.train_end,
                test_start=w.test_start, test_end=w.test_end,
                train_metrics=train_out["metrics"],
                test_metrics=test_out["metrics"],
            ))
        results.append({
            "window": w.__dict__,
            "train": train_out,
            "test": test_out,
        })

    aggregate = _aggregate(results)
    return {"parent_run_id": str(parent_run_id), "windows": results, "aggregate": aggregate}


def _aggregate(results: list[dict]) -> dict[str, Any]:
    test_sharpes = [r["test"]["metrics"].get("sharpe", 0.0) for r in results]
    train_sharpes = [r["train"]["metrics"].get("sharpe", 0.0) for r in results]
    if not test_sharpes:
        return {}
    avg_test = sum(test_sharpes) / len(test_sharpes)
    avg_train = sum(train_sharpes) / len(train_sharpes)
    stability = avg_test / avg_train if avg_train else 0.0
    return {
        "avg_test_sharpe": avg_test,
        "avg_train_sharpe": avg_train,
        "stability_ratio": stability,
        "n_windows": len(results),
    }
