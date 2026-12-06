"""Daily digest: aggregates P&L for active runs over the past 24 hours and sends it to digest_chat.

Trigger: cron from the config of each active run (`live.telegram.digest_cron`).
In the MVP: one global cron task at 09:00 UTC (can be overridden with env DIGEST_CRON).
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

log = logging.getLogger(__name__)


def _summarize_run(row, closes: list) -> dict:
    n = len(closes)
    won = sum(1 for c in closes if (c.pnl_usd or 0) > 0)
    pnl_total = sum(float(c.pnl_usd or 0) for c in closes)
    return {
        "run_id_short": str(row.run_id)[:8],
        "strategy": row.strategy_name,
        "symbol": row.symbol,
        "trades": n,
        "win_rate": (won / n * 100) if n else 0.0,
        "pnl": pnl_total,
    }


def render_digest(date_str: str, summaries: list[dict]) -> str:
    lines = [f"📊 #digest #{date_str}", f"Active runs: {len(summaries)}", ""]
    total = 0.0
    for sm in summaries:
        sign = "+" if sm["pnl"] >= 0 else ""
        lines.append(
            f"#run_{sm['run_id_short']} {sm['strategy']} {sm['symbol']}: "
            f"{sm['trades']} trades · WR {sm['win_rate']:.0f}% · "
            f"P&L {sign}${sm['pnl']:.2f}"
        )
        total += sm["pnl"]
    sign = "+" if total >= 0 else ""
    lines.append("")
    lines.append(f"Total: {sign}${total:.2f}")
    return "\n".join(lines)


def collect_summaries(session_factory) -> tuple[list[dict], dict[int, list[dict]]]:
    """Fetches active runs + close events for the last 24h.

    Returns (all_summaries, by_chat_id) where by_chat_id is a dict digest_chat→list[summary].
    """
    from sqlalchemy import select

    from algotrading_platform.persistence.models import Close, Run

    cutoff = datetime.now(UTC) - timedelta(hours=24)
    all_summaries: list[dict] = []
    by_chat: dict[int, list[dict]] = {}
    with session_factory() as s:
        active_runs = s.execute(
            select(Run).where(Run.status.in_(["running", "starting"]))
        ).scalars().all()
        for r in active_runs:
            closes = s.execute(
                select(Close).where(
                    Close.run_id == r.run_id,
                    Close.closed_at >= cutoff,
                )
            ).scalars().all()
            summary = _summarize_run(r, closes)
            all_summaries.append(summary)
            cfg = r.config_yaml or {}
            digest_chat = ((cfg.get("live") or {}).get("telegram") or {}).get("digest_chat")
            if digest_chat is not None:
                by_chat.setdefault(int(digest_chat), []).append(summary)
    return all_summaries, by_chat


async def send_digest(bot, session_factory) -> None:
    """Job, run by APScheduler."""
    date_str = datetime.now(UTC).strftime("%Y-%m-%d")
    _all, by_chat = collect_summaries(session_factory)
    if not by_chat:
        log.info("digest: no runs with digest_chat configured")
        return
    for chat_id, summaries in by_chat.items():
        text = render_digest(date_str, summaries)
        try:
            await bot.send_message(chat_id=chat_id, text=text)
        except Exception:
            log.exception("digest send failed for chat=%s", chat_id)


def schedule_digest(scheduler, bot, session_factory, cron_expr: str) -> None:
    """Registers the daily digest job in APScheduler."""
    from apscheduler.triggers.cron import CronTrigger

    trigger = CronTrigger.from_crontab(cron_expr, timezone="UTC")
    scheduler.add_job(send_digest, trigger=trigger, args=[bot, session_factory], id="daily_digest", replace_existing=True)
    log.info("digest scheduled cron=%s", cron_expr)
