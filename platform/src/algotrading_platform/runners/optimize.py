"""Optuna-driven parameter sweep.

CLI form: ``algoplat optimize --config X.yaml --param rsi_period:5-30 --param oversold:20-40 --trials 100 --metric sharpe``

A param spec is ``name:lo-hi`` where lo/hi are ints (suggest_int) or floats
(suggest_float). ``name`` is the YAML path inside ``params:``.
"""

from __future__ import annotations

import logging
from typing import Any

from algotrading_platform.config.loader import merge_overrides
from algotrading_platform.config.schema import RunConfig
from algotrading_platform.runners.backtest import run_backtest

log = logging.getLogger(__name__)


def _parse_param(spec: str) -> tuple[str, str, float, float]:
    """Parse 'name:lo-hi'. Returns (name, kind, lo, hi). kind is 'int' or 'float'."""
    name, _, rng = spec.partition(":")
    lo_s, _, hi_s = rng.partition("-")
    try:
        lo, hi = int(lo_s), int(hi_s)
        return name, "int", lo, hi
    except ValueError:
        return name, "float", float(lo_s), float(hi_s)


def run_optimize(
    cfg: RunConfig,
    *,
    params: list[str],
    trials: int = 50,
    metric: str = "sharpe",
    direction: str = "maximize",
) -> dict[str, Any]:
    import optuna

    parsed = [_parse_param(p) for p in params]

    def objective(trial: optuna.Trial) -> float:
        suggestions: dict[str, Any] = {}
        for name, kind, lo, hi in parsed:
            if kind == "int":
                suggestions[name] = trial.suggest_int(name, int(lo), int(hi))
            else:
                suggestions[name] = trial.suggest_float(name, float(lo), float(hi))
        trial_cfg = merge_overrides(cfg, {"params": suggestions})
        out = run_backtest(trial_cfg)
        return float(out["metrics"].get(metric, 0.0) or 0.0)

    study = optuna.create_study(direction=direction)
    study.optimize(objective, n_trials=trials, show_progress_bar=True)
    return {
        "best_value": study.best_value,
        "best_params": study.best_params,
        "n_trials": len(study.trials),
        "metric": metric,
    }
