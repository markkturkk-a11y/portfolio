"""Extended metrics — the ones tracked in the early engine (`algotrading_ml`, published
as `research/early-engine`).

Pulled from `algotrading_ml/src/algotrading/backtest/metrics.py` and adapted to
work with our Nautilus-based engine. We compute these from per-trade P&L and
the equity curve so the same code works for any strategy regardless of source
(backtrader vs Nautilus).

Key set:
  - net_pnl, final_value
  - avg_win, avg_loss, best_trade, worst_trade
  - win_streak_max, loss_streak_max
  - max_drawdown_pct, avg_drawdown_pct
  - total_trades, won, lost
  - directional_accuracy (ML predictors only — sourced from Predictions)
  - band_coverage_80, mae, rmse (ML predictors w/ uncertainty quantification)
"""

from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass(frozen=True)
class TradeStats:
    total_trades: int
    won: int
    lost: int
    win_rate: float            # 0.0–1.0
    avg_win: float
    avg_loss: float            # negative
    best_trade: float
    worst_trade: float
    profit_factor: float       # gross_win / gross_loss
    win_streak_max: int
    loss_streak_max: int
    expectancy: float          # avg P&L per trade

    def as_jsonable(self) -> dict:
        return {
            "total_trades": self.total_trades,
            "won": self.won,
            "lost": self.lost,
            "win_rate": self.win_rate,
            "avg_win": self.avg_win,
            "avg_loss": self.avg_loss,
            "best_trade": self.best_trade,
            "worst_trade": self.worst_trade,
            "profit_factor": self.profit_factor,
            "win_streak_max": self.win_streak_max,
            "loss_streak_max": self.loss_streak_max,
            "expectancy": self.expectancy,
        }


def trade_stats(trade_pnls: list[float]) -> TradeStats:
    """Compute per-trade P&L statistics from a list of closed-trade P&L values."""
    if not trade_pnls:
        return TradeStats(0, 0, 0, 0.0, 0.0, 0.0, 0.0, 0.0, 0.0, 0, 0, 0.0)

    wins = [p for p in trade_pnls if p > 0]
    losses = [p for p in trade_pnls if p <= 0]
    won = len(wins)
    lost = len(losses)
    total = won + lost

    gross_win = sum(wins) if wins else 0.0
    gross_loss = abs(sum(losses)) if losses else 0.0
    pf = gross_win / gross_loss if gross_loss > 0 else (math.inf if gross_win > 0 else 0.0)

    return TradeStats(
        total_trades=total,
        won=won,
        lost=lost,
        win_rate=won / total if total else 0.0,
        avg_win=(gross_win / won) if won else 0.0,
        avg_loss=(sum(losses) / lost) if lost else 0.0,  # negative
        best_trade=max(trade_pnls) if trade_pnls else 0.0,
        worst_trade=min(trade_pnls) if trade_pnls else 0.0,
        profit_factor=pf if math.isfinite(pf) else 0.0,
        win_streak_max=_max_streak(trade_pnls, positive=True),
        loss_streak_max=_max_streak(trade_pnls, positive=False),
        expectancy=sum(trade_pnls) / total if total else 0.0,
    )


@dataclass(frozen=True)
class DrawdownStats:
    max_drawdown_pct: float    # % of peak — positive number (max drop)
    avg_drawdown_pct: float    # average across the curve

    def as_jsonable(self) -> dict:
        return {
            "max_drawdown_pct": self.max_drawdown_pct,
            "avg_drawdown_pct": self.avg_drawdown_pct,
        }


def drawdown_stats(equity_curve: list[float]) -> DrawdownStats:
    """Compute drawdown statistics from a list of equity values (one per bar)."""
    if not equity_curve:
        return DrawdownStats(0.0, 0.0)
    peak = equity_curve[0]
    drawdowns: list[float] = []
    for eq in equity_curve:
        peak = max(peak, eq)
        if peak > 0:
            drawdowns.append((peak - eq) / peak * 100.0)
    if not drawdowns:
        return DrawdownStats(0.0, 0.0)
    return DrawdownStats(
        max_drawdown_pct=max(drawdowns),
        avg_drawdown_pct=sum(drawdowns) / len(drawdowns),
    )


def _max_streak(pnls: list[float], *, positive: bool) -> int:
    max_s = 0
    current = 0
    for p in pnls:
        is_match = p > 0 if positive else p <= 0
        if is_match:
            current += 1
            max_s = max(max_s, current)
        else:
            current = 0
    return max_s


# ─── Forecast accuracy (for ML predictors with uncertainty) ──────────────────

@dataclass(frozen=True)
class ForecastAccuracy:
    """Accuracy stats for a quantile-style predictor (median + lower + upper)."""
    mae: float
    rmse: float
    directional_accuracy: float    # 0.0–1.0
    band_coverage: float           # how often actual ∈ [lower, upper]
    n_windows: int

    def as_jsonable(self) -> dict:
        return {
            "mae": self.mae,
            "rmse": self.rmse,
            "directional_accuracy": self.directional_accuracy,
            "band_coverage": self.band_coverage,
            "n_windows": self.n_windows,
        }


def forecast_accuracy_from_records(records: list[dict]) -> ForecastAccuracy | None:
    """Compute MAE/RMSE/directional accuracy from saved Prediction rows.

    Each record should provide:
      record["features"]["close"]      — close at the time of prediction
      record["output"]["predicted_close"] (or "median") — model's central forecast
      record["output"]["lower"], "upper" (optional) — uncertainty band
      record["features"]["actual_close_h1"]   — actual close 1 bar later

    Records that don't have all required fields are skipped.
    Returns None if no records can be evaluated.
    """
    abs_errs: list[float] = []
    sq_errs: list[float] = []
    dir_correct: list[bool] = []
    in_band: list[bool] = []

    for r in records:
        f = r.get("features") or {}
        o = r.get("output") or {}
        pred = o.get("predicted_close") or o.get("median")
        actual = f.get("actual_close_h1") or f.get("actual_next_close")
        if pred is None or actual is None:
            continue
        ref = f.get("close")
        try:
            pred = float(pred)
            actual = float(actual)
            err = pred - actual
            abs_errs.append(abs(err))
            sq_errs.append(err * err)
            if ref is not None:
                ref = float(ref)
                dir_correct.append(
                    (pred > ref and actual > ref) or (pred < ref and actual < ref)
                )
            lo, hi = o.get("lower"), o.get("upper")
            if lo is not None and hi is not None:
                in_band.append(float(lo) <= actual <= float(hi))
        except (TypeError, ValueError):
            continue

    n = len(abs_errs)
    if n == 0:
        return None
    mae = sum(abs_errs) / n
    rmse = math.sqrt(sum(sq_errs) / n)
    da = (sum(dir_correct) / len(dir_correct)) if dir_correct else 0.0
    bc = (sum(in_band) / len(in_band)) if in_band else 0.0
    return ForecastAccuracy(
        mae=mae,
        rmse=rmse,
        directional_accuracy=da,
        band_coverage=bc,
        n_windows=n,
    )
