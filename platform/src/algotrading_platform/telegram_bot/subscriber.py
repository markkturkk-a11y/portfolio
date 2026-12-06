"""Listens to Redis pub/sub `trading_events`, renders charts, sends them to Telegram."""

from __future__ import annotations

import json
import logging
import uuid

from algotrading_platform.telegram_bot.templates import (
    fmt_order_close,
    fmt_order_open,
    fmt_prediction,
)

log = logging.getLogger(__name__)


class EventFetcher:
    """Fetches data from the DB by id, plus chat_id from the run config."""

    def __init__(self, session_factory):
        self._sf = session_factory

    def _run_meta(self, s, run_id: uuid.UUID):
        from algotrading_platform.persistence.models import Run

        row = s.get(Run, run_id)
        cfg = row.config_yaml if row else {}
        strategy = (cfg.get("strategy") or {}).get("class") or (
            row.strategy_name if row else "?"
        )
        symbol = (cfg.get("data") or {}).get(
            "symbol", row.symbol if row else "?"
        ).replace("/", "")
        tf = ((cfg.get("data") or {}).get("timeframes") or ["M5"])[0]
        tg = (cfg.get("live") or {}).get("telegram") or {}
        return strategy, symbol, tf, tg

    def fetch_prediction(self, run_id, prediction_id):
        from algotrading_platform.persistence.models import Prediction

        with self._sf() as s:
            p = s.get(Prediction, prediction_id)
            if p is None:
                return None
            strategy, symbol, tf, tg = self._run_meta(s, run_id)
            return {
                "strategy_name": strategy,
                "symbol": symbol,
                "timeframe": tf,
                "decision": p.decision or "?",
                "features": p.features or {},
                "output": p.output or {},
                "chat_id": tg.get("predictions_chat"),
            }

    def fetch_order_open(self, run_id, order_id):
        from algotrading_platform.persistence.models import Order

        with self._sf() as s:
            o = s.get(Order, order_id)
            if o is None:
                return None
            strategy, symbol, tf, tg = self._run_meta(s, run_id)
            return {
                "strategy_name": strategy,
                "symbol": symbol,
                "timeframe": tf,
                "ticket": o.mt5_ticket or 0,
                "side": o.side,
                "entry": float(o.entry_price) if o.entry_price else 0.0,
                "sl": float(o.sl) if o.sl else None,
                "tp": float(o.tp) if o.tp else None,
                "chat_id": tg.get("orders_chat"),
            }

    def fetch_order_close(self, run_id, close_id):
        from algotrading_platform.persistence.models import Close, Order

        with self._sf() as s:
            c = s.get(Close, close_id)
            if c is None:
                return None
            o = s.get(Order, c.order_id) if c.order_id else None
            strategy, symbol, tf, tg = self._run_meta(s, run_id)
            held = "?"
            entry_price = None
            if o is not None and o.opened_at and c.closed_at:
                seconds = int((c.closed_at - o.opened_at).total_seconds())
                if seconds >= 3600:
                    held = f"{seconds // 3600}h{(seconds % 3600) // 60}m"
                else:
                    held = f"{seconds // 60}m"
                entry_price = float(o.entry_price) if o.entry_price else None
            return {
                "strategy_name": strategy,
                "symbol": symbol,
                "timeframe": tf,
                "ticket": (o.mt5_ticket if o else 0) or 0,
                "side": (o.side if o else "?"),
                "held": held,
                "entry": entry_price,
                "exit_price": float(c.exit_price) if c.exit_price else 0.0,
                "pnl_usd": float(c.pnl_usd) if c.pnl_usd else 0.0,
                "pnl_pips": float(c.pnl_pips) if c.pnl_pips else 0.0,
                "reason": c.reason,
                "chat_id": tg.get("closes_chat"),
            }


async def handle_event(raw: str, *, bot, fetcher, chart_renderer):
    """One event: parses it, fetches data, renders the chart, sends it to Telegram."""
    msg = json.loads(raw)
    event = msg.get("event")
    run_id = uuid.UUID(msg["run_id"])
    entity_id = uuid.UUID(msg["id"])

    from aiogram.types import BufferedInputFile

    if event == "prediction":
        data = fetcher.fetch_prediction(run_id, entity_id)
        if not data or not data.get("chat_id"):
            log.warning("skip prediction event: missing data or chat_id")
            return
        png, _url = await chart_renderer.render_for_prediction(
            run_id, entity_id, data["symbol"], data["features"], timeframe=data["timeframe"]
        )
        text = fmt_prediction(
            strategy=data["strategy_name"],
            symbol=data["symbol"],
            timeframe=data["timeframe"],
            run_id_short=str(run_id)[:8],
            decision=data["decision"],
            features=data["features"],
            output=data["output"],
        )
        await bot.send_photo(
            chat_id=data["chat_id"],
            photo=BufferedInputFile(png, "chart.png"),
            caption=text[:1024],
        )

    elif event == "order_open":
        data = fetcher.fetch_order_open(run_id, entity_id)
        if not data or not data.get("chat_id"):
            return
        png, _url = await chart_renderer.render_for_order(
            run_id,
            entity_id,
            data["symbol"],
            data["side"],
            data["entry"],
            data["sl"],
            data["tp"],
            timeframe=data["timeframe"],
        )
        text = fmt_order_open(
            strategy=data["strategy_name"],
            symbol=data["symbol"],
            run_id_short=str(run_id)[:8],
            ticket=data["ticket"],
            side=data["side"],
            entry=data["entry"],
            sl=data["sl"],
            tp=data["tp"],
        )
        await bot.send_photo(
            chat_id=data["chat_id"],
            photo=BufferedInputFile(png, "chart.png"),
            caption=text[:1024],
        )

    elif event == "order_close":
        data = fetcher.fetch_order_close(run_id, entity_id)
        if not data or not data.get("chat_id"):
            return
        png, _url = await chart_renderer.render_for_close(
            run_id,
            entity_id,
            data["symbol"],
            data.get("entry"),
            data["exit_price"],
            data["pnl_usd"],
            side=data["side"],
            timeframe=data["timeframe"],
        )
        text = fmt_order_close(
            strategy=data["strategy_name"],
            symbol=data["symbol"],
            run_id_short=str(run_id)[:8],
            ticket=data["ticket"],
            side=data["side"],
            held=data["held"],
            exit_price=data["exit_price"],
            pnl_usd=data["pnl_usd"],
            pnl_pips=data["pnl_pips"],
            reason=data["reason"],
        )
        await bot.send_photo(
            chat_id=data["chat_id"],
            photo=BufferedInputFile(png, "chart.png"),
            caption=text[:1024],
        )
    else:
        log.warning("unknown event type: %s", event)
