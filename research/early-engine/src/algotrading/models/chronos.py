from __future__ import annotations

from collections import OrderedDict

import numpy as np
import torch
from chronos import BaseChronosPipeline

from .base import BasePredictor, Forecast


class ChronosPredictor(BasePredictor):
    """Chronos-2 time series forecasting model."""

    def __init__(self, model_name: str = "amazon/chronos-2", cache_size: int = 2000):
        self._model_name = model_name
        self._cache_size = cache_size

        if torch.backends.mps.is_available():
            self._device = "mps"
        elif torch.cuda.is_available():
            self._device = "cuda"
        else:
            self._device = "cpu"

        self._pipeline = BaseChronosPipeline.from_pretrained(
            model_name, device_map=self._device
        )
        self._cache: OrderedDict[int, Forecast] = OrderedDict()
        self.call_count = 0

    @property
    def name(self) -> str:
        return f"chronos:{self._model_name}"

    def predict(self, context: np.ndarray, horizon: int) -> Forecast:
        cache_key = hash((tuple(np.round(context[-200:], 6)), horizon))
        if cache_key in self._cache:
            self._cache.move_to_end(cache_key)
            return self._cache[cache_key]

        ctx = torch.tensor(context, dtype=torch.float32).unsqueeze(0).unsqueeze(0)
        with torch.no_grad():
            quantiles, mean = self._pipeline.predict_quantiles(
                ctx,
                prediction_length=horizon,
                quantile_levels=[0.1, 0.5, 0.9],
            )
        q = quantiles[0][0].numpy()
        forecast = Forecast(median=q[:, 1], lower=q[:, 0], upper=q[:, 2])

        self.call_count += 1
        if len(self._cache) >= self._cache_size:
            self._cache.popitem(last=False)
        self._cache[cache_key] = forecast
        return forecast
