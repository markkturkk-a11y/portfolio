"""Dataset plumbing: the context handed to handlers, the registry, and ISS pagination helpers.

A dataset module defines a subclass of Dataset and registers it with @register:
    name      unique id (also the lake folder)
    lane      which collector process runs it: 'iss' (main), 'ticks' (iss, tick history), 'apim' (token)
    async plan(ctx, **opts) -> list[Task]      enumerate work (may call the API: listings, dates)
    async run(ctx, task) -> int                fetch + write one task's output; return rows written
Handlers must be idempotent: rerunning a task rewrites the same file(s).
"""
from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass, field

import pyarrow as pa

from ..blocks import block_table, concat, cursor
from ..config import Paths
from ..http import Client
from ..state import State, Task

log = logging.getLogger("moexdata.datasets")

REGISTRY: dict[str, "Dataset"] = {}


def register(cls):
    inst = cls()
    if inst.name in REGISTRY:
        raise ValueError(f"duplicate dataset {inst.name}")
    REGISTRY[inst.name] = inst
    return cls


class IncompleteData(Exception):
    """Fewer rows than the cursor TOTAL (or a failed consistency check): retry the task."""


class RetryLater(Exception):
    """Not a failure: the data is not there yet (not published, outside the session window...). The runner puts the
    task back to pending after `seconds` without spending an attempt."""

    def __init__(self, msg: str, seconds: float = 1800):
        super().__init__(msg)
        self.seconds = seconds


@dataclass
class Ctx:
    paths: Paths
    state: State
    clients: dict[str, Client]          # 'iss', 'apim'
    requests: int = 0                   # requests made by the current task (set by the runner)
    extra: dict = field(default_factory=dict)

    def client(self, host: str) -> Client:
        return self.clients[host]

    async def get(self, host: str, path: str, params: dict | None = None) -> dict:
        self.requests += 1
        return await self.clients[host].get(path, params)


class Dataset:
    name = ""          # the lake folder, or a prefix of the folders when the dataset writes several tables
    lane = "iss"
    host = "iss"
    description = ""

    async def plan(self, ctx: Ctx, **opts) -> list[Task]:
        raise NotImplementedError

    async def run(self, ctx: Ctx, task: Task) -> int:
        raise NotImplementedError

    def task(self, key: str, priority: float, **params) -> Task:
        return Task(self.name, key, self.lane, priority, params)


# ── pagination helpers ──────────────────────────────────────────────────────────────────────────────────────────────
async def get_retry_empty(ctx: Ctx, host: str, path: str, params: dict, block: str, slow_s: float = 1.5,
                          tries: int = 3) -> dict:
    """ISS sometimes answers a slow request with an empty page that has data on retry (ISS_API §2.6)."""
    doc = await ctx.get(host, path, params)
    for _ in range(tries - 1):
        b = doc.get(block)
        if not (isinstance(b, dict) and not b.get("data") and doc.get("_elapsed", 0) > slow_s):
            break
        doc = await ctx.get(host, path, params)
    return doc


async def pages_cursor(ctx: Ctx, host: str, path: str, params: dict, block: str,
                       page_size: int | None = None) -> pa.Table:
    """start= pagination checked against `<block>.cursor` TOTAL (history, AlgoPack, analytics...)."""
    tables, start, total = [], 0, None
    while True:
        q = {**params, "start": start}
        if page_size:
            q["limit"] = page_size
        doc = await get_retry_empty(ctx, host, path, q, block)
        t = block_table(doc, block)
        cur = cursor(doc, block)
        if cur is not None:
            total = cur.get("TOTAL")
        if t.num_rows == 0:
            if t.num_columns:
                tables.append(t)
            break
        tables.append(t)
        start += t.num_rows
        if total is not None and start >= total:
            break
        if total is None and page_size and t.num_rows < page_size:
            break
    out = concat(tables)
    if total is not None and out.num_rows < total:
        # ISS sometimes overstates TOTAL (FORTS history by date for the last ~2 weeks: 865 vs 739 real rows).
        # Accept only if a fresh page at start=<rows received> is empty on two attempts; otherwise it is real loss.
        for _ in range(2):
            doc = await ctx.get(host, path, {**params, "start": out.num_rows, **({"limit": page_size} if page_size
                                                                               else {})})
            if block_table(doc, block).num_rows:
                raise IncompleteData(f"{path} {params}: {out.num_rows} rows < TOTAL {total} and more rows exist")
        ctx.extra.setdefault("notes", []).append(f"cursor TOTAL {total} > rows {out.num_rows} ({path} {params})")
    return out


def _fingerprint(t: pa.Table) -> int:
    return hash(tuple(tuple(t.column(c).to_pylist()) for c in t.column_names))


async def pages_short(ctx: Ctx, host: str, path: str, params: dict, block: str, page: int,
                      max_rows: int | None = 5_000_000) -> pa.Table:
    """start= pagination without a cursor: stop at a page shorter than `page` (candles 500, yields 100...).

    Guards: (1) a server that ignores `start` returns the same page again -> IncompleteData instead of looping
    forever; (2) `max_rows` bounds a runaway walk; (3) an EMPTY page right after a full page may be a false empty
    answer (ISS_API §2.6): confirm once with a different URL (`iss.only=<block>` bypasses the 5-second server cache)
    and raise IncompleteData if rows appear."""
    tables, start, prev = [], 0, None
    while True:
        doc = await get_retry_empty(ctx, host, path, {**params, "start": start}, block)
        t = block_table(doc, block)
        if t.num_rows == 0 and start and start % page == 0:
            again = block_table(await ctx.get(host, path, {**params, "start": start, "iss.only": block}), block)
            if again.num_rows:
                raise IncompleteData(f"{path} {params}: empty page at start={start} but rows exist on retry")
        if t.num_columns:
            tables.append(t)
        if t.num_rows < page:
            break
        fp = _fingerprint(t)
        if fp == prev:
            raise IncompleteData(f"{path} {params}: page at start={start} repeats the previous one (start ignored?)")
        prev = fp
        start += t.num_rows
        if max_rows and start > max_rows:
            raise IncompleteData(f"{path} {params}: more than {max_rows} rows -- runaway pagination?")
    return concat(tables)


# ── dates ───────────────────────────────────────────────────────────────────────────────────────────────────────────
def days(start: dt.date, end: dt.date, newest_first: bool = True) -> list[dt.date]:
    n = (end - start).days + 1
    out = [start + dt.timedelta(days=i) for i in range(max(n, 0))]
    return out[::-1] if newest_first else out


def months(start: dt.date, end: dt.date, newest_first: bool = True) -> list[tuple[int, int]]:
    out, y, m = [], start.year, start.month
    while (y, m) <= (end.year, end.month):
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out[::-1] if newest_first else out


def month_days(y: int, m: int, lo: dt.date | None = None, hi: dt.date | None = None) -> list[dt.date]:
    first = dt.date(y, m, 1)
    last = (dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1))
    first, last = max(first, lo or first), min(last, hi or last)
    return days(first, last, newest_first=False)


def today_msk() -> dt.date:
    return (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=3)).date()


async def market_dates(ctx: Ctx, engine: str, market: str, host: str = "iss") -> tuple[dt.date, dt.date]:
    """(from, till) of daily history of a market: /iss/history/engines/{e}/markets/{m}/dates."""
    doc = await ctx.get(host, f"/history/engines/{engine}/markets/{market}/dates")
    b = doc["dates"]
    r = dict(zip(b["columns"], b["data"][0]))
    return dt.date.fromisoformat(r["from"]), dt.date.fromisoformat(r["till"])
