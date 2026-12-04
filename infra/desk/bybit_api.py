"""Shared Bybit API module for ALPHA_DESK (demo trading + live data)."""
from __future__ import annotations

import hashlib
import hmac
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
# env: the local copy in the repo (keeps the server self-contained) takes
# priority; the fallback is the parent folder (the historical location)
ENV = HERE / "bybit_demo.env"
if not ENV.exists():
    ENV = HERE.parent / "bybit_demo.env"
BASE_TRADE = "https://api-demo.bybit.com"
BASE_DATA = "https://api.bybit.com"
RECV = "10000"

# The Windows clock drifts (on 27.08 we caught a lag of ~6.3s > recv_window 5s ->
# ORDER_FAIL). Requests are signed with Bybit SERVER time: the offset
# is synced once an hour and after every 10002 error.
_ts_offset_ms = 0
_ts_synced = 0.0


def _sync_server_time() -> None:
    global _ts_offset_ms, _ts_synced
    import json as _json
    import urllib.request as _rq
    try:
        with _rq.urlopen(f"{BASE_TRADE}/v5/market/time", timeout=10) as r:
            res = _json.load(r)["result"]
        srv_ms = int(res["timeNano"]) // 1_000_000
        _ts_offset_ms = srv_ms - int(time.time() * 1000)
        _ts_synced = time.time()
        if abs(_ts_offset_ms) > 2000:
            print(f"[time] clock is behind by {_ts_offset_ms/1000:+.1f}s; "
                  f"compensating with server time", flush=True)
    except Exception:
        pass

_creds = {}
for _line in ENV.read_text(encoding="utf-8-sig").splitlines():
    if "=" in _line and not _line.strip().startswith("#"):
        _k, _v = _line.split("=", 1)
        _creds[_k.strip()] = _v.strip()
KEY, SECRET = _creds["BYBIT_API_KEY"], _creds["BYBIT_API_SECRET"]


def public(path: str, **params) -> dict:
    url = f"{BASE_DATA}{path}?{urllib.parse.urlencode(params)}"
    for a in range(4):
        try:
            with urllib.request.urlopen(url, timeout=30) as r:
                return json.load(r)["result"]
        except Exception:
            if a == 3:
                raise
            time.sleep(1 + a)
    return {}


def signed(method: str, path: str, params: dict, _retry: bool = True) -> dict:
    if time.time() - _ts_synced > 3600:
        _sync_server_time()
    ts = str(int(time.time() * 1000) + _ts_offset_ms)
    if method == "GET":
        qs = urllib.parse.urlencode(params)
        payload, url, data = qs, f"{BASE_TRADE}{path}?{qs}", None
    else:
        body = json.dumps(params)
        payload, url, data = body, f"{BASE_TRADE}{path}", body.encode()
    sig = hmac.new(SECRET.encode(), (ts + KEY + RECV + payload).encode(),
                   hashlib.sha256).hexdigest()
    req = urllib.request.Request(url, data=data, method=method, headers={
        "X-BAPI-API-KEY": KEY, "X-BAPI-TIMESTAMP": ts,
        "X-BAPI-RECV-WINDOW": RECV, "X-BAPI-SIGN": sig,
        "Content-Type": "application/json"})
    for a in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                out = json.load(r)
            # 10002 = timestamp outside recv_window: resync and one retry
            if out.get("retCode") == 10002 and _retry:
                _sync_server_time()
                return signed(method, path, params, _retry=False)
            return out
        except Exception:
            if a == 2:
                raise
            time.sleep(2)
    return {}


def equity() -> float:
    r = signed("GET", "/v5/account/wallet-balance", {"accountType": "UNIFIED"})
    return float(r["result"]["list"][0]["totalEquity"])


def instruments_linear() -> dict:
    """symbol -> (qtyStep, minOrderQty) of tradable USDT perps."""
    out = {}
    cursor = None
    while True:
        params = dict(category="linear", limit=1000, status="Trading")
        if cursor:
            params["cursor"] = cursor
        res = public("/v5/market/instruments-info", **params)
        for it in res.get("list", []):
            if it["symbol"].endswith("USDT"):
                lot = it.get("lotSizeFilter", {})
                out[it["symbol"]] = (float(lot["qtyStep"]),
                                     float(lot["minOrderQty"]))
                # for MARKET orders the cap is LOWER than for limit orders!
                # maxMktOrderQty is the real ceiling for our market orders.
                _MAX_QTY[it["symbol"]] = float(
                    lot.get("maxMktOrderQty")
                    or lot.get("maxOrderQty", 0) or 0)
                _MAX_LEV[it["symbol"]] = float(
                    it.get("leverageFilter", {}).get("maxLeverage", 0) or 0)
                _TICK[it["symbol"]] = float(
                    it.get("priceFilter", {}).get("tickSize", 0) or 0)
                _INTERVAL[it["symbol"]] = int(
                    it.get("fundingInterval") or 480)
        cursor = res.get("nextPageCursor")
        if not cursor:
            return out


