"""An in-memory MetaTrader5 stand-in for testing the adapter end to end.

It implements the slice of the MetaTrader5 package the adapter uses, with the
package's constants and record shapes, over a hedging account. Prices move
along a scripted bar series: advance() plays one bar as a continuous path
open -> extreme -> extreme -> close, filling pending orders and triggering
position SL/TP at the prices where the path crosses them (at the path point
itself if it gaps through), then closes the bar and opens the next one.

All times are "server" epoch seconds, like the real terminal. Thread-safe: the
adapter calls in from its worker thread while a test drives the market.

Fault injection: `ipc_down` (every call returns None with an IPC error until
initialize() is called again), `broker_connected` (terminal_info), and
`next_retcodes` (forced order_send retcodes, e.g. a requote).
"""
from __future__ import annotations

import threading
from collections import namedtuple
from datetime import datetime

import numpy as np

# ── constants (values of the real MetaTrader5 package) ───────────────────────
TIMEFRAME_M1, TIMEFRAME_M5, TIMEFRAME_M15, TIMEFRAME_M30 = 1, 5, 15, 30
TIMEFRAME_H1, TIMEFRAME_H4, TIMEFRAME_D1 = 16385, 16388, 16408
ORDER_TYPE_BUY, ORDER_TYPE_SELL, ORDER_TYPE_BUY_LIMIT, ORDER_TYPE_SELL_LIMIT = 0, 1, 2, 3
ORDER_TYPE_BUY_STOP, ORDER_TYPE_SELL_STOP = 4, 5
TRADE_ACTION_DEAL, TRADE_ACTION_PENDING, TRADE_ACTION_SLTP = 1, 5, 6
TRADE_ACTION_MODIFY, TRADE_ACTION_REMOVE = 7, 8
ORDER_FILLING_FOK, ORDER_FILLING_IOC, ORDER_FILLING_RETURN = 0, 1, 2
ORDER_TIME_GTC, ORDER_TIME_DAY, ORDER_TIME_SPECIFIED = 0, 1, 2
TRADE_RETCODE_PLACED, TRADE_RETCODE_DONE, TRADE_RETCODE_DONE_PARTIAL = 10008, 10009, 10010
TRADE_RETCODE_INVALID, TRADE_RETCODE_INVALID_PRICE, TRADE_RETCODE_INVALID_STOPS = 10013, 10015, 10016
DEAL_ENTRY_IN, DEAL_ENTRY_OUT, DEAL_ENTRY_INOUT, DEAL_ENTRY_OUT_BY = 0, 1, 2, 3
DEAL_TYPE_BUY, DEAL_TYPE_SELL = 0, 1
DEAL_REASON_CLIENT, DEAL_REASON_EXPERT, DEAL_REASON_SL, DEAL_REASON_TP, DEAL_REASON_SO = 0, 3, 4, 5, 6
ORDER_STATE_STARTED, ORDER_STATE_PLACED, ORDER_STATE_CANCELED, ORDER_STATE_PARTIAL = 0, 1, 2, 3
ORDER_STATE_FILLED, ORDER_STATE_REJECTED, ORDER_STATE_EXPIRED = 4, 5, 6
ACCOUNT_TRADE_MODE_DEMO, ACCOUNT_TRADE_MODE_REAL = 0, 2
ACCOUNT_MARGIN_MODE_RETAIL_NETTING, ACCOUNT_MARGIN_MODE_RETAIL_HEDGING = 0, 2
POSITION_TYPE_BUY, POSITION_TYPE_SELL = 0, 1
COPY_TICKS_ALL, COPY_TICKS_INFO, COPY_TICKS_TRADE = -1, 1, 2
SYMBOL_CALC_MODE_FOREX, SYMBOL_CALC_MODE_CFD, SYMBOL_CALC_MODE_CFDINDEX = 0, 2, 3
TRADE_RETCODE_REQUOTE, TRADE_RETCODE_INVALID_FILL, TRADE_RETCODE_CONNECTION = 10004, 10030, 10031
RES_E_INTERNAL_FAIL_CONNECT = -10004

AccountInfo = namedtuple("AccountInfo", "login trade_mode leverage margin_mode balance equity margin "
                                        "margin_free currency server")
SymbolInfo = namedtuple("SymbolInfo", "name digits point trade_tick_size trade_contract_size volume_min "
                                      "volume_max volume_step currency_base currency_profit filling_mode "
                                      "trade_stops_level trade_calc_mode path")
