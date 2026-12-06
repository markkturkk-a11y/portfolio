"""Pydantic v2 schema for the platform YAML config.

The same file describes both backtest and live runs. Live-only sections are validated
only when ``mode == 'live'`` is requested at the runner.
"""

from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class StrategyConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    name: str | None = Field(default=None, description="dotted path 'module.Class' (legacy)")
    s3_source: str | None = Field(default=None, description="s3:// URI of the .py file")
    class_: str | None = Field(default=None, alias="class", description="class name inside s3_source")
    git_sha: str | None = None


class MLDebugConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    heavy_max_bytes: int = 50_000_000
    sample_rate: float = Field(default=1.0, ge=0.0, le=1.0)


class MLConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    predictor: str | None = Field(default=None, description="dotted path 'module.Class'")
    s3_weights: str | None = None
    inference_seed: int | None = None
    debug: MLDebugConfig = Field(default_factory=MLDebugConfig)


class FillModelConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    prob_slippage: float = 0.0


class VenueConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    leverage: int = 30
    starting_balance: float = 100_000
    fill_model: FillModelConfig = Field(default_factory=FillModelConfig)
    spread_markup_pips: float = 0.0


class DataConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    symbol: str
    timeframes: list[str] = Field(default_factory=lambda: ["M5"])
    start: date | None = None  # backtest only
    end: date | None = None    # backtest only
    # Warmup: how many bars BEFORE start to load so indicators initialize
    # transparently. Three forms:
    #   None  → disabled (legacy behavior, indicators warm up inside [start, end])
    #   int   → fixed number of bars of the largest declared timeframe
    #   "auto" → ask the strategy via BaseFXStrategy.warmup_bars_required()
    warmup_bars: int | str | None = None

    @field_validator("symbol")
    @classmethod
    def upper(cls, v: str) -> str:
        return v.upper()

    @field_validator("warmup_bars")
    @classmethod
    def _check_warmup(cls, v):
        if v is None:
            return v
        if isinstance(v, int):
            if v < 0:
                raise ValueError("warmup_bars must be >= 0")
            return v
        if isinstance(v, str):
            if v != "auto":
                raise ValueError("warmup_bars string must be 'auto'")
            return v
        raise ValueError("warmup_bars must be None, an int, or 'auto'")


class TelegramConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    predictions_chat: int | str | None = None
    orders_chat: int | str | None = None
    closes_chat: int | str | None = None
    digest_chat: int | str | None = None
    digest_cron: str = "0 9 * * *"


class BybitConfig(BaseModel):
    """Bybit live-trading selection. The actual API creds live (encrypted) on a
    BybitAccount row; here we only say which account / environment to use."""

    model_config = ConfigDict(extra="forbid")

    account_id: str | None = None
    # When account_id is omitted the runner reserves any free account of this
    # environment. testnet = separate sandbox; demo = simulated funds on mainnet
    # infra; mainnet = real funds.
    environment: Literal["testnet", "demo", "mainnet"] = "demo"
    product_type: Literal["spot", "linear", "inverse", "option"] = "linear"


class LiveConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")

    duration_hours: float = 1.0
    mt5_account_id: str | None = None
    bybit: BybitConfig | None = None
    telegram: TelegramConfig = Field(default_factory=TelegramConfig)


class RunConfig(BaseModel):
    """Top-level config object."""

    model_config = ConfigDict(extra="forbid")

    strategy: StrategyConfig
    ml: MLConfig = Field(default_factory=MLConfig)
    params: dict = Field(default_factory=dict)
    data: DataConfig
    venue: VenueConfig = Field(default_factory=VenueConfig)
    live: LiveConfig | None = None

    def require_live(self) -> LiveConfig:
        if self.live is None:
            raise ValueError("live: section is required for live mode")
        return self.live

    def require_backtest_dates(self) -> tuple[date, date]:
        if self.data.start is None or self.data.end is None:
            raise ValueError("data.start and data.end are required for backtest mode")
        return self.data.start, self.data.end


SupportedMode = Literal["backtest", "live", "wfa", "optimize"]
