#!/usr/bin/env python3
"""Adapter tests: every order path of the MT5 execution client, the data
client's streams, the gateway's recovery and the instrument provider -- a
scripted strategy drives a real TradingNode against fake_terminal.

Run:  .venv\\Scripts\\python live\\mt5_adapter\\test_mt5_adapter.py
Exit code 0 = all checks pass.
"""
from __future__ import annotations

import asyncio
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from mt5_adapter import (MT5DataClientConfig, MT5ExecClientConfig, MT5Gateway,  # noqa: E402
                         MT5LiveDataClientFactory, MT5LiveExecClientFactory, ServerTime,
                         instrument_id, set_mt5_module)
from mt5_adapter.fake_terminal import (RATE_DTYPE, SYMBOL_CALC_MODE_CFDINDEX, FakeMT5Module,  # noqa: E402
                                       FakeTerminal, SymbolInfo)

from nautilus_trader.config import (LiveExecEngineConfig, LoggingConfig, StrategyConfig,  # noqa: E402
                                    TradingNodeConfig)
from nautilus_trader.live.node import TradingNode  # noqa: E402
from nautilus_trader.model.data import Bar, BarType, QuoteTick  # noqa: E402
from nautilus_trader.model.enums import OrderSide, OrderStatus, OrderType, TriggerType  # noqa: E402
from nautilus_trader.model.instruments import Cfd, CurrencyPair  # noqa: E402
from nautilus_trader.trading.strategy import Strategy  # noqa: E402

MAGIC = 4242
IID = instrument_id("EURUSD")
BAR_TYPE = BarType.from_str(f"{IID}-1-HOUR-BID-EXTERNAL")
RESULTS: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(ok), detail))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}{'  -- ' + detail if detail and not ok else ''}")
    return bool(ok)


# ── a strategy that only does what the test tells it ─────────────────────────
class Scripted(Strategy):
    def __init__(self, config: StrategyConfig):
        super().__init__(config)
        self.quotes: list[QuoteTick] = []
        self.bars: list[Bar] = []

    def on_start(self):
        self.instrument = self.cache.instrument(IID)
        self.subscribe_quote_ticks(IID)
        self.subscribe_bars(BAR_TYPE)

    def on_quote_tick(self, tick: QuoteTick):
        self.quotes.append(tick)

    def on_bar(self, bar: Bar):
        self.bars.append(bar)

    def on_stop(self):
        pass

    def bracket(self, side, entry, sl, tp):
        inst = self.instrument
        bl = self.order_factory.bracket(
            instrument_id=IID, order_side=side, quantity=inst.make_qty(1000),
            entry_order_type=OrderType.LIMIT, entry_price=inst.make_price(entry),
            sl_trigger_price=inst.make_price(sl), sl_trigger_type=TriggerType.BID_ASK,
            tp_price=inst.make_price(tp), tp_post_only=False)
        self.submit_order_list(bl)
        entry_o = bl.first
        sl_o = next(o for o in bl.orders[1:] if o.order_type == OrderType.STOP_MARKET)
        tp_o = next(o for o in bl.orders[1:] if o.order_type == OrderType.LIMIT)
        return entry_o, sl_o, tp_o

    def market(self, side, reduce_only=False):
        o = self.order_factory.market(IID, side, self.instrument.make_qty(1000), reduce_only=reduce_only)
        self.submit_order(o)
        return o


# ── harness ──────────────────────────────────────────────────────────────────
def make_bars(n=300) -> np.ndarray:
    """A plain hourly series on weekdays (server time), EURUSD-like prices."""
    rng = np.random.default_rng(7)
    t0 = int(pd.Timestamp("2024-03-04 00:00").timestamp())       # a Monday, server wall time
    times, t = [], t0
    while len(times) < n:
        if pd.Timestamp(t, unit="s").weekday() < 5:
            times.append(t)
        t += 3600
    out = np.zeros(n, dtype=RATE_DTYPE)
    px = 1.08
    for i, ts in enumerate(times):
        o = px
        c = round(o + rng.normal(0, 0.0008), 5)
        out[i] = (ts, o, round(max(o, c) + 0.0004, 5), round(min(o, c) - 0.0004, 5), c, 100, 0, 0)
        px = c
    return out


