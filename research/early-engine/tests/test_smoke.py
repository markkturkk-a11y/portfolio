"""Smoke tests — verify the pipeline works end-to-end without GPU model."""

import json
import numpy as np
import pandas as pd
import pytest
from pathlib import Path

from algotrading.data.loader import load_csv, load_asset_data
from algotrading.data.features import add_atr
from algotrading.models.base import BasePredictor, Forecast
from algotrading.strategy.base import BaseStrategy, Signal, SignalDirection
from algotrading.backtest.engine import run_backtest
from algotrading.backtest.metrics import compute_metrics
from algotrading.experiment.registry import (
    load_registry, save_registry, next_experiment_id, create_entry,
)
from algotrading.experiment.runner import hash_config
from algotrading.experiment import registry
from algotrading.experiment.summary import generate_summary


# Public copy: the broker price files are not published. The tests that read them now
# read synthetic files with the same column layout, written by the fixture below.
H1_FILE = "EURUSD_H1_synthetic.csv"
D1_FILE = "EURUSD_D1_synthetic.csv"
W1_FILE = "EURUSD_W1_synthetic.csv"


def _random_walk_ohlc(index: pd.DatetimeIndex, seed: int) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    close = 1.10 * np.exp(np.cumsum(rng.normal(0, 0.002, len(index))))
    open_ = np.r_[close[0], close[:-1]]
    spread = np.abs(rng.normal(0, 0.001, len(index)))
    return pd.DataFrame(
        {
            "Open": open_,
            "High": np.maximum(open_, close) + spread,
            "Low": np.minimum(open_, close) - spread,
            "Close": close,
            "Volume": rng.integers(100, 1000, len(index)),
        },
        index=pd.Index(index, name="Date"),
    )


@pytest.fixture(scope="module")
def DATA_DIR(tmp_path_factory):
    d = tmp_path_factory.mktemp("data")
    # 6-hour bars stand in for H1 to keep the run short; the engine does not care about the bar size.
    _random_walk_ohlc(pd.date_range("2023-05-01", "2025-12-31", freq="6h"), 1).to_csv(d / H1_FILE)
    _random_walk_ohlc(pd.date_range("2020-01-01", "2025-12-31", freq="D"), 2).to_csv(d / D1_FILE)
    _random_walk_ohlc(pd.date_range("2015-01-05", "2025-12-29", freq="W-MON"), 3).to_csv(d / W1_FILE)
    return d


class AlternatingTestStrategy(BaseStrategy):
    """Test-only stand-in for the withheld strategy: every signal flips direction,
    with a stop and target two ATRs away. It exists to drive the engine, not to trade."""

    def __init__(self):
        self._long = False

    @property
    def name(self) -> str:
        return "alternating_test"

    def on_bar(self, market_state: dict) -> Signal:
        atr = market_state.get("atr")
        if atr is None or not np.isfinite(atr) or atr <= 0:
            return Signal(SignalDirection.HOLD)
        self._long = not self._long
        close = market_state["close"]
        if self._long:
            return Signal(SignalDirection.BUY, stop_loss=close - 2 * atr, take_profit=close + 2 * atr, size=1000)
        return Signal(SignalDirection.SELL, stop_loss=close + 2 * atr, take_profit=close - 2 * atr, size=1000)


# ── Fake predictor for testing (no GPU needed) ──

class FakePredictor(BasePredictor):
    """Returns flat forecast — price stays the same."""

    @property
    def name(self) -> str:
        return "fake"

    def predict(self, context: np.ndarray, horizon: int) -> Forecast:
        last = context[-1]
        return Forecast(
            median=np.full(horizon, last),
            lower=np.full(horizon, last - 0.001),
            upper=np.full(horizon, last + 0.001),
        )


# ── Tests ──

class TestDataLoading:
    def test_load_csv(self, DATA_DIR):
        path = DATA_DIR / H1_FILE
        df = load_csv(path)
        assert isinstance(df, pd.DataFrame)
        assert "close" in df.columns
        assert len(df) > 0
        assert df.index.name == "Date"

    def test_load_asset_data(self, DATA_DIR):
        data = load_asset_data(DATA_DIR, {"h1": H1_FILE})
        assert "h1" in data
        assert len(data["h1"]) > 0

    def test_add_atr(self, DATA_DIR):
        df = load_csv(DATA_DIR / H1_FILE)
        df = add_atr(df)
        assert "atr" in df.columns
        assert df["atr"].notna().all()


