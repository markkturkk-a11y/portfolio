"""Backtest runner.

Single command path:

    algoplat backtest --config configs/rsi_demo.yaml

What it does:
  1. Load + validate YAML config
  2. Resolve strategy class (and predictor class, if any)
  3. Build Nautilus BacktestEngine with FX venue
  4. Hand the strategy a configured InferenceRecorder so every predict() call lands in the DB
  5. Read QuoteTicks from the local Parquet catalog for the chosen symbol/range
  6. Run the engine
  7. Persist a Run row + portfolio metrics into local SQLite
  8. Generate a Russian Plotly dashboard + Markdown report under ./reports/<run_id>/

The function ``run_backtest(cfg)`` is exposed so tests can call it without
shelling out through the CLI.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from algotrading_platform.config.loader import config_hash
from algotrading_platform.config.schema import RunConfig
from algotrading_platform.data.catalog import CatalogManager
from algotrading_platform.ml.inference import InferenceRecorder
from algotrading_platform.ml.loader import load_weights
from algotrading_platform.ml.predictor import BaseMLPredictor, NullPredictor
from algotrading_platform.persistence.db import local_session
from algotrading_platform.persistence.models import Prediction, Run
from algotrading_platform.reporting.dashboard_ru import Trade, write_dashboard
from algotrading_platform.reporting.ml_metrics import (
    drawdown_stats,
    forecast_accuracy_from_records,
    trade_stats,
)
from algotrading_platform.reporting.report_ru import write_report_md
from algotrading_platform.runners.loading import resolve_class
from algotrading_platform.runners.warmup import (
    compute_warmup_plan,
    soft_degrade_against_catalog,
)

log = logging.getLogger(__name__)


def run_backtest(cfg: RunConfig, *, reports_dir: Path | None = None) -> dict[str, Any]:
    """Run a backtest and return a result dict (also written to local SQLite).

    Returns:
        ``{"run_id": str, "metrics": {...}, "report_path": "..."}``
    """
    reports_dir = reports_dir or Path.cwd() / "reports"
    run_id = uuid.uuid4()
    cfg_hash = config_hash(cfg)
    started = datetime.now(UTC)

    # 1) Insert a starting row up-front so partial failures are visible.
    with local_session() as s:
        s.add(Run(
            run_id=run_id,
            config_yaml=cfg.model_dump(mode="json"),
            config_hash=cfg_hash,
            strategy_name=cfg.strategy.name,
            strategy_sha=cfg.strategy.git_sha,
            ml_weights_uri=cfg.ml.s3_weights,
            symbol=cfg.data.symbol,
            timeframes=cfg.data.timeframes,
            mode="backtest",
            started_at=started,
            status="running",
            starting_balance=cfg.venue.starting_balance,
        ))

    try:
        result = _run_engine(cfg, run_id=run_id, reports_dir=reports_dir, started=started)
        status, stop_reason = "completed", None
    except Exception as e:
        log.exception("backtest failed")
        result = {"metrics": {}, "report_path": None, "ending_balance": None}
        status, stop_reason = "failed", str(e)[:200]

    ended = datetime.now(UTC)
    with local_session() as s:
        run = s.get(Run, run_id)
        run.ended_at = ended
        run.status = status
        run.stop_reason = stop_reason
        run.metrics = result["metrics"]
        run.ending_balance = result["ending_balance"]

    return {
        "run_id": str(run_id),
        "metrics": result["metrics"],
        "report_path": str(result["report_path"]) if result.get("report_path") else None,
        "status": status,
    }


def get_report_dir_name(*, started: datetime, strategy_class_or_name: Any, symbol: str, run_id: uuid.UUID) -> str:
    """Format report directory name: [Date]_[StrategyName]_[Symbol]_[ShortUUID]."""
    date_str = started.strftime("%Y%m%d")

    # Try resolving strategy class name
    if hasattr(strategy_class_or_name, "__name__"):
        strategy_name_clean = strategy_class_or_name.__name__
    elif isinstance(strategy_class_or_name, str):
        if ":" in strategy_class_or_name:
            strategy_name_clean = strategy_class_or_name.split(":")[-1]
        elif "." in strategy_class_or_name:
            strategy_name_clean = strategy_class_or_name.split(".")[-1]
        else:
            strategy_name_clean = strategy_class_or_name
    else:
        strategy_name_clean = str(strategy_class_or_name)

    symbol_clean = symbol.replace("/", "").replace("\\", "").replace(":", "")
    short_uuid = str(run_id).split("-")[0]
    return f"{date_str}_{strategy_name_clean}_{symbol_clean}_{short_uuid}"


def _run_engine(cfg: RunConfig, *, run_id: uuid.UUID, reports_dir: Path, started: datetime) -> dict[str, Any]:
    # Lazy imports keep `algoplat data fetch` etc. usable on machines without nautilus.
    from decimal import Decimal

    from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
    from nautilus_trader.backtest.models import FillModel
    from nautilus_trader.config import LoggingConfig
    from nautilus_trader.model.currencies import USD
    from nautilus_trader.model.enums import AccountType, OmsType
    from nautilus_trader.model.objects import Money

    catalog_mgr = CatalogManager()
    nautilus_catalog = catalog_mgr.get_nautilus_catalog()
    instruments = [i for i in nautilus_catalog.instruments() if cfg.data.symbol in str(i.id)]
    if not instruments:
        raise RuntimeError(f"no instrument for {cfg.data.symbol} in catalog. Run `algoplat data fetch` first.")
    instrument = instruments[0]

    # Data mode: FX is fed as quote ticks (engine aggregates bars internally);
    # crypto (Bybit) is fed as pre-built external bars stored in the catalog.
    use_bars = catalog_mgr.has_catalog_bars(str(instrument.id))

    engine = BacktestEngine(config=BacktestEngineConfig(
        trader_id="ALGOPLAT-001",
        logging=LoggingConfig(log_level="INFO"),
    ))

    # Balance currency: FX accounts settle in USD; crypto perps settle in their
    # quote currency (USDT/USDC). Use the instrument's quote currency for crypto.
    balance_ccy = instrument.quote_currency if use_bars else USD
    venue_id = instrument.id.venue
    engine.add_venue(
        venue=venue_id,
        oms_type=OmsType.HEDGING,
        account_type=AccountType.MARGIN,
        base_currency=balance_ccy,
        starting_balances=[Money(cfg.venue.starting_balance, balance_ccy)],
        default_leverage=Decimal(cfg.venue.leverage),
        fill_model=FillModel(prob_slippage=cfg.venue.fill_model.prob_slippage, random_seed=42),
    )
    engine.add_instrument(instrument)

    # Build strategy + predictor first — we need the strategy instance to resolve
    # warmup_bars='auto' via its warmup_bars_required() hook.
    StrategyCls = resolve_class(cfg.strategy.name)
    predictor = _build_predictor(cfg)
    weights_sha = None
    if cfg.ml.enabled and cfg.ml.s3_weights:
        loaded = load_weights(cfg.ml.s3_weights)
        predictor.load(str(loaded.local_path))
        weights_sha = loaded.sha256

    strategy = StrategyCls(_build_strategy_config(cfg, instrument))
    if cfg.ml.enabled:
        strategy.recorder = InferenceRecorder(
            run_id=run_id,
            predictor=predictor,
            persist=_local_persist,
            debug_cfg=cfg.ml.debug,
            weights_uri=cfg.ml.s3_weights,
            weights_sha256=weights_sha,
            s3_bucket_prefix=None,
        )
    else:
        strategy.recorder = None

    # Resolve warmup plan now that strategy exists.
    nominal_start = datetime.combine(cfg.data.start, datetime.min.time(), tzinfo=UTC)
    end_dt = datetime.combine(cfg.data.end, datetime.max.time(), tzinfo=UTC)
    plan = compute_warmup_plan(
        nominal_start=nominal_start,
        timeframes=cfg.data.timeframes,
        warmup_bars=cfg.data.warmup_bars,
        auto_resolver=strategy.warmup_bars_required,
    )

    # --- crypto / external-bar path ---------------------------------------
    if use_bars:
        bar_type_str = _external_bar_type(cfg, instrument)
        bars = nautilus_catalog.bars(
            bar_types=[bar_type_str],
            start=plan.effective_start,
            end=end_dt,
        )
        if not bars:
            raise RuntimeError(
                f"no bars for {bar_type_str} in [{plan.effective_start.date()}..{end_dt.date()}]. "
                f"Run `algoplat data fetch --source bybit` then `ingest`."
            )
        log.info("loading bars: %s — %d bars", bar_type_str, len(bars))
        engine.add_data(bars)

    # Probe the catalog to see how far back we can actually go and soft-degrade.
    if not use_bars and plan.requested_bars > 0:
        head: list[Any] = []
        try:
            head = nautilus_catalog.quote_ticks(
                instrument_ids=[str(instrument.id)],
                start=plan.effective_start,
                end=plan.nominal_start,
            )
        except Exception as e:
            log.warning("could not probe catalog for warmup data: %s", e)

        if head:
            log.info(
                "warmup: requested %d bars of %s before %s (window %s) — catalog has data, proceeding",
                plan.requested_bars, plan.largest_tf,
                plan.nominal_start.isoformat(), plan.warmup_window,
            )
        else:
            plan = soft_degrade_against_catalog(plan, catalog_earliest=None)

    log.info(
        "loading ticks: effective_start=%s nominal_start=%s end=%s mode=%s",
        plan.effective_start.isoformat(), nominal_start.isoformat(),
        end_dt.isoformat(), plan.mode,
    )

    # For long ranges (>6 months) load month-by-month to avoid OOM — 51 months
    # of EURUSD quote ticks is ~22 GB of QuoteTick objects in RAM. We feed the
    # engine a generator that yields one month at a time.
    span_days = (end_dt - plan.effective_start).days
    if use_bars:
        pass  # bars were already added above
    elif span_days > 180:
        from datetime import timedelta as _td

        def _month_chunks():
            cur = plan.effective_start.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
            while cur < end_dt:
                next_month = cur.replace(year=cur.year + (cur.month // 12), month=(cur.month % 12) + 1)
                chunk_start = max(cur, plan.effective_start)
                chunk_end = min(next_month - _td(microseconds=1), end_dt)
                t = nautilus_catalog.quote_ticks(
                    instrument_ids=[str(instrument.id)],
                    start=chunk_start,
                    end=chunk_end,
                )
                if t:
                    log.info(
                        "feeding chunk %s..%s: %d ticks",
                        chunk_start.date(), chunk_end.date(), len(t),
                    )
                    yield t
                cur = next_month

        engine.add_data_iterator(
            data_name=f"{instrument.id}-quote-ticks",
            generator=_month_chunks(),
        )
    else:
        ticks = nautilus_catalog.quote_ticks(
            instrument_ids=[str(instrument.id)],
            start=plan.effective_start,
            end=end_dt,
        )
        engine.add_data(ticks)

    engine.add_strategy(strategy)

    engine.run()

    metrics: dict[str, Any] = {}

    # Number of fills/orders from cache.
    try:
        metrics["fills"] = sum(1 for _ in engine.cache.orders() if _.is_closed)
        metrics["positions"] = len(engine.cache.positions_closed())
    except Exception:
        pass

    # ─── Closed positions with real timestamps for the dashboard and metrics ────
    closed_trades: list[Trade] = []
    trade_pnls: list[float] = []
    try:
        for pos in engine.cache.positions_closed():
            try:
                pnl = float(pos.realized_pnl.as_double())
                trade_pnls.append(pnl)
                closed_trades.append(Trade(
                    ts_opened=datetime.fromtimestamp(pos.ts_opened / 1e9, tz=UTC),
                    ts_closed=datetime.fromtimestamp(pos.ts_closed / 1e9, tz=UTC),
                    side="BUY" if str(pos.entry).upper().endswith("BUY") else "SELL",
                    avg_px_open=float(pos.avg_px_open),
                    avg_px_close=float(pos.avg_px_close),
                    realized_pnl=pnl,
                    quantity=float(pos.peak_qty.as_double()) if hasattr(pos.peak_qty, "as_double") else 0.0,
                ))
            except Exception:
                continue
    except Exception as e:
        log.warning("could not extract closed positions: %s", e)

    # ─── Per-trade stats ──────────────────────────────────────────────────
    if trade_pnls:
        ts_obj = trade_stats(trade_pnls)
        metrics["trade_stats"] = ts_obj.as_jsonable()
        metrics["win_rate"] = ts_obj.win_rate
        metrics["profit_factor"] = ts_obj.profit_factor
        metrics["expectancy"] = ts_obj.expectancy

    # ─── Equity curve + Sharpe from daily returns ────────────────────────
    starting = float(cfg.venue.starting_balance)
    metrics["net_pnl"] = sum(trade_pnls) if trade_pnls else 0.0
    metrics["ending_balance"] = starting + metrics["net_pnl"]
    metrics["total_return"] = metrics["net_pnl"] / starting if starting else 0.0

    if closed_trades:
        # Group P&L by close date → daily return
        daily_pnl: dict[str, float] = {}
        for t in closed_trades:
            day = t.ts_closed.date().isoformat()
            daily_pnl[day] = daily_pnl.get(day, 0.0) + t.realized_pnl

        # Equity at the end of each day
        sorted_days = sorted(daily_pnl)
        eq = starting
        equity_by_day: list[float] = []
        for d in sorted_days:
            eq += daily_pnl[d]
            equity_by_day.append(eq)

        # Daily returns on a dollar base: pnl/equity_at_start_of_day
        daily_returns: list[float] = []
        prev_eq = starting
        for d in sorted_days:
            r = daily_pnl[d] / prev_eq if prev_eq > 0 else 0.0
            daily_returns.append(r)
            prev_eq += daily_pnl[d]

        if daily_returns:
            import math
            mean_r = sum(daily_returns) / len(daily_returns)
            var = sum((r - mean_r) ** 2 for r in daily_returns) / len(daily_returns)
            std_r = math.sqrt(var)
            metrics["sharpe"] = (mean_r / std_r * math.sqrt(252)) if std_r > 0 else 0.0
            downside = [r for r in daily_returns if r < 0]
            if downside:
                d_mean = sum(downside) / len(downside)
                d_var = sum((r - d_mean) ** 2 for r in downside) / len(downside)
                d_std = math.sqrt(d_var)
                metrics["sortino"] = (mean_r / d_std * math.sqrt(252)) if d_std > 0 else 0.0
            else:
                metrics["sortino"] = 0.0
            metrics["n_periods"] = len(daily_returns)
        else:
            metrics["sharpe"] = 0.0
            metrics["sortino"] = 0.0

        # Drawdown from equity-by-day (not tick-by-tick)
        full_eq = [starting] + equity_by_day
        dd = drawdown_stats(full_eq)
        metrics["max_drawdown_pct"] = dd.max_drawdown_pct
        metrics["avg_drawdown_pct"] = dd.avg_drawdown_pct

    # Forecast accuracy — only if ML predictions were saved this run.
    try:
        with local_session() as s:
            from sqlalchemy import select
            preds = s.scalars(
                select(Prediction).where(Prediction.run_id == run_id)
            ).all()
            records = [
                {"features": p.features, "output": p.output} for p in preds
            ]
        fa = forecast_accuracy_from_records(records) if records else None
        if fa is not None:
            metrics["forecast_accuracy"] = fa.as_jsonable()
    except Exception as e:
        log.warning("could not compute forecast accuracy: %s", e)

    # Trace what warmup actually happened — readable from `runs.metrics` later.
    metrics["warmup_info"] = plan.as_jsonable()

    # If Nautilus manages it, override ending_balance with its value
    # (accounts for margin/commissions more precisely than the sum of realized_pnl).
    try:
        account = engine.portfolio.account(venue_id)
        if account is not None:
            metrics["ending_balance"] = float(account.balance_total().as_double())
            metrics["net_pnl"] = metrics["ending_balance"] - float(cfg.venue.starting_balance)
    except Exception:
        pass

    ending_balance = metrics.get("ending_balance")

    # ─── Russian Plotly dashboard (replaces QuantStats HTML) ─────────────
    report_dir_name = get_report_dir_name(
        started=started,
        strategy_class_or_name=StrategyCls,
        symbol=cfg.data.symbol,
        run_id=run_id,
    )

    report_path = reports_dir / report_dir_name / "dashboard.html"
    try:
        write_dashboard(
            out_path=report_path,
            trades=closed_trades,
            starting_balance=float(cfg.venue.starting_balance),
            metrics=metrics,
            title=f"{cfg.strategy.name} · {cfg.data.symbol} · {cfg.data.start} → {cfg.data.end}",
        )
    except Exception as e:
        log.warning("could not render dashboard: %s", e)
        report_path = None

    # Russian Markdown report.
    md_path = reports_dir / report_dir_name / "report.md"
    try:
        write_report_md(
            run_id=str(run_id),
            cfg=cfg.model_dump(mode="json"),
            metrics=metrics,
            out_path=md_path,
        )
    except Exception as e:
        log.warning("could not render russian report: %s", e)

    engine.dispose()
    return {"metrics": metrics, "report_path": report_path, "ending_balance": ending_balance}


def _build_predictor(cfg: RunConfig) -> BaseMLPredictor:
    if not cfg.ml.enabled or cfg.ml.predictor is None:
        return NullPredictor()
    PredCls = resolve_class(cfg.ml.predictor)
    return PredCls()


_TF_TO_NAUTILUS = {
    "M1": "1-MINUTE", "M5": "5-MINUTE", "M15": "15-MINUTE", "M30": "30-MINUTE",
    "H1": "1-HOUR", "H4": "4-HOUR", "D1": "1-DAY",
}


def _is_external_bars(instrument) -> bool:
    """Crypto (Bybit) is ingested as pre-built LAST-EXTERNAL bars; FX is INTERNAL
    bars aggregated from quote ticks."""
    return str(instrument.id.venue) == "BYBIT"


def _external_bar_type(cfg: RunConfig, instrument) -> str:
    nt_tf = _TF_TO_NAUTILUS.get(cfg.data.timeframes[0], cfg.data.timeframes[0])
    return f"{instrument.id}-{nt_tf}-LAST-EXTERNAL"


def _build_strategy_config(cfg: RunConfig, instrument) -> Any:
    """Construct the strategy's StrategyConfig instance.

    Convention: the strategy module exposes a top-level Config class named
    ``<StrategyName>Config`` and accepts ``instrument_id`` + ``bar_type`` plus
    arbitrary ``params`` from the YAML.
    """
    StrategyCls = resolve_class(cfg.strategy.name)
    cfg_attr = getattr(StrategyCls, "Config", None) or resolve_class(cfg.strategy.name + "Config")
    if _is_external_bars(instrument):
        bar_type = _external_bar_type(cfg, instrument)
    else:
        nt_tf = _TF_TO_NAUTILUS.get(cfg.data.timeframes[0], cfg.data.timeframes[0])
        bar_type = f"{instrument.id}-{nt_tf}-MID-INTERNAL"
    return cfg_attr(
        instrument_id=instrument.id,
        bar_type=bar_type,
        **cfg.params,
    )


def _local_persist(record: dict[str, Any]) -> None:
    """Write a Prediction row to the local SQLite. Used as the InferenceRecorder.persist."""
    with local_session() as s:
        s.add(Prediction(**record))