def build_node():
    common = dict(server_timezone="ny+7", symbols=("EURUSD",))
    node = TradingNode(TradingNodeConfig(
        trader_id="ADAPTER-TEST-001",
        logging=LoggingConfig(log_level="ERROR"),
        exec_engine=LiveExecEngineConfig(reconciliation=True, open_check_interval_secs=None,
                                         inflight_check_interval_ms=0, position_check_interval_secs=None),
        data_clients={"MT5": MT5DataClientConfig(bar_poll_secs=0.05, quote_poll_secs=0.02,
                                                 health_check_secs=0.1, **common)},
        exec_clients={"MT5": MT5ExecClientConfig(magic=MAGIC, poll_secs=0.02, account_refresh_secs=1, **common)},
        timeout_connection=20, timeout_reconciliation=10, timeout_portfolio=10,
        timeout_disconnection=5, timeout_post_stop=1,
    ), loop=asyncio.new_event_loop())
    strat = Scripted(StrategyConfig(strategy_id="Scripted-001", oms_type="HEDGING", external_order_claims=[IID]))
    node.trader.add_strategy(strat)
    node.add_data_client_factory("MT5", MT5LiveDataClientFactory)
    node.add_exec_client_factory("MT5", MT5LiveExecClientFactory)
    node.build()
    return node, strat


async def until(cond, timeout=5.0) -> bool:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout
    while loop.time() < end:
        if cond():
            await asyncio.sleep(0.05)       # let trailing events land
            return True
        await asyncio.sleep(0.01)
    return False


async def start(node, strat):
    task = asyncio.create_task(node.run_async())
    if not await until(lambda: strat.is_running and strat.instrument is not None, 30):
        if task.done():
            task.result()
        raise TimeoutError("node did not start")
    return task


async def stop(node):
    await node.stop_async()
    await asyncio.sleep(0.2)
    rest = [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]
    for t in rest:
        t.cancel()
    await asyncio.gather(*rest, return_exceptions=True)


def st(node, order) -> OrderStatus:
    return node.cache.order(order.client_order_id).status