_MAX_QTY: dict = {}
_MAX_LEV: dict = {}
_TICK: dict = {}
_INTERVAL: dict = {}
_LEV_DONE: set = set()
# Unified desk leverage. We always size by NOTIONAL, so leverage does not
# change PnL, only margin and the distance to liquidation.
# Override: DESK_LEVERAGE=N in bybit_demo.env.
TARGET_LEV = float(_creds.get("DESK_LEVERAGE", "10"))


def set_leverage(sym: str, lev: float) -> bool:
    """Set a symbol's buy/sell leverage. 110043 = already set (counts as success)."""
    r = signed("POST", "/v5/position/set-leverage", {
        "category": "linear", "symbol": sym,
        "buyLeverage": f"{lev:g}", "sellLeverage": f"{lev:g}"})
    return r.get("retCode") in (0, 110043)


def ensure_leverage(sym: str) -> None:
    """Before the first open on a symbol, bring the leverage to TARGET_LEV (or the
    symbol's max, if lower). Cached per session; a failure does not block the order."""
    if sym in _LEV_DONE:
        return
    lev = TARGET_LEV
    mx = _MAX_LEV.get(sym, 0)
    if 0 < mx < lev:
        lev = mx
    try:
        if not set_leverage(sym, lev):
            print(f"[lev] {sym}: failed to set {lev:g}x", flush=True)
    except Exception as e:
        print(f"[lev] {sym}: set-leverage error {e}", flush=True)
    _LEV_DONE.add(sym)


def max_order_qty(sym: str) -> float:
    return _MAX_QTY.get(sym, 0.0)


def round_qty(qty: float, step: float, min_qty: float) -> float:
    import math
    q = round(math.floor(qty / step) * step, 10)
    return q if q >= min_qty else 0.0


def market_order(sym: str, side: str, qty: float, reduce_only: bool,
                 link_id: str, stop_loss: float = 0.0) -> dict:
    if not reduce_only:
        ensure_leverage(sym)      # unified leverage before the first entry
    body = {
        "category": "linear", "symbol": sym, "side": side,
        "orderType": "Market", "qty": str(qty),
        "reduceOnly": reduce_only, "orderLinkId": link_id[:36]}
    if stop_loss and stop_loss > 0:
        body["stopLoss"] = str(round(stop_loss, 8))
    return signed("POST", "/v5/order/create", body)


def tick_size(sym: str) -> float:
    return _TICK.get(sym, 0.0)


def funding_interval(sym: str) -> int:
    """Minutes between funding payments. On Bybit this is NOT UNIFORM: 4h for 409
    symbols, 8h for 396, 1h for 4. Raw rates must not be compared across symbols
    with different intervals."""
    return _INTERVAL.get(sym, 480)


def passive_price(side: str, bid1: float, ask1: float, tick: float) -> float:
    """Price for a post-only quote: we stand on OUR OWN side of the book.

    Buy at the bid, Sell at the ask. Rounding also goes AWAY from crossing (Buy
    down, Sell up): the exchange rejects a post-only order that crosses the spread,
    and the bot would take that as a failed entry.
    """
    import math
    px = bid1 if side == "Buy" else ask1
    if tick <= 0:
        return px
    n = px / tick
    n = math.floor(n) if side == "Buy" else math.ceil(n)
    return round(n * tick, 10)


def unfilled_remainder(qty: float, filled: float, step: float,
                       min_qty: float) -> float:
    """How much is still left to fill. We fill the REMAINDER, not the full size;
    otherwise a market top-up over a partial fill would give a double position."""
    rest = qty - filled
    if rest <= 0:
        return 0.0
    if step > 0:
        # floating-point tolerance: 10.0-9.99=0.00999..., floor without an
        # epsilon would zero out a remainder of exactly one step
        import math
        rest = round(math.floor(rest / step + 1e-9) * step, 10)
    return rest if rest >= min_qty else 0.0


