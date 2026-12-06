from __future__ import annotations

import numpy as np

from ..models.base import BasePredictor


def evaluate_forecast_accuracy(
    predictor: BasePredictor,
    closes: np.ndarray,
    horizon: int,
    n_windows: int = 50,
    step: int | None = None,
) -> dict:
    """Evaluate predictor accuracy using rolling windows.

    Slides a window over historical data, makes predictions, and compares
    with actual values.

    Args:
        predictor: model to evaluate.
        closes: full historical close prices.
        horizon: forecast horizon.
        n_windows: number of evaluation windows.
        step: gap between windows (default = horizon, no overlap).

    Returns:
        dict with MAE, RMSE, directional accuracy, and calibration metrics.
    """
    if step is None:
        step = horizon

    total_len = len(closes)
    min_context = 200

    # Calculate window start positions
    last_start = total_len - horizon
    first_start = min_context
    if last_start <= first_start:
        raise ValueError("Not enough data for evaluation")

    starts = np.linspace(first_start, last_start, n_windows, dtype=int)

    maes = []
    rmses = []
    direction_correct = []
    in_band = []

    for start in starts:
        context = closes[:start]
        actual = closes[start : start + horizon]
        if len(actual) < horizon:
            continue

        forecast = predictor.predict(context, horizon)

        # MAE / RMSE
        errors = forecast.median - actual
        maes.append(float(np.mean(np.abs(errors))))
        rmses.append(float(np.sqrt(np.mean(errors**2))))

        # Directional accuracy: did we predict the right direction?
        actual_direction = actual[-1] - actual[0]
        pred_direction = forecast.slope
        direction_correct.append(
            (actual_direction > 0 and pred_direction > 0)
            or (actual_direction < 0 and pred_direction < 0)
        )

        # Calibration: % of actual values within [lower, upper]
        within = np.mean((actual >= forecast.lower) & (actual <= forecast.upper))
        in_band.append(float(within))

    return {
        "mae": float(np.mean(maes)),
        "rmse": float(np.mean(rmses)),
        "directional_accuracy": float(np.mean(direction_correct)),
        "band_coverage_80": float(np.mean(in_band)),  # should be ~0.8 for 10-90 quantiles
        "n_windows": len(maes),
    }