# ── scenarios ────────────────────────────────────────────────────────────────
async def phase1(node, strat, term: FakeTerminal):
    await start(node, strat)
    gw = next(iter(MT5Gateway._instances.values()))
    m = term.mid

    # quotes: every tick the market takes arrives once, in order
    n0 = len(term.ticks)
    for k in range(1, 6):
        term.move_to(m + k * 0.00003)
    await until(lambda: len(strat.quotes) >= 5)
    got = [q.bid_price.as_double() for q in strat.quotes[-5:]]
    want = [t[1] for t in term.ticks[n0:]]
    check("quote stream: every tick once, in order", got == want[-5:] and len(strat.quotes) >= len(want),
          f"got {got} want {want}")
    m = term.mid

    # 1. pending bracket
    e, sl, tp = strat.bracket(OrderSide.BUY, m - 0.0050, m - 0.0080, m - 0.0020)
    await until(lambda: st(node, tp) == OrderStatus.ACCEPTED)
    mo = list(term.orders.values())
    check("bracket -> one pending MT5 order with server SL/TP",
          len(mo) == 1 and mo[0]["type"] == 2 and abs(mo[0]["price"] - round(m - 0.0050, 5)) < 1e-9
          and abs(mo[0]["sl"] - round(m - 0.0080, 5)) < 1e-9 and abs(mo[0]["tp"] - round(m - 0.0020, 5)) < 1e-9
          and [st(node, o) for o in (e, sl, tp)] == [OrderStatus.ACCEPTED] * 3, f"{mo}")
    ticket = mo[0]["ticket"]

    # 2. modify the entry price
    strat.modify_order(node.cache.order(e.client_order_id), price=strat.instrument.make_price(m - 0.0045))
    ok = await until(lambda: abs(term.orders[ticket]["price"] - round(m - 0.0045, 5)) < 1e-9
                     and node.cache.order(e.client_order_id).price.as_double() == round(m - 0.0045, 5))
    check("modify entry -> MT5 order price moved", ok, f"{term.orders.get(ticket)}")

    # 3. modify the SL leg
    strat.modify_order(node.cache.order(sl.client_order_id), trigger_price=strat.instrument.make_price(m - 0.0075))
    ok = await until(lambda: abs(term.orders[ticket]["sl"] - round(m - 0.0075, 5)) < 1e-9)
    check("modify SL leg -> MT5 order sl moved", ok, f"{term.orders.get(ticket)}")

    # 4. cancel the TP leg
    strat.cancel_order(node.cache.order(tp.client_order_id))
    ok = await until(lambda: term.orders[ticket]["tp"] == 0.0 and st(node, tp) == OrderStatus.CANCELED)
    check("cancel TP leg -> MT5 tp removed, leg CANCELED", ok, f"{term.orders.get(ticket)} {st(node, tp)}")

    # 5. cancel the entry
    strat.cancel_order(node.cache.order(e.client_order_id))
    ok = await until(lambda: not term.orders and st(node, e) == OrderStatus.CANCELED
                     and st(node, sl) == OrderStatus.CANCELED)
    check("cancel entry -> MT5 order removed, entry and SL CANCELED", ok,
          f"{term.orders} {st(node, e)} {st(node, sl)}")

    # 6. marketable bracket -> market deal carrying SL/TP
    e, sl, tp = strat.bracket(OrderSide.BUY, m + 0.0010, m - 0.0030, m + 0.0030)
    ok = await until(lambda: st(node, e) == OrderStatus.FILLED and len(term.positions) == 1)
    pos = next(iter(term.positions.values()), None)
    check("marketable limit bracket -> market deal, position with SL/TP", ok and pos is not None
          and abs(pos["sl"] - round(m - 0.0030, 5)) < 1e-9 and abs(pos["tp"] - round(m + 0.0030, 5)) < 1e-9,
          f"{pos} {st(node, e)}")
    npos = node.cache.positions_open()
    check("nautilus position id = MT5 position ticket",
          len(npos) == 1 and pos is not None and npos[0].id.value == str(pos["ticket"]), f"{npos}")

    # 7. close by strategy with a requote on the first attempt
    term.next_retcodes = [10004]
    strat.close_position(npos[0])
    ok = await until(lambda: not term.positions and not node.cache.positions_open()
                     and st(node, sl) == OrderStatus.CANCELED and st(node, tp) == OrderStatus.CANCELED)
    closes = [r for r in term.requests if r.get("position")]
    check("close_position after a requote -> retried, position closed, legs CANCELED",
          ok and len(closes) == 2, f"closes {len(closes)} legs {st(node, sl)} {st(node, tp)}")

    # 8. a stop-loss hit at the terminal
    m = term.mid
    e, sl, tp = strat.bracket(OrderSide.SELL, m - 0.0010, m + 0.0020, m - 0.0030)
    await until(lambda: st(node, e) == OrderStatus.FILLED)
    bal0 = term.balance
    term.move_to(m + 0.0025)
    ok = await until(lambda: st(node, sl) == OrderStatus.FILLED and st(node, tp) == OrderStatus.CANCELED
                     and not node.cache.positions_open())
    last = node.cache.positions_closed()[-1] if node.cache.positions_closed() else None
    check("SL hit -> SL leg FILLED, TP CANCELED, position closed", ok, f"{st(node, sl)} {st(node, tp)}")
    check("realized PnL = terminal profit", last is not None
          and abs(last.realized_pnl.as_double() - (term.balance - bal0)) < 0.01,
          f"{last and last.realized_pnl} vs {term.balance - bal0}")

    # 9. invalid stops -> the whole bracket rejected
    m = term.mid
    e, sl, tp = strat.bracket(OrderSide.BUY, m - 0.0050, m - 0.0030, m - 0.0010)   # SL above the entry
    ok = await until(lambda: all(st(node, o) == OrderStatus.REJECTED for o in (e, sl, tp)))
    check("invalid SL -> entry, SL, TP REJECTED", ok, f"{[st(node, o) for o in (e, sl, tp)]}")

    # 10. terminal link lost -> the gateway re-initializes, then a new order goes through.
    # order_send is never retried after a reconnect (a resend could double an order), so an order that
    # is the first call to meet the dead link is rejected by design. Whether the order or a background
    # poll met the link first was a race, and it made this check fail in CI twice on 4 Dec 2026.
    # The check now lets the background poll trigger the reconnect, then sends the order.
    term.ipc_down = True
    inits, rc = term.init_calls, gw.reconnects
    relinked = await until(lambda: gw.reconnects > rc and not term.ipc_down, 15)
    o = strat.market(OrderSide.BUY)
    ok = relinked and await until(lambda: st(node, o) == OrderStatus.FILLED)
    check("IPC link lost -> gateway re-initializes and the order fills",
          ok and term.init_calls == inits + 1 and gw.reconnects == rc + 1, f"{st(node, o)} inits {term.init_calls}")
    # ... and a reduce-only market order without a position id finds its MT5 position
    c = strat.market(OrderSide.SELL, reduce_only=True)
    ok = await until(lambda: st(node, c) == OrderStatus.FILLED and not term.positions)
    check("reduce-only market order -> closes the matching MT5 position", ok, f"{st(node, c)} {term.positions}")

    # 11. bars: several bars close between two polls -> all delivered, in order
    n0 = len(strat.bars)
    for _ in range(8):
        term.advance()
    ok = await until(lambda: len(strat.bars) >= n0 + 8)
    ts = [b.ts_event for b in strat.bars[n0:]]
    check("bar stall catch-up: 8 bars, consecutive", ok and len(ts) == 8
          and all(b - a == 3600 * 10**9 for a, b in zip(ts, ts[1:]) if pd.Timestamp(b).weekday() < 5), f"{len(ts)}")

    # 12. instruments beyond FX
    term.extra_symbols["US500"] = SymbolInfo("US500", 2, 0.01, 0.01, 1.0, 0.1, 100.0, 0.1, "USD", "USD", 1, 0,
                                             SYMBOL_CALC_MODE_CFDINDEX, "Indices\\US500")
    term.extra_symbols["XAUUSD"] = SymbolInfo("XAUUSD", 2, 0.01, 0.01, 100.0, 0.01, 50.0, 0.01, "XAU", "USD", 1, 0,
                                              0, "Metals\\XAUUSD")
    us500 = await gw.provider.load_symbol("US500")
    xau = await gw.provider.load_symbol("XAUUSD")
    check("CFD index -> Cfd, lots in contracts", isinstance(us500, Cfd) and str(us500.size_increment) == "0.1"
          and us500.asset_class.name == "INDEX", f"{type(us500).__name__} {us500.size_increment}")
    check("gold -> CurrencyPair XAU/USD, 0.01 lot = 1 oz", isinstance(xau, CurrencyPair)
          and xau.base_currency.code == "XAU" and str(xau.size_increment) == "1", f"{xau}")

    # 13. a bracket left pending for the restart phase
    m = term.mid
    e, sl, tp = strat.bracket(OrderSide.BUY, m - 0.0030, m - 0.0060, m + 0.0010)
    await until(lambda: st(node, e) == OrderStatus.ACCEPTED)
    await stop(node)
    return e.client_order_id


