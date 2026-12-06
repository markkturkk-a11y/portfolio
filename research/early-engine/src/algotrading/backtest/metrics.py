from __future__ import annotations

import numpy as np


def compute_metrics(equity_curve: list[tuple], trade_results: list[dict]) -> dict:
    """Compute additional metrics from raw backtest output."""
    if not equity_curve:
        return {}

    equities = np.array([e[1] for e in equity_curve])
    peak = np.maximum.accumulate(equities)
    drawdowns = (peak - equities) / peak * 100

    pnls = [t["pnl"] for t in trade_results]
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p <= 0]

    return {
        "max_drawdown_pct": float(drawdowns.max()) if len(drawdowns) else 0,
        "avg_drawdown_pct": float(drawdowns.mean()) if len(drawdowns) else 0,
        "total_bars": len(equity_curve),
        "win_streak_max": _max_streak(pnls, positive=True),
        "loss_streak_max": _max_streak(pnls, positive=False),
        "avg_win": float(np.mean(wins)) if wins else 0,
        "avg_loss": float(np.mean(losses)) if losses else 0,
        "best_trade": float(max(pnls)) if pnls else 0,
        "worst_trade": float(min(pnls)) if pnls else 0,
    }


def _max_streak(pnls: list[float], positive: bool) -> int:
    max_s = 0
    current = 0
    for p in pnls:
        if (positive and p > 0) or (not positive and p <= 0):
            current += 1
            max_s = max(max_s, current)
        else:
            current = 0
    return max_s