TerminalInfo = namedtuple("TerminalInfo", "connected trade_allowed")
Tick = namedtuple("Tick", "time bid ask last volume time_msc flags volume_real")
TICK_DTYPE = [("time", "<i8"), ("bid", "<f8"), ("ask", "<f8"), ("last", "<f8"), ("volume", "<u8"),
              ("time_msc", "<i8"), ("flags", "<u4"), ("volume_real", "<f8")]
TradeOrder = namedtuple("TradeOrder", "ticket time_setup time_setup_msc time_expiration type type_time state "
                                      "magic volume_initial volume_current price_open sl tp symbol comment")
TradePosition = namedtuple("TradePosition", "ticket time time_msc time_update time_update_msc type magic "
                                            "volume price_open sl tp price_current profit symbol comment")
TradeDeal = namedtuple("TradeDeal", "ticket order time time_msc type entry magic position_id reason volume "
                                    "price commission swap profit fee symbol comment")
OrderSendResult = namedtuple("OrderSendResult", "retcode deal order volume price bid ask comment request_id "
                                                "retcode_external request")

RATE_DTYPE = [("time", "<i8"), ("open", "<f8"), ("high", "<f8"), ("low", "<f8"), ("close", "<f8"),
              ("tick_volume", "<u8"), ("spread", "<i4"), ("real_volume", "<u8")]


