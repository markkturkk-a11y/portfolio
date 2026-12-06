"""Warmup helpers: timeframe parsing, effective_start computation, soft-degradation.

Pure-python — no Nautilus / no DB. Covered by unit tests in
``tests/test_backtest_warmup.py``.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

log = logging.getLogger(__name__)


# Approximate seconds-per-bar for each timeframe label we accept in YAML.
# We deliberately use 24h for D1; calendar weeks/months are not supported here —
# add explicit cases if a strategy ever asks for W1/MN1.
_TIMEFRAME_SECONDS: dict[str, int] = {
    "M1": 60,
    "M5": 5 * 60,
    "M15": 15 * 60,
    "M30": 30 * 60,
    "H1": 60 * 60,
    "H4": 4 * 60 * 60,
    "D1": 24 * 60 * 60,
}


def timeframe_seconds(label: str) -> int:
    """Seconds-per-bar for a timeframe label like 'M5' or 'H4'."""
    if label not in _TIMEFRAME_SECONDS:
        raise ValueError(
            f"unsupported timeframe '{label}'. Supported: {sorted(_TIMEFRAME_SECONDS)}"
        )
    return _TIMEFRAME_SECONDS[label]


def largest_timeframe(timeframes: list[str]) -> str:
    """Return the timeframe with the largest seconds-per-bar from the list."""
    if not timeframes:
        raise ValueError("at least one timeframe required")
    return max(timeframes, key=timeframe_seconds)


@dataclass(frozen=True)
class WarmupPlan:
    """Result of resolving warmup_bars against the configured timeframes."""

    requested_bars: int                    # what was asked for
    largest_tf: str                        # which TF we measure against
    warmup_window: timedelta               # bars × tf_seconds
    effective_start: datetime              # data.start − warmup_window
    nominal_start: datetime                # original data.start
    mode: str                              # 'disabled' | 'fixed' | 'auto'

    def as_jsonable(self) -> dict:
        return {
            "requested_bars": self.requested_bars,
            "largest_tf": self.largest_tf,
            "warmup_window_seconds": int(self.warmup_window.total_seconds()),
            "effective_start": self.effective_start.isoformat(),
            "nominal_start": self.nominal_start.isoformat(),
            "mode": self.mode,
        }


def compute_warmup_plan(
    *,
    nominal_start: datetime,
    timeframes: list[str],
    warmup_bars: int | str | None,
    auto_resolver=None,
) -> WarmupPlan:
    """Resolve config.warmup_bars into a concrete WarmupPlan.

    Args:
        nominal_start: ``data.start`` from YAML, tz-aware.
        timeframes: ``data.timeframes`` (e.g. ``["M5", "H1"]``).
        warmup_bars: literal value from config — None | int | 'auto'.
        auto_resolver: callable returning int when ``warmup_bars == 'auto'``.
            Typically wired to ``strategy.warmup_bars_required()``.
    """
    if nominal_start.tzinfo is None:
        nominal_start = nominal_start.replace(tzinfo=UTC)

    largest_tf = largest_timeframe(timeframes)
    tf_seconds = timeframe_seconds(largest_tf)

    if warmup_bars is None:
        return WarmupPlan(
            requested_bars=0,
            largest_tf=largest_tf,
            warmup_window=timedelta(0),
            effective_start=nominal_start,
            nominal_start=nominal_start,
            mode="disabled",
        )

    if isinstance(warmup_bars, int):
        bars = warmup_bars
        mode = "fixed"
    elif warmup_bars == "auto":
        if auto_resolver is None:
            raise RuntimeError(
                "warmup_bars='auto' requires auto_resolver "
                "(typically strategy.warmup_bars_required)"
            )
        bars = max(0, int(auto_resolver()))
        mode = "auto"
    else:
        raise ValueError(f"unexpected warmup_bars value: {warmup_bars!r}")

    if bars == 0:
        return WarmupPlan(
            requested_bars=0,
            largest_tf=largest_tf,
            warmup_window=timedelta(0),
            effective_start=nominal_start,
            nominal_start=nominal_start,
            mode=mode,
        )

    warmup_window = timedelta(seconds=bars * tf_seconds)
    return WarmupPlan(
        requested_bars=bars,
        largest_tf=largest_tf,
        warmup_window=warmup_window,
        effective_start=nominal_start - warmup_window,
        nominal_start=nominal_start,
        mode=mode,
    )


def soft_degrade_against_catalog(
    plan: WarmupPlan,
    *,
    catalog_earliest: datetime | None,
) -> WarmupPlan:
    """If the catalog has no data as far back as plan.effective_start, return a
    new plan whose effective_start is clamped to what the catalog actually has.

    The mode is preserved so the runner can still record ``warmup_info`` with
    the original request; ``requested_bars`` is unchanged but ``warmup_window``
    is shrunk so that downstream code can read the achieved warmup.
    """
    if catalog_earliest is None:
        log.warning(
            "warmup: catalog appears empty for the requested instrument; "
            "skipping warmup (effective_start = nominal_start)"
        )
        return WarmupPlan(
            requested_bars=plan.requested_bars,
            largest_tf=plan.largest_tf,
            warmup_window=timedelta(0),
            effective_start=plan.nominal_start,
            nominal_start=plan.nominal_start,
            mode=plan.mode,
        )

    if catalog_earliest.tzinfo is None:
        catalog_earliest = catalog_earliest.replace(tzinfo=UTC)

    if catalog_earliest <= plan.effective_start:
        return plan  # full warmup available

    if catalog_earliest >= plan.nominal_start:
        log.warning(
            "warmup: catalog data starts at %s (>= data.start %s); no warmup possible. "
            "Falling back to classic warmup (indicators will initialize during the trading window)",
            catalog_earliest, plan.nominal_start,
        )
        return WarmupPlan(
            requested_bars=plan.requested_bars,
            largest_tf=plan.largest_tf,
            warmup_window=timedelta(0),
            effective_start=plan.nominal_start,
            nominal_start=plan.nominal_start,
            mode=plan.mode,
        )

    log.warning(
        "warmup: requested window starts at %s but catalog has data only from %s; "
        "shrinking warmup to available range",
        plan.effective_start, catalog_earliest,
    )
    return WarmupPlan(
        requested_bars=plan.requested_bars,
        largest_tf=plan.largest_tf,
        warmup_window=plan.nominal_start - catalog_earliest,
        effective_start=catalog_earliest,
        nominal_start=plan.nominal_start,
        mode=plan.mode,
    )
