"""Unit tests for the cron-style param-recalc hook on BaseFXStrategy.

Nautilus' ``Strategy`` base is a Cython ``Component`` with non-writable slots,
so we cannot cheaply bypass its ``__init__``. Instead we exercise the recalc
plumbing by invoking ``BaseFXStrategy``'s methods (unbound) against a tiny
duck-typed stand-in. This runs the exact code paths — timer arming and callback
dispatch — without spinning up a full engine.

The clock semantics (sim time in backtest, wall-clock in live) are Nautilus'
responsibility; we only verify that we arm the timer and dispatch the override.
"""

from __future__ import annotations

from datetime import timedelta
from types import SimpleNamespace

from nautilus_trader.model.identifiers import InstrumentId

from algotrading_platform.strategies.base import BaseFXConfig, BaseFXStrategy


class _FakeClock:
    """Records set_timer calls and lets a test fire the callback manually."""

    def __init__(self) -> None:
        self.timers: list[dict] = []

    def set_timer(self, *, name, interval, callback, **kwargs):
        self.timers.append({"name": name, "interval": interval, "callback": callback})


class _NullLog:
    def info(self, *a, **k):
        pass

    def error(self, *a, **k):
        pass


def _make_stub(*, recalc_interval_secs=None, recalc_impl=None):
    """A stand-in exposing exactly what the recalc methods touch."""
    calls = {"n": 0}

    def recalc(self):
        calls["n"] += 1
        if recalc_impl is not None:
            recalc_impl()

    stub = SimpleNamespace(
        config=SimpleNamespace(recalc_interval_secs=recalc_interval_secs),
        clock=_FakeClock(),
        log=_NullLog(),
        RECALC_TIMER_NAME=BaseFXStrategy.RECALC_TIMER_NAME,
    )
    # Bind the real BaseFXStrategy methods to the stub.
    stub.recalc_params = recalc.__get__(stub)
    stub._register_recalc_timer = BaseFXStrategy._register_recalc_timer.__get__(stub)
    stub._on_recalc_timer = BaseFXStrategy._on_recalc_timer.__get__(stub)
    return stub, calls


# ===== config field =========================================================

def _cfg(**over) -> BaseFXConfig:
    base = dict(
        instrument_id=InstrumentId.from_str("EUR/USD.SIM"),
        bar_type="EUR/USD.SIM-1-MINUTE-BID-INTERNAL",
    )
    base.update(over)
    return BaseFXConfig(**base)


def test_recalc_interval_defaults_none():
    assert _cfg().recalc_interval_secs is None


def test_recalc_interval_settable():
    assert _cfg(recalc_interval_secs=900).recalc_interval_secs == 900


# ===== timer registration ===================================================

def test_no_timer_when_interval_none():
    stub, _ = _make_stub(recalc_interval_secs=None)
    stub._register_recalc_timer()
    assert stub.clock.timers == []


def test_no_timer_when_interval_zero_or_negative():
    for bad in (0, -5):
        stub, _ = _make_stub(recalc_interval_secs=bad)
        stub._register_recalc_timer()
        assert stub.clock.timers == []


def test_timer_armed_with_interval():
    stub, _ = _make_stub(recalc_interval_secs=600)
    stub._register_recalc_timer()
    assert len(stub.clock.timers) == 1
    t = stub.clock.timers[0]
    assert t["name"] == BaseFXStrategy.RECALC_TIMER_NAME
    assert t["interval"] == timedelta(seconds=600)
    assert callable(t["callback"])


# ===== callback dispatch ====================================================

def test_callback_dispatches_to_recalc_params():
    stub, calls = _make_stub(recalc_interval_secs=60)
    stub._register_recalc_timer()
    cb = stub.clock.timers[0]["callback"]
    cb(object())  # simulate a TimeEvent firing
    cb(object())
    assert calls["n"] == 2


def test_callback_swallows_errors():
    def boom():
        raise RuntimeError("boom")

    stub, _ = _make_stub(recalc_interval_secs=60, recalc_impl=boom)
    stub._register_recalc_timer()
    # Must not raise — a recalc error should never kill the run.
    stub.clock.timers[0]["callback"](object())


# ===== default recalc_params is a no-op =====================================

def test_default_recalc_params_is_noop():
    stub = SimpleNamespace()
    # The real default returns None and does nothing.
    assert BaseFXStrategy.recalc_params(stub) is None
