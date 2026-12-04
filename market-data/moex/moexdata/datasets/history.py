"""Daily history of whole markets by date (every security of the market/board that day):
    /iss/history/engines/{engine}/markets/{market}[/boards/{board}]/securities?date=D   (100 rows/page, cursor)
One task = one market-month; output lake/history/engine={e}/market={m}/year={Y}/{YYYY-MM}.parquet.
The current month is rewritten by the daily job. Rows are raw prices (not split-adjusted), incl. days without
trades while a security is listed (ISS_API §9.1). Variants:
  history            session total (default tradingsession=3)
  history_weekend    weekend session rows of shares and bonds (tradingsession=5, since 2025-03-01)
Tail refresh (TAIL_REFRESH): when a month file already exists, a re-run keeps the stored days before
(last stored date - 4) and re-fetches only the rest -- the daily job re-runs open months cheaply. Pass
params full=true to re-fetch a whole month.
"""
from __future__ import annotations

import datetime as dt

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from ..blocks import concat
from ..state import Task
from ..store import lake_file, write_parquet
from .base import (Ctx, Dataset, IncompleteData, market_dates, month_days, months, pages_cursor, register,
                   today_msk)

# (engine, market, extra params, queue base). Queue base = phase * 1e9 + order inside the phase
# (BACKFILL_PLAN §4: phase 1 money market -> shares/bonds daily; 3 indices; 4 FX; 5 derivatives; 7 long tail).
P = 1e9
TAIL_REFRESH = True
MARKETS: dict[str, tuple[str, str, dict, float]] = {
    "stock/gcc": ("stock", "gcc", {}, 1 * P),
    "stock/deposit": ("stock", "deposit", {}, 1 * P),
    "currency/index": ("currency", "index", {}, 1 * P + 1e7),       # FX fixings (money-market block)
    "stock/shares": ("stock", "shares", {}, 1 * P + 2e7),
    "stock/bonds": ("stock", "bonds", {}, 1 * P + 2e7),
    "state/bonds": ("state", "bonds", {}, 1 * P + 3e7),
    "stock/index": ("stock", "index", {}, 3 * P),
    "currency/selt": ("currency", "selt", {}, 4 * P),
    "futures/forts": ("futures", "forts", {}, 5 * P),
    "futures/options": ("futures", "options", {"numtrades": 1}, 5 * P + 1e7),
    "stock/ccp": ("stock", "ccp", {}, 7 * P),
    "stock/repo": ("stock", "repo", {}, 7 * P),
    "stock/ndm": ("stock", "ndm", {}, 7 * P + 1e7),
    "stock/foreignshares": ("stock", "foreignshares", {}, 7 * P + 1e7),
    "stock/foreignndm": ("stock", "foreignndm", {}, 7 * P + 2e7),
    "stock/otc": ("stock", "otc", {}, 7 * P + 2e7),
    "otc/shares": ("otc", "shares", {}, 7 * P + 2e7),
    "stock/mamc": ("stock", "mamc", {}, 7 * P + 2e7),
    "stock/qnv": ("stock", "qnv", {}, 7 * P + 2e7),
}


def _priority(base: float, y: int, m: int) -> float:
    return base + (2100 - y) * 100 + (13 - m)          # newest month first


@register
class History(Dataset):
    name = "history"
    lane = "iss"
    description = "daily history of every security of a market, by date (session total)"
    session_params: dict = {}
    only: list[str] | None = None
    first_date: dt.date | None = None

    async def plan(self, ctx: Ctx, markets: list[str] | None = None, start: str | None = None,
                   end: str | None = None, **_) -> list[Task]:
        out = []
        for key in markets or self.only or list(MARKETS):
            engine, market, extra, band = MARKETS[key]
            try:
                lo, hi = await market_dates(ctx, engine, market)
            except Exception as e:  # a market without /dates -> skip, logged
                ctx.extra.setdefault("plan_errors", []).append(f"{key}: {e}")
                continue
            if self.first_date:
                lo = max(lo, self.first_date)
            if start:
                lo = max(lo, dt.date.fromisoformat(start))
            hi = min(dt.date.fromisoformat(end) if end else today_msk(), max(hi, today_msk()))
            for y, m in months(lo, hi):
                out.append(self.task(f"{key}/{y:04d}-{m:02d}", _priority(band, y, m), engine=engine,
                                     market=market, year=y, month=m, lo=lo.isoformat(), hi=hi.isoformat(),
                                     extra={**extra, **self.session_params}))
        return out

    async def run(self, ctx: Ctx, task: Task) -> int:
        p = task.p
        path = f"/history/engines/{p['engine']}/markets/{p['market']}/securities"
        lo, hi = dt.date.fromisoformat(p["lo"]), min(dt.date.fromisoformat(p["hi"]), today_msk())
        out_file = lake_file(ctx.paths, self.name, f"engine={p['engine']}", f"market={p['market']}",
                             f"year={p['year']}", name=f"{p['year']:04d}-{p['month']:02d}")
        tables = []
        if TAIL_REFRESH and out_file.exists() and not p.get("full"):
            # tail refresh (daily job): keep stored days before (last stored date - 4), re-fetch the rest
            stored = pq.read_table(out_file, partitioning=None)   # no hive columns from the path
            dates = [x for x in stored.column("tradedate").to_pylist() if x is not None]
            if dates:
                cut = max(dates) - dt.timedelta(days=4)
                keep = stored.filter(pc.less(stored.column("tradedate"), pa.scalar(cut, pa.date32())))
                if keep.num_rows:
                    tables.append(keep.replace_schema_metadata(None))
                lo = max(lo, cut)
        for d in month_days(p["year"], p["month"], lo, hi):
            t = await pages_cursor(ctx, "iss", path, {"date": d.isoformat(), **p.get("extra", {})}, "history")
            if t.num_rows and "tradedate" in t.column_names:
                bad = [x for x in t.column("tradedate").to_pylist() if x is not None and x != d]
                if bad:
                    raise IncompleteData(f"{path} date={d}: rows for other dates {bad[:3]}")
            if t.num_rows:
                tables.append(t)
        table = concat(tables)
        if table.num_rows == 0:
            return 0
        write_parquet(out_file, table,
                      {"dataset": self.name, "key": task.key, "src": path, "params": p.get("extra", {})})
        return table.num_rows


@register
class HistoryWeekend(History):
    name = "history_weekend"
    description = "weekend-session rows (tradingsession=5) of shares and bonds, since 2025-03-01"
    session_params = {"tradingsession": 5}
    # bonds trade in weekend sessions too (TQCB 2026-09-20: 3 207 rows with trades; empty on earlier weekends)
    only = ["stock/shares", "stock/bonds"]
    first_date = dt.date(2025, 3, 1)
