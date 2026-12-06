"""Offline tests for the desk's kill switch (watchdog.risk_audit).

watchdog.py imports bybit_api, which reads exchange keys from bybit_demo.env at import time. That file is not
part of the public copy, so the two side-effect modules (bybit_api and alerts) are replaced with stubs before the
import, and every function that would touch the exchange is monkeypatched. Nothing here sends a request.
"""
import sys
import types
from pathlib import Path

import pytest

DESK = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(DESK))


def _install_stubs():
    """Stand-ins for the two modules that need credentials or the network."""
    alerts = types.ModuleType("alerts")
    alerts.alert = lambda level, source, msg: None
    alerts.notify = lambda text: True
    sys.modules["alerts"] = alerts

    api = types.ModuleType("bybit_api")
    for name in ("market_order", "option_cancel", "option_instruments", "option_limit_order",
                 "option_positions", "option_tickers", "public", "round_qty", "instruments_linear",
                 "round_step", "signed", "spot_market_order", "spot_symbols"):
        setattr(api, name, lambda *a, _n=name, **k: pytest.fail(f"network call {_n} in an offline test"))
    sys.modules["bybit_api"] = api


_install_stubs()
import watchdog  # noqa: E402


AUDITS = ("audit_naked_spot", "audit_naked_options", "audit_orphans")


@pytest.fixture
def desk(monkeypatch, tmp_path):
    """watchdog with a scripted equity feed, recorded side effects and its state file in tmp_path."""
    feed = []
    calls = {"flatten": [], "alerts": [], "audits": []}

    monkeypatch.setattr(watchdog, "STATE", tmp_path / "state_watchdog.json")
    monkeypatch.setattr(watchdog, "KILL_FLAG", tmp_path / "KILL_SWITCH.flag")
    monkeypatch.setattr(watchdog, "equity_safe", lambda: feed.pop(0))
    monkeypatch.setattr(watchdog, "flatten_all", lambda procs: calls["flatten"].append(procs))
    monkeypatch.setattr(watchdog, "stop_trading_bots",
                        lambda: pytest.fail("stop_trading_bots must only run inside flatten_all"))
    monkeypatch.setattr(watchdog, "alert", lambda level, source, msg: calls["alerts"].append((level, source, msg)))

    for name in AUDITS:
        monkeypatch.setattr(watchdog, name, lambda _n=name: calls["audits"].append(_n))
    return feed, calls


def _run(st, feed, equities):
    """Feed equity values one audit at a time; return what risk_audit returned for each."""
    feed.extend(equities)
    return [watchdog.risk_audit(st, {}) for _ in equities]


def test_threshold_is_45_percent():
    assert watchdog.DD_KILL == 0.45


def test_fires_at_45_percent_drawdown_from_the_peak(desk):
    feed, calls = desk
    st = watchdog.load_state()
    # 100 -> 120 sets the peak; 66 is exactly 45% below 120.
    assert _run(st, feed, [100.0, 120.0, 66.0]) == [True, True, False]
    assert st["peak_eq"] == 120.0
    assert calls["flatten"] == [{}]
    assert any(level == "CRITICAL" and src == "kill-switch" for level, src, _ in calls["alerts"])
    # the routine audits ran on the two healthy cycles and were skipped once the switch fired
    assert calls["audits"] == list(AUDITS) * 2


def test_does_not_fire_at_44_percent(desk):
    feed, calls = desk
    st = watchdog.load_state()
    # 67.2 is 44% below the 120 peak
    assert _run(st, feed, [100.0, 120.0, 67.2]) == [True, True, True]
    assert calls["flatten"] == []
    assert calls["audits"] == list(AUDITS) * 3


def test_drawdown_is_measured_from_the_peak_not_the_start(desk):
    feed, calls = desk
    st = watchdog.load_state()
    # 66 is only 34% below the starting 100, but 45% below the 120 peak
    assert _run(st, feed, [100.0, 120.0, 90.0, 66.0])[-1] is False
    assert len(calls["flatten"]) == 1


def test_peak_survives_the_state_round_trip(desk):
    feed, calls = desk
    st = watchdog.load_state()
    assert st == {"peak_eq": 0.0}                # no state file yet
    _run(st, feed, [100.0, 120.0])
    watchdog.save_state(st)

    # a restarted watchdog reads the peak back from disk ...
    st2 = watchdog.load_state()
    assert st2["peak_eq"] == 120.0
    # ... so a fall to 66 still fires, although 66 would be the "peak" of a fresh start
    assert _run(st2, feed, [66.0]) == [False]
    assert len(calls["flatten"]) == 1


def test_api_outage_keeps_the_peak_and_skips_the_audit(desk):
    feed, calls = desk
    st = watchdog.load_state()
    _run(st, feed, [120.0])
    assert _run(st, feed, [None, None, None]) == [True, True, True]
    assert st["peak_eq"] == 120.0
    assert st["api_fails"] == 3
    assert [(lvl, src) for lvl, src, _ in calls["alerts"]] == [("WARN", "api")]   # one warning, on the 3rd miss
    assert calls["audits"] == list(AUDITS)       # only the cycle with a reading
    assert calls["flatten"] == []
    # the first good reading resets the failure counter
    _run(st, feed, [118.0])
    assert st["api_fails"] == 0


def test_kill_switch_stops_only_trading_bots():
    """Collectors keep running after a kill: their data cannot be replayed."""
    py = "/usr/bin/python3"
    entries = [
        (11, [py, "hepta_bot.py"]),                  # trading
        (12, [py, "liq_collector.py"]),              # collector
        (13, [py, "/srv/desk/lottery_live.py"]),     # trading, full path
        (14, [py, "trade_tracker.py", "--loop"]),    # read-only tracker
        (15, ["grep", "hepta_bot.py"]),              # not a python process
    ]
    assert watchdog._trading_pids(entries) == [(11, "hepta"), (13, "lottery_live")]