def limit_order(sym: str, side: str, qty: float, price: float,
                reduce_only: bool, link_id: str, post_only: bool = True,
                stop_loss: float = 0.0) -> dict:
    if not reduce_only:
        ensure_leverage(sym)
    body = {
        "category": "linear", "symbol": sym, "side": side,
        "orderType": "Limit", "qty": str(qty), "price": str(price),
        "reduceOnly": reduce_only, "orderLinkId": link_id[:36],
        "timeInForce": "PostOnly" if post_only else "GTC"}
    if stop_loss and stop_loss > 0:
        body["stopLoss"] = str(round(stop_loss, 8))
    return signed("POST", "/v5/order/create", body)


def order_filled_qty(sym: str, link_id: str) -> tuple:
    """(filled, order_still_alive) by orderLinkId."""
    try:
        r = signed("GET", "/v5/order/realtime",
                   {"category": "linear", "symbol": sym,
                    "orderLinkId": link_id[:36]})
        lst = r.get("result", {}).get("list", [])
        if lst:
            o = lst[0]
            live = o.get("orderStatus") in ("New", "PartiallyFilled")
            return float(o.get("cumExecQty") or 0), live
    except Exception:
        pass
    # the order is not among the active ones; look in the history
    try:
        r = signed("GET", "/v5/order/history",
                   {"category": "linear", "symbol": sym,
                    "orderLinkId": link_id[:36], "limit": 1})
        lst = r.get("result", {}).get("list", [])
        if lst:
            return float(lst[0].get("cumExecQty") or 0), False
    except Exception:
        pass
    return 0.0, False


def cancel_linear(sym: str, link_id: str) -> dict:
    try:
        return signed("POST", "/v5/order/cancel",
                      {"category": "linear", "symbol": sym,
                       "orderLinkId": link_id[:36]})
    except Exception as e:
        return {"retCode": -1, "retMsg": str(e)}


def passive_fill(sym: str, side: str, qty: float, reduce_only: bool,
                 link_id: str, bid1: float, ask1: float, step: float,
                 min_qty: float, timeout_s: float = 45, poll_s: float = 3,
                 fallback: bool = True, stop_loss: float = 0.0) -> dict:
    """Maker execution with a market top-up of the remainder.

    Saves 3.5 bps per fill (maker 0.020% vs taker 0.055%), that
    is ~7 bps per round trip. Apply ONLY to legs without a time window:
    funding, cash-and-carry and calendar tolerate tens of seconds. For liquidation
    cascades and announcements, passive execution kills the signal itself.

    Returns {"maker", "taker", "filled", "ok"}.
    """
    px = passive_price(side, bid1, ask1, tick_size(sym))
    filled = 0.0
    r = limit_order(sym, side, qty, px, reduce_only, link_id,
                    post_only=True, stop_loss=stop_loss)
    if r.get("retCode") == 0:
        waited = 0.0
        while True:
            filled, live = order_filled_qty(sym, link_id)
            if not live or filled >= qty or waited >= timeout_s:
                break
            time.sleep(poll_s)
            waited += poll_s
        if filled < qty:
            # pull the remainder off the book BEFORE the top-up, otherwise it fills
            # afterwards and the position ends up larger than ordered
            cancel_linear(sym, link_id)
            filled, _ = order_filled_qty(sym, link_id)

    taker = 0.0
    # min lot does not apply to closing: with normal rounding a 0.01 remainder below
    # the lot was dropped, and the position "closed" with a tail left on the exchange
    rest = unfilled_remainder(qty, filled, step,
                              0.0 if reduce_only else min_qty)
    if rest > 0 and fallback:
        m = market_order(sym, side, rest, reduce_only,
                         (link_id[:30] + "-t"), stop_loss)
        if m.get("retCode") == 0:
            taker = rest
    return {"maker": filled, "taker": taker, "filled": filled + taker,
            "ok": (filled + taker) > 0}


def close_ok(r: dict) -> bool:
    """CLOSE success: filled OR nothing left to close (the position was closed
    manually or by a stop earlier). Without this, a manual close created "phantoms" in
    state: the bot endlessly retried closing a non-existent position and kept the slot
    occupied (on 28.08 all slots of one strategy leg were phantoms)."""
    if r.get("retCode") == 0:
        return True
    msg = str(r.get("retMsg", "")).lower()
    return (r.get("retCode") == 110017 or "position is zero" in msg
            or "zero position" in msg or "reduce-only" in msg
            or "reduce only" in msg)