class FakeTerminal:
    def __init__(self, symbol: str, bars: np.ndarray, start: int, *, balance: float = 100_000.0,
                 login: int = 5550001, trade_mode: int = ACCOUNT_TRADE_MODE_DEMO, spread: float = 0.0,
                 bar_secs: int = 3600, commission_per_lot: float = 0.0):
        """bars: structured array (time=server secs, open, high, low, close); bars[:start]
        are closed, bars[start] is forming (the market sits at its open)."""
        self._lock = threading.RLock()
        self.symbol = symbol
        self.bars = bars
        self.k = start
        self.bar_secs = bar_secs
        self.spread = spread
        self.commission_per_lot = commission_per_lot
        self.login, self.trade_mode, self.balance = login, trade_mode, balance
        self.margin_mode = ACCOUNT_MARGIN_MODE_RETAIL_HEDGING
        self.info = SymbolInfo(symbol, 5, 1e-5, 1e-5, 100_000.0, 0.01, 500.0, 0.01, "EUR", "USD", 1, 0,
                               SYMBOL_CALC_MODE_FOREX, "Forex\\" + symbol)
        self.extra_symbols: dict[str, SymbolInfo] = {}   # specs only (provider tests)
        self.mid = float(bars["open"][start])
        self.now = float(bars["time"][start])       # server secs
        self.orders: dict[int, dict] = {}            # pending
        self.positions: dict[int, dict] = {}
        self.hist_orders: dict[int, dict] = {}
        self.deals: list[TradeDeal] = []
        self.ticks: list[tuple] = []                 # (time_msc, bid, ask), every price the market took
        self._ticket = 1000
        self.initialized = False
        self.init_calls = 0
        self.requests: list[dict] = []               # every order_send request, for assertions
        # fault injection
        self.ipc_down = False                        # every call fails like a dead terminal link
        self.broker_connected = True                 # terminal_info().connected
        self.next_retcodes: list[int] = []           # forced retcodes for the next order_send calls
        # prices the tick path must pass through exactly when it crosses them -- the
        # levels of orders the terminal doesn't hold (a sandbox's), as a dense feed would
        self.extra_levels: list[float] = []
        self._record_tick()

    # ── package API ──────────────────────────────────────────────────────────
    def initialize(self, **kwargs):
        self.init_calls += 1
        self.ipc_down = False
        self.initialized = True
        return True

    def shutdown(self):
        self.initialized = False

    def last_error(self):
        return (RES_E_INTERNAL_FAIL_CONNECT, "No IPC connection") if self.ipc_down else (1, "Success")

    def terminal_info(self):
        return TerminalInfo(self.broker_connected, True)

    def account_info(self):
        with self._lock:
            profit = sum(self._pos_profit(p) for p in self.positions.values())
            margin = sum(p["volume"] * 100_000 * p["price"] / 100 for p in self.positions.values())
            return AccountInfo(self.login, self.trade_mode, 100, self.margin_mode,
                               self.balance, self.balance + profit, margin, self.balance + profit - margin,
                               "USD", "Fake-Server")

    def symbol_select(self, symbol, enable=True):
        return symbol == self.symbol or symbol in self.extra_symbols

    def symbol_info(self, symbol):
        return self.info if symbol == self.symbol else self.extra_symbols.get(symbol)

    def copy_ticks_from(self, symbol, date_from, count, flags):
        with self._lock:
            if symbol != self.symbol:
                return None
            frm = int(date_from) * 1000
            rows = [t for t in self.ticks if t[0] >= frm][:count]
            return self._tick_array(rows)

    def copy_ticks_range(self, symbol, date_from, date_to, flags):
        with self._lock:
            if symbol != self.symbol:
                return None
            frm, to = int(date_from) * 1000, int(date_to) * 1000
            return self._tick_array([t for t in self.ticks if frm <= t[0] < to])

    @staticmethod
    def _tick_array(rows) -> np.ndarray:
        out = np.zeros(len(rows), dtype=TICK_DTYPE)
        for i, (msc, bid, ask) in enumerate(rows):
            out[i] = (msc // 1000, bid, ask, 0.0, 0, msc, 6, 0.0)
        return out

    def symbol_info_tick(self, symbol):
        with self._lock:
            if symbol != self.symbol:
                return None
            bid, ask = self._bid_ask()
            return Tick(int(self.now), bid, ask, 0.0, 0, int(self.now * 1000), 6, 0.0)

    def copy_rates_from_pos(self, symbol, timeframe, start_pos, count):
        with self._lock:
            if symbol != self.symbol or timeframe != TIMEFRAME_H1:
                return None
            forming = self.bars[self.k].copy()
            forming["high"] = max(forming["open"], self.mid)
            forming["low"] = min(forming["open"], self.mid)
            forming["close"] = self.mid
            rows = np.concatenate([self.bars[:self.k], [forming]]).astype(RATE_DTYPE)
            end = len(rows) - start_pos
            return rows[max(0, end - count):end]

    def orders_get(self, symbol=None, ticket=None):
        with self._lock:
            out = [self._order_rec(o) for o in self.orders.values()
                   if (symbol is None or o["symbol"] == symbol) and (ticket is None or o["ticket"] == ticket)]
            return tuple(out)

    def positions_get(self, symbol=None, ticket=None):
        with self._lock:
            return tuple(self._pos_rec(p) for p in self.positions.values()
                         if (symbol is None or p["symbol"] == symbol) and (ticket is None or p["ticket"] == ticket))

    def history_orders_get(self, date_from=None, date_to=None, ticket=None, position=None):
        with self._lock:
            out = [self._order_rec(o) for o in self.hist_orders.values()
                   if (ticket is None or o["ticket"] == ticket)]
            return tuple(out)

    def history_deals_get(self, date_from=None, date_to=None, ticket=None, position=None):
        with self._lock:
            out = []
            for d in self.deals:
                if ticket is not None and d.ticket != ticket:
                    continue
                if position is not None and d.position_id != position:
                    continue
                if isinstance(date_from, datetime) and d.time < _secs(date_from):
                    continue
                if isinstance(date_to, datetime) and d.time > _secs(date_to):
                    continue
                out.append(d)
            return tuple(out)

    def order_send(self, req: dict):
        with self._lock:
            self.requests.append(dict(req))
            if self.next_retcodes:
                code = self.next_retcodes.pop(0)
                return self._res(code, comment=f"forced {code}", req=req)
            a = req.get("action")
            if a == TRADE_ACTION_DEAL:
                return self._deal_request(req)
            if a == TRADE_ACTION_PENDING:
                return self._pending_request(req)
            if a == TRADE_ACTION_REMOVE:
                o = self.orders.pop(req["order"], None)
                if o is None:
                    return self._res(TRADE_RETCODE_INVALID, comment="no such order", req=req)
                o["state"] = ORDER_STATE_CANCELED
                self.hist_orders[o["ticket"]] = o
                return self._res(TRADE_RETCODE_DONE, order=o["ticket"], req=req)
            if a == TRADE_ACTION_SLTP:
                p = self.positions.get(req["position"])
                if p is None:
                    return self._res(TRADE_RETCODE_INVALID, comment="no such position", req=req)
                bad = self._bad_stops(p["type"] == POSITION_TYPE_BUY, self._bid_ask(), req.get("sl", 0.0),
                                      req.get("tp", 0.0), market_side=True)
                if bad:
                    return self._res(TRADE_RETCODE_INVALID_STOPS, comment=bad, req=req)
                p["sl"], p["tp"] = req.get("sl", 0.0), req.get("tp", 0.0)
                return self._res(TRADE_RETCODE_DONE, req=req)
            if a == TRADE_ACTION_MODIFY:
                o = self.orders.get(req["order"])
                if o is None:
                    return self._res(TRADE_RETCODE_INVALID, comment="no such order", req=req)
                o["price"], o["sl"], o["tp"] = req["price"], req.get("sl", 0.0), req.get("tp", 0.0)
                return self._res(TRADE_RETCODE_DONE, order=o["ticket"], req=req)
            return self._res(TRADE_RETCODE_INVALID, comment=f"action {a} unsupported", req=req)

    # ── market driver (tests) ────────────────────────────────────────────────
    def advance(self) -> None:
        """Play the forming bar to its close, then open the next one."""
        with self._lock:
            b = self.bars[self.k]
            o, h, l, c = (float(b[x]) for x in ("open", "high", "low", "close"))
            path = (o, l, h, c) if c >= o else (o, h, l, c)
            t0 = float(b["time"])
            legs = list(zip(path, path[1:]))
            for n, (a, z) in enumerate(legs):
                cur = a
                # re-scan after every stop: a fill mid-leg adds its SL/TP levels
                while (px := self._next_crossing(cur, z)) is not None:
                    self._at(px, t0 + (n + 0.5) * self.bar_secs / len(legs))
                    cur = px
                self._at(z, t0 + (n + 1) * self.bar_secs / len(legs) - 1)
            self.k += 1
            if self.k >= len(self.bars):
                raise IndexError("fake terminal ran out of bars")
            self._at(float(self.bars[self.k]["open"]), float(self.bars[self.k]["time"]))

    def remaining(self) -> int:
        return len(self.bars) - self.k - 1

    # ── internals ────────────────────────────────────────────────────────────
    def _next_ticket(self) -> int:
        self._ticket += 1
        return self._ticket

    def _bid_ask(self, mid=None):
        m = self.mid if mid is None else mid
        return round(m - self.spread / 2, 6), round(m + self.spread / 2, 6)

    def _res(self, code, deal=0, order=0, volume=0.0, price=0.0, comment="", req=None):
        bid, ask = self._bid_ask()
        return OrderSendResult(code, deal, order, volume, price, bid, ask, comment, 0, 0, req)

    @staticmethod
    def _bad_stops(buy: bool, bid_ask, sl, tp, market_side=False, price=None) -> str | None:
        bid, ask = bid_ask
        ref = price if price is not None else (bid if buy else ask)
        if buy and ((sl and sl >= ref) or (tp and tp <= ref)):
            return "invalid stops"
        if not buy and ((sl and sl <= ref) or (tp and tp >= ref)):
            return "invalid stops"
        return None

    def _next_crossing(self, cur: float, z: float) -> float | None:
        """The nearest order / SL / TP price strictly between cur and z."""
        lv = [o["price"] for o in self.orders.values()] + self.extra_levels
        for p in self.positions.values():
            lv += [x for x in (p["sl"], p["tp"]) if x]
        if z > cur:
            inner = [x for x in lv if cur < x < z]
            return min(inner) if inner else None
        inner = [x for x in lv if z < x < cur]
        return max(inner) if inner else None

    def move_to(self, mid: float, secs: float = 1.0) -> None:
        """Move the market straight to `mid` within the forming bar (tests)."""
        with self._lock:
            cur, t = self.mid, self.now
            while (px := self._next_crossing(cur, mid)) is not None:
                self._at(px, t + secs / 2)
                cur = px
            self._at(mid, t + secs)

    def _record_tick(self) -> None:
        bid, ask = self._bid_ask()
        self.ticks.append((int(round(self.now * 1000)), bid, ask))

    def _at(self, mid: float, t: float) -> None:
        self.mid, self.now = mid, t
        self._record_tick()
        bid, ask = self._bid_ask()
        for o in list(self.orders.values()):
            typ, px = o["type"], o["price"]
            hit = ((typ == ORDER_TYPE_BUY_LIMIT and ask <= px) or (typ == ORDER_TYPE_SELL_LIMIT and bid >= px)
                   or (typ == ORDER_TYPE_BUY_STOP and ask >= px) or (typ == ORDER_TYPE_SELL_STOP and bid <= px))
            if hit:
                del self.orders[o["ticket"]]
                buy = typ in (ORDER_TYPE_BUY_LIMIT, ORDER_TYPE_BUY_STOP)
                fill = px if (ask if buy else bid) == px else (ask if buy else bid)
                if typ in (ORDER_TYPE_BUY_LIMIT, ORDER_TYPE_SELL_LIMIT):
                    fill = min(fill, px) if buy else max(fill, px)
                o["state"] = ORDER_STATE_FILLED
                o["volume_current"] = 0.0
                self.hist_orders[o["ticket"]] = o
                self._open(o["ticket"], buy, o["volume"], fill, o["sl"], o["tp"], o["magic"], o["comment"],
                           DEAL_REASON_EXPERT)
        for p in list(self.positions.values()):
            long_ = p["type"] == POSITION_TYPE_BUY
            px = bid if long_ else ask
            if p["sl"] and ((long_ and px <= p["sl"]) or (not long_ and px >= p["sl"])):
                self._close(p, p["sl"] if px == p["sl"] else px, DEAL_REASON_SL, self._next_ticket())
            elif p["tp"] and ((long_ and px >= p["tp"]) or (not long_ and px <= p["tp"])):
                self._close(p, p["tp"] if px == p["tp"] else px, DEAL_REASON_TP, self._next_ticket())

    def _deal_request(self, req):
        buy = req["type"] == ORDER_TYPE_BUY
        bid, ask = self._bid_ask()
        price = ask if buy else bid
        ticket = self._next_ticket()
        if req.get("position"):
            p = self.positions.get(req["position"])
            if p is None or (p["type"] == POSITION_TYPE_BUY) == buy:
                return self._res(TRADE_RETCODE_INVALID, comment="bad position", req=req)
            self.hist_orders[ticket] = self._mk_order(ticket, req, ORDER_STATE_FILLED)
            deal = self._close(p, price, DEAL_REASON_EXPERT, ticket, volume=req["volume"])
            return self._res(TRADE_RETCODE_DONE, deal=deal, order=ticket, volume=req["volume"], price=price, req=req)
        bad = self._bad_stops(buy, (bid, ask), req.get("sl", 0.0), req.get("tp", 0.0), price=price)
        if bad:
            return self._res(TRADE_RETCODE_INVALID_STOPS, comment=bad, req=req)
        self.hist_orders[ticket] = self._mk_order(ticket, req, ORDER_STATE_FILLED)
        deal = self._open(ticket, buy, req["volume"], price, req.get("sl", 0.0), req.get("tp", 0.0),
                          req.get("magic", 0), req.get("comment", ""), DEAL_REASON_EXPERT)
        return self._res(TRADE_RETCODE_DONE, deal=deal, order=ticket, volume=req["volume"], price=price, req=req)

    def _pending_request(self, req):
        typ, px = req["type"], req["price"]
        bid, ask = self._bid_ask()
        ok = ((typ == ORDER_TYPE_BUY_LIMIT and px < ask) or (typ == ORDER_TYPE_SELL_LIMIT and px > bid)
              or (typ == ORDER_TYPE_BUY_STOP and px > ask) or (typ == ORDER_TYPE_SELL_STOP and px < bid))
        if not ok:
            return self._res(TRADE_RETCODE_INVALID_PRICE, comment="Invalid price", req=req)
        buy = typ in (ORDER_TYPE_BUY_LIMIT, ORDER_TYPE_BUY_STOP)
        bad = self._bad_stops(buy, (bid, ask), req.get("sl", 0.0), req.get("tp", 0.0), price=px)
        if bad:
            return self._res(TRADE_RETCODE_INVALID_STOPS, comment=bad, req=req)
        ticket = self._next_ticket()
        self.orders[ticket] = self._mk_order(ticket, req, ORDER_STATE_PLACED)
        return self._res(TRADE_RETCODE_PLACED, order=ticket, volume=req["volume"], price=px, req=req)

    def _mk_order(self, ticket, req, state):
        return {"ticket": ticket, "time": self.now, "type": req["type"], "state": state,
                "magic": req.get("magic", 0), "volume": req["volume"],
                "volume_current": req["volume"] if state == ORDER_STATE_PLACED else 0.0,
                "price": req.get("price", 0.0), "sl": req.get("sl", 0.0), "tp": req.get("tp", 0.0),
                "symbol": req["symbol"], "comment": req.get("comment", "")[:31],
                "type_time": req.get("type_time", ORDER_TIME_GTC), "expiration": req.get("expiration", 0)}

    def _order_rec(self, o) -> TradeOrder:
        t = int(o["time"])
        return TradeOrder(o["ticket"], t, int(o["time"] * 1000), o["expiration"], o["type"], o["type_time"],
                          o["state"], o["magic"], o["volume"], o["volume_current"], o["price"], o["sl"], o["tp"],
                          o["symbol"], o["comment"])

    def _pos_profit(self, p, px=None) -> float:
        bid, ask = self._bid_ask()
        long_ = p["type"] == POSITION_TYPE_BUY
        cur = px if px is not None else (bid if long_ else ask)
        return (cur - p["price"]) * (1 if long_ else -1) * p["volume"] * 100_000

    def _pos_rec(self, p) -> TradePosition:
        long_ = p["type"] == POSITION_TYPE_BUY
        bid, ask = self._bid_ask()
        return TradePosition(p["ticket"], int(p["time"]), int(p["time"] * 1000), int(self.now),
                             int(self.now * 1000), p["type"], p["magic"], p["volume"], p["price"], p["sl"],
                             p["tp"], bid if long_ else ask, self._pos_profit(p), p["symbol"], p["comment"])

    def _add_deal(self, order, typ, entry, magic, position_id, reason, volume, price, profit, comment) -> int:
        ticket = self._next_ticket()
        comm = -self.commission_per_lot * volume
        self.deals.append(TradeDeal(ticket, order, int(self.now), int(self.now * 1000), typ, entry, magic,
                                    position_id, reason, volume, price, comm, 0.0, profit, 0.0, self.symbol,
                                    comment))
        self.balance += profit + comm
        return ticket

    def _open(self, ticket, buy, volume, price, sl, tp, magic, comment, reason) -> int:
        # hedging: the position ticket is the ticket of the order that opened it
        self.positions[ticket] = {"ticket": ticket, "time": self.now, "type": POSITION_TYPE_BUY if buy else
                                  POSITION_TYPE_SELL, "magic": magic, "volume": volume, "price": price,
                                  "sl": sl, "tp": tp, "symbol": self.symbol, "comment": comment}
        return self._add_deal(ticket, DEAL_TYPE_BUY if buy else DEAL_TYPE_SELL, DEAL_ENTRY_IN, magic, ticket,
                              reason, volume, price, 0.0, comment)

    def _close(self, p, price, reason, order_ticket, volume=None) -> int:
        vol = p["volume"] if volume is None else volume
        long_ = p["type"] == POSITION_TYPE_BUY
        profit = (price - p["price"]) * (1 if long_ else -1) * vol * 100_000
        p["volume"] = round(p["volume"] - vol, 8)
        if p["volume"] <= 1e-9:
            del self.positions[p["ticket"]]
        if reason in (DEAL_REASON_SL, DEAL_REASON_TP):
            self.hist_orders[order_ticket] = {"ticket": order_ticket, "time": self.now,
                                              "type": ORDER_TYPE_SELL if long_ else ORDER_TYPE_BUY,
                                              "state": ORDER_STATE_FILLED, "magic": p["magic"], "volume": vol,
                                              "volume_current": 0.0, "price": price, "sl": 0.0, "tp": 0.0,
                                              "symbol": self.symbol, "comment": "sl" if reason == DEAL_REASON_SL
                                              else "tp", "type_time": ORDER_TIME_GTC, "expiration": 0}
        return self._add_deal(order_ticket, DEAL_TYPE_SELL if long_ else DEAL_TYPE_BUY, DEAL_ENTRY_OUT,
                              p["magic"], p["ticket"], reason, vol, price, profit, p["comment"])


def _secs(dt: datetime) -> float:
    return (dt - datetime(1970, 1, 1)).total_seconds()


class FakeMT5Module:
    """Module-like facade: constants + the terminal's methods (for set_mt5_module)."""

    def __init__(self, terminal: FakeTerminal):
        self._t = terminal
        for k, v in globals().items():
            if k.isupper():
                setattr(self, k, v)

    def __getattr__(self, name):
        attr = getattr(self._t, name)
        if self._t.ipc_down and callable(attr) and name not in ("initialize", "shutdown", "last_error"):
            return lambda *a, **k: None          # a dead IPC link: every call returns None
        return attr
