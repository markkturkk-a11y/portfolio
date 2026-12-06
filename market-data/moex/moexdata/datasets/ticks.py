"""Tick history (every trade) per market and day -- the undocumented, anonymous
    /iss/history/engines/{engine}/markets/{market}/trades?date=D&tradeno=N
5000 rows per page, `tradeno` is an exclusive cursor, a page < 5000 ends the day (ISS_API §9.3).

Traps handled here:
- FORTS TRADENO > 2^53: parsed from JSON as Python int, stored int64;
- FORTS numbers are ascending but not chronological (groups of instruments) -- order is kept as served;
- currency/selt before ~2018-12: every TRADENO is 0, only the first 5000 trades of a day exist -> the file is
  written and flagged truncated=true in its metadata (and in the task error field for reporting);
- FORTS/options `date` is the trading (clearing) session, other markets use the calendar date.
Output: lake/ticks/market={m}/year={Y}/{YYYY-MM-DD}.parquet (no file for days without trades).
"""
from __future__ import annotations

import datetime as dt

import pyarrow as pa

from ..blocks import block_table, concat
from ..state import Task
from ..store import lake_file, write_parquet
from .base import Ctx, Dataset, IncompleteData, RetryLater, days, get_retry_empty, register, today_msk

PAGE = 5000

# market -> (engine, first date with ticks, band). Bands order the queue (lower first):
#   0: bonds (first-wave core);  1: shares + FORTS, interleaved by year, newest first;
#   2: shares/FORTS before 2014; 3: FX; 4: options; 5: repo / ccp / gcc (the deferred long tail)
MARKETS = {
    "bonds": ("stock", dt.date(2000, 1, 3), 0),
    "shares": ("stock", dt.date(2000, 1, 3), 1),
    "forts": ("futures", dt.date(2014, 1, 9), 1),
    "selt": ("currency", dt.date(2000, 1, 3), 3),
    "options": ("futures", dt.date(2011, 1, 10), 4),
    "repo": ("stock", dt.date(2011, 1, 3), 5),
    "ccp": ("stock", dt.date(2013, 2, 1), 5),
    "gcc": ("stock", dt.date(2016, 2, 1), 5),
}
MARKET_ORDER = {"bonds": 0, "shares": 0, "forts": 1, "selt": 0, "options": 0, "repo": 0, "ccp": 1, "gcc": 2}


def priority(market: str, d: dt.date) -> float:
    engine, first, band = MARKETS[market]
    if band == 1 and d.year < 2014:
        band = 2
    # within a band: newest year first, markets interleaved per year, newest day first
    return band * 1e7 + (2100 - d.year) * 1e4 + MARKET_ORDER[market] * 1e3 + (400 - d.timetuple().tm_yday)


def _history_activity(ctx: Ctx, engine: str, market: str, d: dt.date) -> float:
    """Trades (numtrades, else volume) that the collected daily history shows for the market on `d`; 0 when the month
    file is missing or has no such day (then an empty tick day is accepted as is)."""
    f = ctx.paths.lake / "history" / f"engine={engine}" / f"market={market}" / f"year={d.year}" / f"{d:%Y-%m}.parquet"
    if not f.exists():
        return 0.0
    import pyarrow.compute as pc
    import pyarrow.parquet as pq
    names = pq.ParquetFile(f).schema_arrow.names
    col = "numtrades" if "numtrades" in names else "volume"
    if col not in names or "tradedate" not in names:
        return 0.0
    t = pq.read_table(f, columns=["tradedate", col])
    t = t.filter(pc.equal(t["tradedate"], d))
    return float(pc.sum(t[col]).as_py() or 0.0)


@register
class Ticks(Dataset):
    name = "ticks"
    lane = "ticks"
    description = "every trade of a market per day (anonymous tick history)"

    async def plan(self, ctx: Ctx, markets: list[str] | None = None, start: str | None = None,
                   end: str | None = None, **_) -> list[Task]:
        end_d = dt.date.fromisoformat(end) if end else today_msk() - dt.timedelta(days=1)
        out = []
        for m in markets or list(MARKETS):
            engine, first, _ = MARKETS[m]
            lo = max(first, dt.date.fromisoformat(start)) if start else first
            # calendar days: working Saturdays and weekend sessions exist, empty days cost one request
            for d in days(lo, end_d):
                out.append(self.task(f"{m}/{d.isoformat()}", priority(m, d), market=m, engine=engine,
                                     date=d.isoformat()))
        return out

    async def run(self, ctx: Ctx, task: Task) -> int:
        m, engine, date = task.p["market"], task.p["engine"], task.p["date"]
        path = f"/history/engines/{engine}/markets/{m}/trades"
        tables: list[pa.Table] = []
        last = None
        truncated = False
        while True:
            q = {"date": date}
            if last is not None:
                q["tradeno"] = last
            doc = await get_retry_empty(ctx, "iss", path, q, "trades")
            t = block_table(doc, "trades")
            if t.num_rows == 0 and last is not None:
                # an empty page right after a full one may be a false empty: confirm on a differently spelled URL
                again = block_table(await ctx.get("iss", path, {**q, "iss.only": "trades"}), "trades")
                if again.num_rows:
                    raise IncompleteData(f"{m} {date}: false empty page after tradeno {last}")
            if t.num_rows == 0:
                break
            tables.append(t)
            tn = t.column("tradeno")
            nxt = tn[t.num_rows - 1].as_py()
            if t.num_rows < PAGE:
                break
            if nxt == 0 or nxt == last:
                truncated = True          # FX before ~2018-12: TRADENO=0, cannot page further
                break
            last = nxt
        table = concat(tables)
        d = dt.date.fromisoformat(date)
        if table.num_rows == 0:
            # ISS publishes a closed day by ~02:00 MSK next day: an empty answer for today, or for yesterday
            # before 06:00 MSK, means "not yet" -- not "no trades"
            now = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=3)
            if d >= now.date() or (d == now.date() - dt.timedelta(days=1) and now.hour < 6):
                raise RetryLater(f"{m} {date}: no trades published yet", 1800)
            expected = _history_activity(ctx, engine, m, d)
            if expected:
                # the daily history of this market/day shows trading: an empty tick answer is a fault, not "no trades"
                again = block_table(await ctx.get("iss", path, {"date": date, "iss.only": "trades"}), "trades")
                if again.num_rows == 0:
                    # a hole on the ISS side (shares/forts/selt/ccp 2026-01..06 are not served, D-030): not "no
                    # trades" and not the collector's fault -- look again weekly in case MOEX repairs it
                    raise RetryLater(f"{m} {date}: ISS serves no ticks though history shows activity ({expected:g})",
                                     7 * 86400)
                raise IncompleteData(f"{m} {date}: first page came back empty, retry")
            return 0
        write_parquet(lake_file(ctx.paths, "ticks", f"market={m}", f"year={d.year}", name=date), table,
                      {"dataset": self.name, "key": task.key, "src": path, "truncated": truncated})
        if truncated:
            ctx.extra["note"] = "truncated_day"
        return table.num_rows