async def phase2(node, strat, term: FakeTerminal, entry_id):
    await start(node, strat)
    o = node.cache.order(entry_id)
    check("restart: pending MT5 order reconciled with its client order id, claimed by the strategy",
          o is not None and o.status == OrderStatus.ACCEPTED and o.strategy_id == strat.id,
          f"{o and (o.status, o.strategy_id)}")
    ticket = next(iter(term.orders))
    entry_px = term.orders[ticket]["price"]
    term.move_to(entry_px - 0.0002)                       # fills the entry
    ok = await until(lambda: node.cache.order(entry_id).status == OrderStatus.FILLED
                     and len(node.cache.positions_open()) == 1)
    check("restart: reconciled order fills -> Nautilus position", ok,
          f"{node.cache.order(entry_id).status} {node.cache.positions_open()}")
    term.move_to(term.positions[ticket]["tp"] + 0.0002)   # server-side TP closes it
    ok = await until(lambda: not term.positions and not node.cache.positions_open())
    check("restart: server-side TP close -> Nautilus position closed", ok,
          f"terminal {term.positions} nautilus {node.cache.positions_open()}")
    term.broker_connected = False                          # health check only logs
    await asyncio.sleep(0.3)
    await stop(node)


def unit_checks():
    t = ServerTime("ny+7")
    summer = int(pd.Timestamp("2024-07-01 10:00").timestamp())
    winter = int(pd.Timestamp("2024-01-15 10:00").timestamp())
    check("ServerTime ny+7: summer = UTC+3, winter = UTC+2",
          pd.Timestamp(t.to_utc_ns(summer)) == pd.Timestamp("2024-07-01 07:00")
          and pd.Timestamp(t.to_utc_ns(winter)) == pd.Timestamp("2024-01-15 08:00"))
    utc_ns = pd.Timestamp("2024-07-01 07:00").value
    check("ServerTime round trip", t.to_server_secs(utc_ns) == summer and
          ServerTime("UTC+3").to_server_secs(utc_ns) == summer and
          ServerTime("UTC+2").to_utc_ns(winter) // 10**9 == winter - 7200)


def main() -> int:
    unit_checks()
    term = FakeTerminal("EURUSD", make_bars(), 200)
    set_mt5_module(FakeMT5Module(term))
    node, strat = build_node()
    entry_id = node.get_event_loop().run_until_complete(phase1(node, strat, term))
    node.dispose()
    set_mt5_module(FakeMT5Module(term))
    node, strat = build_node()
    node.get_event_loop().run_until_complete(phase2(node, strat, term, entry_id))
    node.dispose()
    failed = [r for r in RESULTS if not r[1]]
    print(f"\n{len(RESULTS) - len(failed)}/{len(RESULTS)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
