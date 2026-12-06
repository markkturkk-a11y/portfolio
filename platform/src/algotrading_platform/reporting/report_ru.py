"""Russian-language Markdown backtest report.

This module builds a short report in Russian that can be attached to a PR or an
experiment registry. Its content matches what `algotrading_ml/.../experiment/reports.py`
wrote in the early engine (`algotrading_ml`, published as `research/early-engine`),
translated and extended for this platform's metrics.

Использование::

    from algotrading_platform.reporting.report_ru import write_report_md
    write_report_md(
        run_id=run_id,
        cfg=cfg,
        metrics=metrics,
        out_path=Path("reports") / str(run_id) / "report.md",
    )
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any

_DASH = "—"


def _fmt(value: Any, fmt: str = "", fallback: str = _DASH) -> str:
    if value is None:
        return fallback
    try:
        if isinstance(value, float) and not (value == value):  # NaN
            return fallback
    except Exception:
        pass
    try:
        return f"{value:{fmt}}"
    except (TypeError, ValueError):
        return str(value)


def _fmt_pct(value: Any, fallback: str = _DASH) -> str:
    if value is None:
        return fallback
    try:
        return f"{float(value) * 100:.2f}%"
    except (TypeError, ValueError):
        return fallback


def _fmt_money(value: Any, fallback: str = _DASH) -> str:
    if value is None:
        return fallback
    try:
        v = float(value)
    except (TypeError, ValueError):
        return fallback
    sign = "+" if v >= 0 else ""
    return f"{sign}{v:,.2f}$"


def render_report_md(
    *,
    run_id: str,
    cfg: dict,
    metrics: dict,
    started_at: datetime | None = None,
    ended_at: datetime | None = None,
    hypothesis: str | None = None,
    conclusion: str | None = None,
) -> str:
    """Сформировать тело Markdown-отчёта.

    Args:
        run_id: UUID прогона (как из `runs.run_id`)
        cfg: dict вида cfg.model_dump() — секция config_yaml
        metrics: dict из `runs.metrics` (включает trade_stats, drawdown_stats,
            forecast_accuracy, warmup_info — добавляются runner'ом)
        started_at / ended_at: даты прогона (опц.)
        hypothesis: hypothesis text: what the run was testing (optional, from YAML or CLI)
        conclusion: вывод по результату (опц., вписывается потом в registry)
    """
    strategy = cfg.get("strategy", {}) or {}
    data = cfg.get("data", {}) or {}
    venue = cfg.get("venue", {}) or {}
    ml = cfg.get("ml", {}) or {}
    params = cfg.get("params", {}) or {}

    lines: list[str] = []

    # ─── Header ───────────────────────────────────────────────────────────
    lines += [
        f"# Отчёт по бэктесту — `{run_id}`",
        "",
        f"**Стратегия:** `{strategy.get('name', _DASH)}`  ",
        f"**Символ:** {data.get('symbol', _DASH)}  ",
        f"**Таймфреймы:** {', '.join(data.get('timeframes', [])) or _DASH}  ",
        f"**Период:** {data.get('start', _DASH)} — {data.get('end', _DASH)}  ",
    ]
    if started_at:
        lines.append(f"**Старт прогона:** {started_at.isoformat(timespec='seconds')}  ")
    if ended_at:
        lines.append(f"**Конец прогона:** {ended_at.isoformat(timespec='seconds')}  ")
    if strategy.get("git_sha"):
        lines.append(f"**Git SHA:** `{strategy['git_sha']}`  ")
    lines.append("")

    if hypothesis:
        lines += ["## Гипотеза", "", hypothesis, ""]

    # ─── Сводка результатов ───────────────────────────────────────────────
    starting = venue.get("starting_balance")
    ending = metrics.get("ending_balance") or metrics.get("final_value")
    net_pnl = None
    if starting is not None and ending is not None:
        try:
            net_pnl = float(ending) - float(starting)
        except (TypeError, ValueError):
            net_pnl = None

    sharpe = metrics.get("sharpe") or metrics.get("Sharpe Ratio (252 days)")
    sortino = metrics.get("sortino") or metrics.get("Sortino Ratio (252 days)")

    # max_drawdown in our metrics arrives as a negative fraction (-0.265),
    # while the early engine's max_drawdown_pct is a positive %. Show both formats.
    max_dd = metrics.get("max_drawdown")
    max_dd_pct_alt = metrics.get("max_drawdown_pct")

    ts_block = metrics.get("trade_stats") or {}
    pf = (
        metrics.get("profit_factor")
        or ts_block.get("profit_factor")
        or metrics.get("Profit Factor")
    )

    lines += [
        "## Сводка",
        "",
        "| Метрика | Значение |",
        "|---------|----------|",
        f"| Чистый P&L | {_fmt_money(net_pnl or metrics.get('net_pnl'))} |",
        f"| Начальный баланс | {_fmt_money(starting) if starting is not None else _DASH} |",
        f"| Финальный баланс | {_fmt_money(ending) if ending is not None else _DASH} |",
        f"| Совокупная доходность | {_fmt_pct(metrics.get('total_return'))} |",
        f"| Sharpe (255 дней) | {_fmt(sharpe, '.3f')} |",
        f"| Sortino | {_fmt(sortino, '.3f')} |",
        f"| Profit Factor | {_fmt(pf, '.3f')} |",
        f"| Макс. просадка (доля от пика) | {_fmt(max_dd, '.4f')} |",
        f"| Макс. просадка (%) | {_fmt(max_dd_pct_alt, '.2f')+ '%' if max_dd_pct_alt is not None else _DASH} |",
        f"| Сред. просадка (%) | {_fmt(metrics.get('avg_drawdown_pct'), '.2f') + '%' if metrics.get('avg_drawdown_pct') is not None else _DASH} |",
        "",
    ]

    # ─── Trades (the extended block from the early engine) ─────────────────────────────────
    ts = metrics.get("trade_stats") or {}
    if ts:
        lines += [
            "## Статистика по сделкам",
            "",
            "| Метрика | Значение |",
            "|---------|----------|",
            f"| Всего сделок | {ts.get('total_trades', 0)} |",
            f"| Прибыльных / Убыточных | {ts.get('won', 0)} / {ts.get('lost', 0)} |",
            f"| Win rate | {_fmt_pct(ts.get('win_rate'))} |",
            f"| Средняя прибыль на winner | {_fmt_money(ts.get('avg_win'))} |",
            f"| Средний убыток на loser | {_fmt_money(ts.get('avg_loss'))} |",
            f"| Лучшая сделка | {_fmt_money(ts.get('best_trade'))} |",
            f"| Худшая сделка | {_fmt_money(ts.get('worst_trade'))} |",
            f"| Макс. серия побед | {ts.get('win_streak_max', 0)} |",
            f"| Макс. серия поражений | {ts.get('loss_streak_max', 0)} |",
            f"| Expectancy (мат. ожидание на сделку) | {_fmt_money(ts.get('expectancy'))} |",
            "",
        ]
    else:
        # Fallback на raw fields из движка
        fills = metrics.get("fills")
        positions = metrics.get("positions")
        if fills is not None or positions is not None:
            lines += [
                "## Сделки",
                "",
                f"- **Сделок (fills):** {fills if fills is not None else _DASH}",
                f"- **Закрытых позиций:** {positions if positions is not None else _DASH}",
                "",
            ]

    # ─── Точность прогноза (для ML-стратегий) ─────────────────────────────
    fa = metrics.get("forecast_accuracy") or {}
    if fa:
        lines += [
            "## Качество прогноза модели",
            "",
            "| Метрика | Значение |",
            "|---------|----------|",
            f"| MAE | {_fmt(fa.get('mae'), '.6f')} |",
            f"| RMSE | {_fmt(fa.get('rmse'), '.6f')} |",
            f"| Directional accuracy | {_fmt_pct(fa.get('directional_accuracy'))} |",
            f"| Покрытие доверительным интервалом | {_fmt_pct(fa.get('band_coverage'))} |",
            f"| Точек оценки | {fa.get('n_windows', 0)} |",
            "",
        ]

    # ─── Прогрев индикаторов ──────────────────────────────────────────────
    wi = metrics.get("warmup_info") or {}
    if wi:
        lines += [
            "## Прогрев индикаторов",
            "",
            f"- **Режим:** `{wi.get('mode', _DASH)}`",
            f"- **Запрошено баров:** {wi.get('requested_bars', 0)}",
            f"- **Старший таймфрейм:** {wi.get('largest_tf', _DASH)}",
            f"- **Длительность окна:** {wi.get('warmup_window_seconds', 0) // 60} минут",
            f"- **Эффективное начало:** {wi.get('effective_start', _DASH)}",
            f"- **Номинальное начало:** {wi.get('nominal_start', _DASH)}",
            "",
        ]

    # ─── Конфиг ───────────────────────────────────────────────────────────
    lines += [
        "## Параметры стратегии",
        "",
        "```yaml",
    ]
    for k, v in params.items():
        lines.append(f"{k}: {v}")
    lines += [
        "```",
        "",
        "## Биржа / комиссия",
        "",
        f"- **Плечо:** {venue.get('leverage', _DASH)}x",
        f"- **Стартовый баланс:** {_fmt_money(venue.get('starting_balance'))}",
        f"- **Spread markup:** {venue.get('spread_markup_pips', _DASH)} pips",
        f"- **Slippage prob:** {(venue.get('fill_model') or {}).get('prob_slippage', _DASH)}",
        "",
    ]

    # ─── ML ───────────────────────────────────────────────────────────────
    if ml.get("enabled"):
        lines += [
            "## ML-предиктор",
            "",
            f"- **Класс:** `{ml.get('predictor', _DASH)}`",
            f"- **Веса:** `{ml.get('s3_weights', _DASH)}`",
            f"- **Seed:** {ml.get('inference_seed', _DASH)}",
            "",
        ]

    # ─── Заключение ───────────────────────────────────────────────────────
    if conclusion:
        lines += ["## Вывод", "", conclusion, ""]

    return "\n".join(lines).rstrip() + "\n"


def write_report_md(
    *,
    run_id: str,
    cfg: dict,
    metrics: dict,
    out_path: Path,
    started_at: datetime | None = None,
    ended_at: datetime | None = None,
    hypothesis: str | None = None,
    conclusion: str | None = None,
) -> Path:
    """Сформировать и записать отчёт в файл."""
    md = render_report_md(
        run_id=run_id, cfg=cfg, metrics=metrics,
        started_at=started_at, ended_at=ended_at,
        hypothesis=hypothesis, conclusion=conclusion,
    )
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(md, encoding="utf-8")
    return out_path