def wide_stop(side: str, price: float, pct: float = 0.25) -> float:
    """Wide protective stop: below the price for a long, above it for a short.
    A catastrophe stop, placed far enough away that normal price noise does not reach it."""
    return price * (1 - pct) if side == "Buy" else price * (1 + pct)


# ---------- OPTIONS (category=option, settled in USDT, single UTA) ----------
def option_instruments(base: str = "BTC") -> dict:
    """symbol -> option parameters (deliveryTime ms, Call/Put, strike, lot, tick)."""
    out = {}
    cursor = None
    while True:
        params = dict(category="option", baseCoin=base, limit=1000,
                      status="Trading")
        if cursor:
            params["cursor"] = cursor
        res = public("/v5/market/instruments-info", **params)
        for it in res.get("list", []):
            lot = it.get("lotSizeFilter", {})
            pf = it.get("priceFilter", {})
            try:
                strike = float(it["symbol"].split("-")[2])
            except Exception:
                strike = 0.0
            out[it["symbol"]] = {
                "delivery": int(it.get("deliveryTime") or 0),
                "type": it.get("optionsType", ""),
                "strike": strike,
                "step": float(lot.get("qtyStep") or 0.01),
                "min": float(lot.get("minOrderQty") or 0.01),
                "tick": float(pf.get("tickSize") or 0.1)}
        cursor = res.get("nextPageCursor")
        if not cursor:
            return out


def option_tickers(base: str = "BTC") -> list[dict]:
    """The whole surface: markIv, bid1Iv/ask1Iv, greeks, OI, for free."""
    return public("/v5/market/tickers", category="option",
                  baseCoin=base).get("list", [])


def option_limit_order(sym: str, side: str, qty: float, price: float,
                       link_id: str) -> dict:
    """Options: limit orders ONLY (market orders into the options book are banned
    by desk rules: the fee cap and spreads eat the premium)."""
    return signed("POST", "/v5/order/create", {
        "category": "option", "symbol": sym, "side": side,
        "orderType": "Limit", "qty": str(qty), "price": str(price),
        "timeInForce": "GTC", "orderLinkId": link_id[:36]})


def option_cancel(sym: str, link_id: str) -> dict:
    return signed("POST", "/v5/order/cancel", {
        "category": "option", "symbol": sym, "orderLinkId": link_id[:36]})


def option_open_order(sym: str, link_id: str) -> dict | None:
    """Active order by linkId (None = filled/cancelled/not found)."""
    r = signed("GET", "/v5/order/realtime", {
        "category": "option", "symbol": sym, "orderLinkId": link_id[:36]})
    lst = r.get("result", {}).get("list", [])
    for o in lst:
        if o.get("orderStatus") in ("New", "PartiallyFilled", "Untriggered"):
            return o
    return None


def option_positions(base: str = "") -> list[dict]:
    out, cursor = [], None
    while True:
        params = {"category": "option", "limit": 200}
        if base:
            params["baseCoin"] = base
        if cursor:
            params["cursor"] = cursor
        r = signed("GET", "/v5/position/list", params).get("result", {})
        out += [p for p in r.get("list", [])
                if float(p.get("size") or 0) != 0]
        cursor = r.get("nextPageCursor")
        if not cursor:
            return out


def spot_symbols() -> dict:
    """symbol -> (basePrecision, minOrderQty) of tradable spot pairs."""
    out = {}
    res = public("/v5/market/instruments-info", category="spot", limit=1000)
    for it in res.get("list", []):
        if it.get("status") == "Trading" and it["symbol"].endswith("USDT"):
            lot = it.get("lotSizeFilter", {})
            out[it["symbol"]] = (float(lot.get("basePrecision", 0.0001)),
                                 float(lot.get("minOrderQty", 0)))
    return out


def spot_market_order(sym: str, side: str, qty: float, link_id: str) -> dict:
    """Spot market order. For Buy, qty is in the base coin (marketUnit=baseCoin)."""
    return signed("POST", "/v5/order/create", {
        "category": "spot", "symbol": sym, "side": side,
        "orderType": "Market", "qty": str(qty), "marketUnit": "baseCoin",
        "orderLinkId": link_id[:36]})


def round_step(qty: float, step: float, min_qty: float) -> float:
    import math
    if step <= 0:
        return qty if qty >= min_qty else 0.0
    q = round(math.floor(qty / step) * step, 12)
    return q if q >= min_qty else 0.0