class TestModels:
    def test_forecast_dataclass(self):
        f = Forecast(
            median=np.array([1.0, 1.1, 1.2]),
            lower=np.array([0.9, 1.0, 1.1]),
            upper=np.array([1.1, 1.2, 1.3]),
        )
        assert f.horizon == 3
        assert f.slope == pytest.approx(0.2)
        assert f.direction() == "bull"
        assert f.direction(threshold=0.5) == "neutral"

    def test_fake_predictor(self):
        pred = FakePredictor()
        ctx = np.array([1.0, 1.1, 1.2, 1.3, 1.4])
        f = pred.predict(ctx, horizon=5)
        assert f.horizon == 5
        assert f.median[0] == pytest.approx(1.4)


class TestStrategy:
    def test_signal_hold(self):
        s = Signal(SignalDirection.HOLD)
        assert s.direction == SignalDirection.HOLD
        assert s.stop_loss is None

    def test_signal_buy(self):
        s = Signal(SignalDirection.BUY, stop_loss=1.05, take_profit=1.15, size=1000)
        assert s.direction == SignalDirection.BUY
        assert s.size == 1000


class TestBacktest:
    """Integration test — runs a real backtest with fake predictor."""

    def test_full_pipeline(self, DATA_DIR):
        data = load_asset_data(DATA_DIR, {"h1": H1_FILE, "d1": D1_FILE, "w1": W1_FILE})
        h1 = add_atr(data["h1"])
        # Use only first 500 bars for speed
        h1_short = h1.iloc[:500].copy()

        strategy = AlternatingTestStrategy()

        results = run_backtest(
            strategy=strategy,
            h1=h1_short,
            d1=data["d1"],
            w1=data["w1"],
            initial_cash=10_000,
        )

        assert "metrics" in results
        assert "equity_curve" in results
        assert results["metrics"]["initial_cash"] == 10_000
        assert results["metrics"]["final_value"] > 0

        # Extra metrics
        extra = compute_metrics(results["equity_curve"], results["trade_results"])
        assert "max_drawdown_pct" in extra


class TestSharpeDefinition:
    """Added for the public copy. It pins down how this engine's "sharpe" was computed:
    backtrader's SharpeRatio analyzer with its default timeframe (years), i.e. the mean of
    calendar-year returns divided by their (population) standard deviation, with no
    annualisation. Over a backtest of two or three years, that rests on two or three numbers."""

    def test_sharpe_is_computed_from_calendar_year_returns(self, DATA_DIR):
        data = load_asset_data(DATA_DIR, {"h1": H1_FILE, "d1": D1_FILE, "w1": W1_FILE})
        h1 = add_atr(data["h1"])
        results = run_backtest(
            strategy=AlternatingTestStrategy(),
            h1=h1, d1=data["d1"], w1=data["w1"], initial_cash=10_000,
        )
        equity = pd.Series(
            [e for _, e in results["equity_curve"]],
            index=pd.DatetimeIndex([t for t, _ in results["equity_curve"]]),
        )
        year_end = equity.groupby(equity.index.year).last()
        assert list(year_end.index) == [2023, 2024, 2025]
        yearly = year_end.to_numpy() / np.r_[10_000, year_end.to_numpy()[:-1]] - 1
        assert results["metrics"]["sharpe"] == pytest.approx(yearly.mean() / yearly.std(ddof=0), rel=1e-9)


class TestExperimentRegistry:
    def test_next_id_empty(self):
        assert next_experiment_id([]) == "exp_001"

    def test_next_id_existing(self):
        reg = [{"id": "exp_001"}, {"id": "exp_002"}]
        assert next_experiment_id(reg) == "exp_003"

    def test_create_entry(self):
        entry = create_entry([], "test hypothesis", {"model": {"name": "fake"}}, "abc123")
        assert entry["id"] == "exp_001"
        assert entry["status"] == "running"
        assert entry["hypothesis"] == "test hypothesis"

    def test_hash_config_deterministic(self):
        cfg = {"model": {"name": "chronos"}, "strategy": {"params": {"rr": 2.0}}}
        h1 = hash_config(cfg)
        h2 = hash_config(cfg)
        assert h1 == h2

    def test_hash_config_different(self):
        cfg1 = {"model": {"name": "chronos"}, "rr": 2.0}
        cfg2 = {"model": {"name": "chronos"}, "rr": 3.0}
        assert hash_config(cfg1) != hash_config(cfg2)

    def test_generate_summary_empty(self, tmp_path, monkeypatch):
        # Public copy: point the registry at an empty folder. In the private repository this
        # test read the real registry, which held exp_001, so it failed there (13 passed, 1 failed).
        monkeypatch.setattr(registry, "REGISTRY_PATH", tmp_path / "registry.json")
        md = generate_summary()
        assert "No experiments" in md
