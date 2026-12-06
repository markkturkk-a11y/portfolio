"""Reference data the planners depend on.

listing   /iss/history/engines/{e}/markets/{m}/listing (limit=1000 exactly, else 100): every security that ever had
          history on the market, per board, with history_from / history_till. Snapshot per market (overwritten).
          -> lake/listing/engine={e}/market={m}/listing.parquet
totals    /iss/history/engines/stock/totals/securities?date=D : the whole stock market in one page (pseudo-boards
          MRKT order book, ADRS negotiated, MRAD, TOTL incl. repo) with VALUE / NUMTRADES / ISSUESIZE /
          capitalisation -- the liquidity basis for tiers. Since 2011-12-19. One task per month.
          -> lake/totals/year={Y}/{YYYY-MM}.parquet
"""
from __future__ import annotations

import datetime as dt

from ..blocks import block_table, concat
from ..state import Task
from ..store import lake_file, write_parquet
from .base import Ctx, Dataset, get_retry_empty, month_days, months, pages_cursor, register, today_msk

LISTING_MARKETS = [
    ("stock", "shares"), ("stock", "bonds"), ("state", "bonds"), ("stock", "index"), ("currency", "selt"),
    ("currency", "index"), ("currency", "otcindices"), ("futures", "forts"), ("futures", "options"),
    ("stock", "foreignshares"), ("otc", "shares"), ("stock", "ndm"), ("stock", "gcc"), ("stock", "deposit"),
    ("stock", "ccp"), ("stock", "repo"),
]


@register
class Listing(Dataset):
    name = "listing"
    lane = "iss"
    description = "all securities ever listed per market and board (history_from/till)"

    async def plan(self, ctx: Ctx, **_) -> list[Task]:
        return [self.task(f"{e}/{m}", i, engine=e, market=m) for i, (e, m) in enumerate(LISTING_MARKETS)]  # phase 0

    async def run(self, ctx: Ctx, task: Task) -> int:
        e, m = task.p["engine"], task.p["market"]
        path = f"/history/engines/{e}/markets/{m}/listing"
        tables, start = [], 0
        while True:
            doc = await get_retry_empty(ctx, "iss", path, {"limit": 1000, "start": start}, "securities")
            t = block_table(doc, "securities")
            if t.num_columns:
                tables.append(t)
            if t.num_rows < 1000:
                break
            start += t.num_rows
        table = concat(tables)
        return write_parquet(lake_file(ctx.paths, "listing", f"engine={e}", f"market={m}", name="listing"), table,
                             {"dataset": self.name, "key": task.key, "src": path})


@register
class Totals(Dataset):
    name = "totals"
    lane = "iss"
    description = "whole stock market per day (VALUE, NUMTRADES, capitalisation) since 2011-12-19"
    first = dt.date(2011, 12, 19)

    async def plan(self, ctx: Ctx, start: str | None = None, **_) -> list[Task]:
        lo = max(self.first, dt.date.fromisoformat(start)) if start else self.first
        return [self.task(f"{y:04d}-{m:02d}", 1e5 + (2100 - y) * 100 + (13 - m), year=y, month=m)   # phase 0
                for y, m in months(lo, today_msk())]

    async def run(self, ctx: Ctx, task: Task) -> int:
        y, m = task.p["year"], task.p["month"]
        path = "/history/engines/stock/totals/securities"
        tables = []
        for d in month_days(y, m, self.first, today_msk()):
            t = await pages_cursor(ctx, "iss", path, {"date": d.isoformat()}, "securities")
            if t.num_rows:
                tables.append(t)
        table = concat(tables)
        if not table.num_rows:
            return 0
        return write_parquet(lake_file(ctx.paths, "totals", f"year={y}", name=f"{y:04d}-{m:02d}"), table,
                             {"dataset": self.name, "key": task.key, "src": path})
