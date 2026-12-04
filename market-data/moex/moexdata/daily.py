"""Daily incremental update of the lake (BACKFILL_PLAN §6): the planner of the daily / post / weekly / monthly /
snapshot jobs. Documentation (Russian): docs/datasets/daily.md.

    python -m moexdata.daily [--root R] [--job daily|post|weekly|monthly|snapshots] [--slot HHMM] [--date D]
                             [--dry-run] [--dump FILE] [--no-wait] [--force] [--no-auto] [--only id,id] [--list]

The job downloads no market data. It decides WHAT has to be (re)fetched and changes the shared task queue only
through State.add / State.requeue_with, using the datasets' own plan() functions; the lanes (iss / ticks / apim)
do the work. Datasets that are not registered are skipped by name; datasets registered but never planned by the
backfill are left alone (the backfill decides when a dataset starts) -- except forward-only data, which expires.

Anchors
    D  last trading day whose results ISS has published. Start condition: `till` of
       /iss/history/engines/stock/markets/{shares,bonds}/dates >= the last trading day of the exchange calendar
       (/iss/engines/currency timetable + dailytable). Polled every 10 min for up to 3 h, then the job goes on with
       D = the last published day (flag ready=false). --date skips the check.
    Y  last calendar day that belongs to D: min(today-1, next trading day - 1) -- weekend sessions, ticks, AlgoPack.
Item window = [D - back trading days (or calendar days), D or Y], widened back to the day after the previous run
(catch-up, at most 62 days back; an item's own longer window is kept). Modes (Item.mode):
    window   plan(start, end) over the window; tasks whose period (day / month / year, from params or key) overlaps
             the window are re-run: done/failed -> requeued, pending -> daily band, missing -> added. Month files are
             rewritten as a whole (history, totals: the current month task).
    history  window over the markets already planned in the queue (dead markets skipped)
    ticks    window, but done days are final: only missing / failed / pending (+ one retry of 0-row trading days)
    replan   the dataset's documented daily call (refresh options); what the plan itself requeued, new tasks and
             pending tasks of the window go to the daily band -- nothing else is re-run by this job
    all      every task the plan returns is re-run (snapshots, stale-unit lists)
    extend   add-only: new tasks only
    candles  extension of the planned universes (new instruments / tier members, add-only) + re-run of the current
             period of every instrument that traded in the window (tail refresh; budgeted only without TAIL_REFRESH)
             + forced: one whole re-fetch of every candle file of a secid after its split, final candles of expiring
             FORTS contracts
Priorities: daily band DAILY_BASE (-5e8) + item rank * 1e6 + order -- after the forward-only tasks (P_FWD -2e9 ...,
datasets/forward.py) and before every backfill phase (>= 0); band 'own' keeps the plan's priority, 'maint' puts the
tasks after every backfill phase (9e9 + ...).
Also: events of §6.4 (splits, changeover, FORTS expiries, new / delisted / relisted / renamed listings) ->
lake/daily_events/year=Y/{run_date}.parquet; completeness QA (§7) from the `verify` dataset's results in lake/quality
(requeue the suggested tasks with full=true, 6 attempts, then logs/daily/incidents.log); failed 'unknown dataset' tasks of lanes that
were started before a module existed are requeued; a summary log (logs/daily/*.json, logs/daily.log) with the exact
queue diff (added / requeued / bumped per dataset).
--dry-run works on a private copy of state/tasks.sqlite: every plan() runs (requests are made) but the real queue,
kv and lake stay untouched; the summary prints exactly what would change (--dump FILE lists every changed task).
The item table can be overridden without code changes by <root>/daily_jobs.json (see docs/datasets/daily.md).
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import csv
import datetime as dt
import inspect
import json
import logging
import math
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any, NamedTuple

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from . import aio
from .blocks import rows as block_rows
from .config import Paths, paths as get_paths, token
from .datasets import REGISTRY, Ctx
from .datasets.base import pages_cursor, today_msk
from .http import Client
from .state import State, Task
from .store import lake_file, read_meta, write_parquet

log = logging.getLogger("moexdata.daily")

DAILY_BASE = -5e8           # daily band: after forward-only (-2e9 ...) and urgent checks (-1e9), before phase 0
ITEM_STEP = 1e6
BAND_LO, BAND_HI = -6e8, -1e8   # priorities of tasks put into the daily band by this job (backlog report)
MAINT_BASE = 9e9            # maintenance band: after every backfill phase (0 .. 8)
P = 1e9
MAX_CATCHUP_DAYS = 62
REQUIRED_MARKETS = ["stock/shares", "stock/bonds"]            # start condition
INFO_MARKETS = ["stock/index", "currency/selt", "futures/forts"]
DEFAULT_CANDLES_BUDGET = 8000   # estimated requests per day for re-runs of year-keyed candle tasks (see _candles)
DEFAULT_CANDLES_BUDGET_IDLE = 60000   # the same once lane iss has no backfill task left
CANDLE_PAGE = 500
QA_MAX_ATTEMPTS = 6             # BACKFILL_PLAN §6.4: "after 6 failures, log it in the incident journal"
QA_DAYS = 40
ZERO_TICK_MARKETS = {"shares", "bonds", "selt", "forts", "options"}   # trade every trading day
# forward-only slots (docs/datasets/forward.md §5): 23:57 finished session, 00:30 snapshots after the evening clearing
# (+ fallback), 06:30 specs before the morning session, 10:30 catch-up (previous_session), 19:10 Sat/Sun weekend
# session + FORTS checkpoint, 19:30 CBR rates
SNAPSHOT_SLOTS = ["2357", "0030", "0630", "1030", "1910", "1930"]
D1 = dt.timedelta(days=1)
MSK = dt.timedelta(hours=3)


# ── job items ───────────────────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class Item:
    """One line of the job table (see the module docstring for the modes).

    datasets     candidate dataset names; every registered one is processed, the others are reported as missing
    back         trading days before D (window start); calendar_back = calendar days instead
    anchor       window end: 'D' or 'Y'
    inject       window/history/ticks: pass start/end to plan(): 'month' = first day of the window's month (month
                 files are rewritten whole), 'day' = the window start
    requeue_done window/history/all: re-run done tasks of the window (False: only missing / failed / pending)
    new_daily    new tasks outside the window also go to the daily band (else they keep the plan's priority)
    band         'daily' | 'own' (never change priorities) | 'maint' (after the whole backfill)
    key_re       only tasks whose key matches (regex)
    window       'prev_month' = the calendar month before the month of D (monthly archive jobs)
    cap          more tasks than this for the daily band -> nothing is re-run (plan ignored the window?), add-only
    planned_only skip a dataset without tasks in the queue (the backfill decides when a dataset starts)
    barrier      the job waits (bounded) until these tasks are done before the events step (reference snapshots)
    slots        snapshots job: slots the item belongs to
    weekdays     only on these ISO weekdays of the run date (6 = Saturday, 7 = Sunday); None = every day
    opts values starting with '@' are dates: @D, @Y, @T (today), @LO, @HI with +/-N days (e.g. '@D-7'); '@SLOT'.
    """
    id: str
    datasets: list[str]
    job: str = "daily"
    mode: str = "window"
    back: int = 2
    calendar_back: int | None = None
    anchor: str = "D"
    inject: str | None = None
    opts: dict = field(default_factory=dict)
    requeue_done: bool = True
    new_daily: bool = False
    key_re: str | None = None
    window: str | None = None
    band: str = "daily"
    cap: int = 3000
    planned_only: bool = True
    barrier: bool = False
    slots: list[str] | None = None
    weekdays: list[int] | None = None
    note: str = ""


MONEY = ["rusfar_stats", "sdfi_curves", "fixing_stats", "indicative_rates", "otcindices", "money_candles"]
ALGOPACK_FO_ORDERSTATS = r"^fo/orderstats/"

ITEMS: list[Item] = [
    # -- daily (§6.2), in execution order (= priority order inside the daily band) --------------------------------
    Item("listing", ["listing"], mode="all", cap=100, barrier=True, note="R1 listings of 16 markets -> listing diff"),
    Item("refdata", ["refdata"], mode="all", cap=100, barrier=True,
         note="R3: engines/calendars, changeover, splits, FORTS/options series, sessions, market dates"),
    Item("history_shares", ["history"], mode="history", back=4, inject="month", opts={"markets": ["stock/shares"]},
         note="S1: D-4..D, the Monday total includes the weekend; current month file rewritten"),
    Item("history_weekend", ["history_weekend"], mode="history", back=4, anchor="Y", inject="month",
         opts={"markets": "*"}, note="S2: tradingsession=5 rows dated Sat/Sun"),
    Item("history_other", ["history"], mode="history", back=2, inject="month",
         opts={"markets": "*", "exclude": ["stock/shares"]},
         note="bonds, index, FX, FORTS, options, money market, long tail: D-2..D, markets planned by the backfill"),
    Item("totals", ["totals"], back=2, inject="month", note="R4 tier basis, ISSUESIZE"),
    Item("bond_yields", ["bond_yields"], back=2, inject="day", note="B3 D-2..D"),
    Item("zcyc", ["zcyc"], mode="replan", opts={"refresh_days": 3}, new_daily=True, note="B5 EOD curve"),
    Item("zcyc_intraday", ["zcyc_intraday"], mode="replan", opts={"refresh_days": 2}, new_daily=True),
    Item("bondization_window", ["bondization"], mode="replan", opts={"mode": "recent"}, new_daily=True,
         note="B4 window [D-7, D+400]: floaters get coupon values late"),
    Item("monthendaccints", ["monthendaccints"], mode="replan", new_daily=True, note="B6: new month-end dates"),
    Item("money", MONEY, back=2, inject="month", new_daily=True,
         note="M2-M4: RUSFAR stats, SPFI curves, fixings, indicatives, OTC FX, GC/RUSFAR candles (tail re-fetch)"),
    Item("rusfar_attributes", ["rusfar_attributes"], mode="extend", new_daily=True, planned_only=False,
         note="dated snapshot, one a day"),
    Item("index_daily", ["index_daily"], back=2, anchor="Y", inject="month", new_daily=True,
         note="I1: current month of every session from the API"),
    Item("index_composition", ["index_weights"], back=2, inject="month", new_daily=True, note="I5 core, daily"),
    Item("index_calcbase", ["index_calcbase"], back=2, inject="month", new_daily=True, note="I6 IMOEX, current year"),
    Item("turnovers", ["ref_turnovers", "ref_capitalization"], mode="replan", new_daily=True,
         note="months whose file does not cover yesterday"),
    Item("algopack", ["algopack"], back=2, anchor="Y", inject="month", cap=5000,
         note="A1-A3 apim: D-2..Y re-run; plan() re-checks TOTAL of the last 7 days"),
    Item("algopack_fo_orderstats", ["algopack"], back=9, anchor="Y", inject="month", key_re=ALGOPACK_FO_ORDERSTATS,
         opts={"verify_days": 0}, cap=5000, note="fo/orderstats is published in batches 3-6 days late: re-read 9 days"),
    Item("algopack_catchup", ["algopack"], calendar_back=14, anchor="Y", inject="day", requeue_done=False,
         opts={"verify_days": 0}, cap=5000, note="dates published late / missed runs: only missing and failed"),
    Item("futoi", ["futoi_recent"], mode="replan", new_daily=True, note="F4: months of the last 16 days via apim"),
    Item("ticks", ["ticks"], mode="ticks", back=5, anchor="Y", inject="day", requeue_done=False, cap=5000,
         note="TK: calendar days of every planned market; done days are final"),
    Item("cards", ["ref_cards"], mode="replan", opts={"refresh": "missing"}, new_daily=True,
         note="R2/E4 cards of new instruments"),
    Item("forward_safety", ["fwd_trades", "fwd_index_ticks", "fwd_calendar"], mode="extend", band="own",
         planned_only=False, note="forward-only, keyed by session/day: re-plan in case the snapshot jobs did not run"),
    Item("candles", ["candles"], mode="candles", back=0, anchor="Y",
         note="current period of traded instruments; new instruments / tier members; splits; expiries"),
    Item("bars_from_ticks", ["bars_from_ticks"], mode="all", opts={"start": "@D-10"}, planned_only=False,
         note="derived 1/10/60-min bars of tick days fetched since the last run"),
    Item("verify_ticks", ["verify"], mode="all", opts={"checks": ["ticks_vs_history"], "since": "@D-40"},
         planned_only=False, note="§7 ticks = history NUMTRADES for the last ~40 days"),
    # -- post (04:30: after the ticks of D) -------------------------------------------------------------------------
    Item("post_bars", ["bars_from_ticks"], job="post", mode="all", opts={"start": "@D-10"}, planned_only=False),
    Item("post_verify", ["verify"], job="post", mode="all", opts={"checks": ["ticks_vs_history"], "since": "@D-40"},
         planned_only=False),
    # -- weekly (§6.3) ---------------------------------------------------------------------------------------------
    Item("bondization_full", ["bondization"], job="weekly", mode="replan", opts={"mode": "full"}, new_daily=True,
         cap=200, note="B4 full dated snapshot (~2 100 requests)"),
    Item("bondization_sec", ["bondization_sec"], job="weekly", mode="replan", new_daily=True,
         planned_only=False, note="B4 secids with no mass snapshot: plan() retries until full snapshot exists"),
    Item("index_analytics_list", ["index_analytics"], job="weekly", mode="all", note="I5 list of indices"),
    Item("index_tickers", ["index_tickers"], job="weekly", mode="all", cap=1000, note="/tickers of ~288 indices"),
    Item("index_weights_monthly", ["index_weights_monthly"], job="weekly", calendar_back=7, inject="month",
         new_daily=True, note="first composition of every month, other indices, current year"),
    Item("bars_from_ticks_extend", ["bars_from_ticks"], job="weekly", mode="extend", new_daily=True,
         note="BACKFILL_PLAN §2.3: historical 1/10/60-min bars for 2000-2011, backfill only (no start limit)"),
    Item("sdfi_list", ["sdfi_curves_list"], job="weekly", mode="extend", new_daily=True,
         planned_only=False),
    Item("futoi_tickers", ["futoi"], job="weekly", mode="replan", new_daily=True,
         note="new futoi tickers and months that became final (anonymous re-download)"),
    Item("cards_live", ["ref_cards"], job="weekly", mode="replan", opts={"refresh": "live"}, new_daily=True,
         note="cards of alive instruments older than 6 days (changed cards)"),
    Item("emitters", ["ref_emitters"], job="weekly", mode="replan", opts={"refresh": "missing"}, new_daily=True,
         planned_only=False, note="emitter IDs: plan() returns [] until EMITTER_ID cards exist"),
    Item("dividends_canary", ["ref_dividends"], job="weekly", mode="replan", planned_only=False, new_daily=True,
         note="plans nothing while /securities/{secid}/dividends is broken"),
    Item("ir_calendar", ["ir_calendar", "cci_ir_calendar"], job="weekly", mode="all", planned_only=False,
         note="/iss/cci/calendars/ir-calendar (no dataset yet)"),
    Item("verify_candles", ["verify"], job="weekly", mode="all",
         opts={"checks": ["candles_vs_history"], "since": "@D-7"}, planned_only=False,
         note="§7 candles = history VOLUME, stale-split detection"),
    Item("candles_sweep", ["candles"], job="weekly", mode="candles", calendar_back=7, anchor="Y", band="maint",
         note="current period of everything that traded this week, no budget, after the backfill"),
    # -- monthly (§6.3) --------------------------------------------------------------------------------------------
    Item("index_archive", ["index_daily"], job="monthly", window="prev_month", inject="month", new_daily=True,
         note="I1: the closed month from the monthly archive, checked against the API"),
    Item("algopack_recheck", ["algopack"], job="monthly", calendar_back=90, anchor="Y", inject="day",
         opts={"verify_days": 0}, cap=100000, note="re-run 90 days: retroactive recalculations (~34k requests, ~2 h apim)"),
    Item("turnovers_recent", ["ref_turnovers", "ref_capitalization"], job="monthly", mode="replan",
         opts={"recent": 2}, new_daily=True, note="late corrections of the last two months"),
    # -- forward-only snapshots (§5, §6.1; schedule of docs/datasets/forward.md §5) -----------------------------------
    Item("snap_session", ["fwd_trades", "fwd_index_ticks"], job="snapshots", mode="extend", band="own",
         planned_only=False, slots=["2357", "0030", "1030", "1910"],
         note="trades of the finished session (apim: FORTS/options aggressor+OI, shares/bonds), index values: 23:57 "
              "main run, 00:30 fallback, 10:30 catch-up (previous_session=1), 19:10 weekend-session days"),
    Item("snap_checkpoint", ["fwd_trades"], job="snapshots", mode="extend", band="own", planned_only=False,
         opts={"checkpoint": True, "markets": ["forts", "options"]}, slots=["1910"], weekdays=[6, 7],
         note="copy of the RUNNING FORTS/options session (Sat/Sun trades belong to Monday's session): insurance"),
    Item("snap_markets", ["fwd_snapshot"], job="snapshots", mode="extend", band="own", planned_only=False,
         opts={"at": "@SLOT"}, slots=["0030"],
         note="securities + marketdata of whole markets (FORTS/options specs of 00:30 included: same files as "
              "fwd_specs, so fwd_specs is not planned at 00:30)"),
    Item("snap_specs", ["fwd_specs"], job="snapshots", mode="extend", band="own", planned_only=False,
         opts={"at": "@SLOT"}, slots=["0630"], note="FORTS/options specs and margins before the morning session"),
    Item("snap_cbr", ["fwd_cbr"], job="snapshots", mode="extend", band="own", planned_only=False,
         opts={"at": "@SLOT"}, slots=["0030", "1930"], note="CBR rates: after midnight and after 19:00"),
    Item("snap_calendar", ["fwd_calendar"], job="snapshots", mode="extend", band="own", planned_only=False,
         slots=["0030"], note="timetable/dailytable/session schedule, settlement calendar"),
]
JOBS = ["daily", "post", "weekly", "monthly", "snapshots"]

# candles universes (datasets/candles.py UNIVERSES) -> interval classes the daily extension may use
T1_INTERVALS = {1, 10}
ALL_INTERVALS = {60, 24, 7, 31, 4}


# ── small helpers ───────────────────────────────────────────────────────────────────────────────────────────────────
class Row(NamedTuple):
    key: str
    status: str
    lane: str
    priority: float
    params: str
    rows: int | None
    requests: int | None
    updated: str


ROW_COLS = "key, status, lane, priority, params, rows, requests, updated"


def _iso(d) -> str | None:
    return d.isoformat() if d else None


def _month_start(d: dt.date) -> dt.date:
    return d.replace(day=1)


def _month_end(y: int, m: int) -> dt.date:
    return dt.date(y + (m == 12), m % 12 + 1, 1) - D1


def _glob_escape(s: str) -> str:
    return re.sub(r"([*?\[])", r"[\1]", s)


def _chunks(xs: list, n: int = 500):
    for i in range(0, len(xs), n):
        yield xs[i:i + n]


def _pdate(v) -> dt.date | None:
    if isinstance(v, dt.datetime):
        return v.date()
    if isinstance(v, dt.date):
        return v
    if isinstance(v, str) and len(v) >= 10:
        try:
            return dt.date.fromisoformat(v[:10])
        except ValueError:
            return None
    return None


def msk_day_start_utc(d: dt.date) -> str:
    """ISO UTC timestamp of 00:00 MSK of day d (comparable with tasks.updated)."""
    return (dt.datetime.combine(d, dt.time()) - MSK).replace(tzinfo=dt.timezone.utc).isoformat(timespec="seconds")


_DAY = re.compile(r"(?<!\d)(\d{4})-(\d{2})-(\d{2})(?!\d)")
_MON = re.compile(r"(?<!\d)(\d{4})-(\d{2})(?![\d-])")
_YEAR = re.compile(r"(?:^|/)(\d{4})$")


def task_period(key: str, params: dict | None) -> tuple[dt.date, dt.date] | None:
    """The data period a task writes: from params (date/day, year+month, from/till, year) or its key."""
    p = params or {}
    for k in ("date", "day", "tradedate"):
        d = _pdate(p.get(k))
        if d:
            return d, d
    y, m = p.get("year"), p.get("month")
    if isinstance(y, int) and isinstance(m, int) and 1 <= m <= 12:
        return dt.date(y, m, 1), _month_end(y, m)
    if isinstance(y, int):
        return dt.date(y, 1, 1), dt.date(y, 12, 31)
    for a, b in (("from", "till"), ("date_from", "date_till")):
        da, db = _pdate(p.get(a)), _pdate(p.get(b))
        if da and db:
            return da, db
    days = list(_DAY.finditer(key))
    if days:
        d = dt.date(*map(int, days[-1].groups()))
        return d, d
    mons = list(_MON.finditer(key))
    if mons:
        y, m = map(int, mons[-1].groups())
        if 1 <= m <= 12:
            return dt.date(y, m, 1), _month_end(y, m)
    ym = _YEAR.search(key)
    if ym:
        y = int(ym.group(1))
        return dt.date(y, 1, 1), dt.date(y, 12, 31)
    return None


def _resolve(v, env: "Env", lo: dt.date | None = None, hi: dt.date | None = None):
    """'@D-7' -> ISO date, '@SLOT' -> HHMM; applied recursively to opts."""
    if isinstance(v, dict):
        return {k: _resolve(x, env, lo, hi) for k, x in v.items()}
    if isinstance(v, list):
        return [_resolve(x, env, lo, hi) for x in v]
    if isinstance(v, str) and v.startswith("@"):
        if v == "@SLOT":
            return env.slot
        m = re.fullmatch(r"@(D|Y|T|LO|HI)([+-]\d+)?", v)
        if m:
            base = {"D": env.D, "Y": env.Y, "T": env.today, "LO": lo or env.D, "HI": hi or env.D}[m.group(1)]
            return (base + dt.timedelta(days=int(m.group(2) or 0))).isoformat()
    return v


async def _call_plan(ds, ctx: Ctx, opts: dict) -> list[Task]:
    """Call plan() with only the options it accepts (unless it takes **kwargs)."""
    sig = inspect.signature(ds.plan)
    if not any(p.kind == p.VAR_KEYWORD for p in sig.parameters.values()):
        opts = {k: v for k, v in opts.items() if k in sig.parameters}
    return list(await ds.plan(ctx, **opts))


# ── exchange calendar ───────────────────────────────────────────────────────────────────────────────────────────────
class Calendar:
    """Trading days of the exchange: /iss/engines/currency timetable (Mon-Fri) + dailytable exceptions (holidays,
    working Saturdays; since 2018-05-09). Session-3 history of shares/bonds/FORTS follows the same days; weekend
    sessions of shares are not trading days here (they belong to Monday's total)."""

    def __init__(self, week: dict[int, bool] | None = None, exceptions: dict[dt.date, bool] | None = None):
        self.week = week or {i: i <= 5 for i in range(1, 8)}
        self.exc = exceptions or {}

    @classmethod
    async def load(cls, ctx: Ctx) -> "Calendar":
        try:
            doc = await ctx.get("iss", "/engines/currency")
            week = {int(r["week_day"]): bool(r["is_work_day"]) for r in block_rows(doc, "timetable")}
            exc = {}
            for r in block_rows(doc, "dailytable"):
                d = _pdate(r.get("date"))
                if d:
                    exc[d] = bool(r["is_work_day"])
            if len(week) == 7:
                return cls(week, exc)
        except Exception as e:  # the calendar only shapes windows: fall back to Mon-Fri
            log.warning("calendar unavailable (%s); using Mon-Fri", e)
        return cls()

    def is_td(self, d: dt.date) -> bool:
        return self.exc[d] if d in self.exc else self.week.get(d.isoweekday(), False)

    def last_on_or_before(self, d: dt.date) -> dt.date:
        for _ in range(40):
            if self.is_td(d):
                return d
            d -= D1
        return d

    def prev(self, d: dt.date) -> dt.date:
        return self.last_on_or_before(d - D1)

    def next(self, d: dt.date) -> dt.date:
        x = d + D1
        for _ in range(40):
            if self.is_td(x):
                return x
            x += D1
        return x

    def back(self, d: dt.date, n: int) -> dt.date:
        for _ in range(max(n, 0)):
            d = self.prev(d)
        return d

    def days(self, lo: dt.date, hi: dt.date) -> list[dt.date]:
        out, d = [], lo
        while d <= hi:
            if self.is_td(d):
                out.append(d)
            d += D1
        return out


def last_day_of(cal: Calendar, D: dt.date, today: dt.date) -> dt.date:
    """Y: the last calendar day that belongs to D (weekend / holiday days after D), never today or later."""
    return max(D, min(today - D1, cal.next(D) - D1))


# ── environment of one run ──────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class Env:
    paths: Paths
    state: State
    clients: dict[str, Client]
    cal: Calendar
    today: dt.date
    D: dt.date
    Y: dt.date
    last_D: dt.date | None
    dry: bool
    job: str
    slot: str = ""
    candles_budget: float = DEFAULT_CANDLES_BUDGET
    conf: dict = field(default_factory=dict)
    summary: list[dict] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    splits: list[tuple[str, dt.date, str]] = field(default_factory=list)
    expiring: list[tuple[str, dt.date]] = field(default_factory=list)
    traded_cache: dict = field(default_factory=dict)
    avg_req: dict = field(default_factory=dict)
    tills: dict = field(default_factory=dict)
    lanes: dict = field(default_factory=dict)
    requests: int = 0

    def ctx(self) -> Ctx:
        return Ctx(self.paths, self.state, self.clients)

    def window(self, item: Item) -> tuple[dt.date, dt.date]:
        if item.window == "prev_month":
            first = _month_start(_month_start(self.D) - D1)
            return first, _month_end(first.year, first.month)
        if item.calendar_back is not None:
            lo = self.D - dt.timedelta(days=item.calendar_back)
        else:
            lo = self.cal.back(self.D, item.back)
        if self.last_D and self.last_D < self.D and item.job == "daily":   # catch-up after missed runs
            # widens the window back to the day after the last processed D (at most MAX_CATCHUP_DAYS); it never
            # shortens an item's own window (review fix: the clamp used to cut algopack_recheck's 90 days to 62)
            lo = min(lo, max(self.last_D + D1, self.D - dt.timedelta(days=MAX_CATCHUP_DAYS)))
        hi = self.Y if item.anchor == "Y" else self.D
        return lo, hi

    # -- queue access (reads) -------------------------------------------------------------------------------------
    def q(self, sql: str, args=()) -> list[tuple]:
        return self.state.db.execute(sql, list(args)).fetchall()

    def has_tasks(self, dataset: str, glob: str | None = None) -> bool:
        if glob:
            return bool(self.q("SELECT 1 FROM tasks WHERE dataset=? AND key GLOB ? LIMIT 1", (dataset, glob)))
        return bool(self.q("SELECT 1 FROM tasks WHERE dataset=? LIMIT 1", (dataset,)))

    def existing(self, dataset: str, keys: list[str]) -> dict[str, Row]:
        out: dict[str, Row] = {}
        for ch in _chunks(list(dict.fromkeys(keys))):
            for r in self.q(f"SELECT {ROW_COLS} FROM tasks WHERE dataset=? AND key IN ({','.join('?' * len(ch))})",
                            (dataset, *ch)):
                out[r[0]] = Row(*r)
        return out

    def existing_keys(self, dataset: str, keys: list[str]) -> set[str]:
        out: set[str] = set()
        for ch in _chunks(list(dict.fromkeys(keys)), 900):
            out.update(k for (k,) in self.q(
                f"SELECT key FROM tasks WHERE dataset=? AND key IN ({','.join('?' * len(ch))})", (dataset, *ch)))
        return out

    def status_map(self, dataset: str) -> dict[str, str]:
        return dict(self.q("SELECT key, status FROM tasks WHERE dataset=?", (dataset,)))

    def rows_glob(self, dataset: str, glob: str) -> list[Row]:
        return [Row(*r) for r in self.q(f"SELECT {ROW_COLS} FROM tasks WHERE dataset=? AND key GLOB ?",
                                        (dataset, glob))]

    def prefixes(self, dataset: str, suffix_re: str) -> list[str]:
        """Distinct key prefixes (key minus a trailing period like '/2026-09') of a dataset's tasks."""
        rx = re.compile(suffix_re)
        return sorted({rx.sub("", k) for (k,) in self.q("SELECT key FROM tasks WHERE dataset=?", (dataset,))})

    async def till(self, ctx: Ctx, market: str) -> dt.date | None:
        """`till` of /iss/history/engines/{e}/markets/{m}/dates (cached for the run)."""
        if market not in self.tills:
            e, m = market.split("/", 1)
            try:
                doc = await ctx.get("iss", f"/history/engines/{e}/markets/{m}/dates")
                r = block_rows(doc, "dates")
                self.tills[market] = _pdate(r[0]["till"]) if r else None
            except Exception as ex:
                log.warning("dates %s: %s", market, ex)
                self.tills[market] = None
        return self.tills[market]

    def avg_requests(self, dataset: str) -> float:
        if dataset not in self.avg_req:
            r = self.q("SELECT avg(requests) FROM tasks WHERE dataset=? AND status='done' AND requests>0", (dataset,))
            self.avg_req[dataset] = float(r[0][0]) if r and r[0][0] else 1.0
        return self.avg_req[dataset]


# ── changing the queue ──────────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class Actions:
    dataset: str
    daily: list[Task] = field(default_factory=list)       # end up pending with their final priority + fresh params
    requeue: list[str] = field(default_factory=list)      # done/failed -> pending (before `daily` is applied)
    add_only: list[Task] = field(default_factory=list)    # new tasks with the plan's own priority
    new: int = 0
    requeued: int = 0
    plan_requeued: int = 0
    bumped: int = 0
    running: int = 0
    kept: int = 0
    add_only_new: int = 0
    est_requests: float = 0.0

    def as_dict(self) -> dict:
        return {"new": self.new, "requeue": self.requeued, "plan_requeued": self.plan_requeued, "bump": self.bumped,
                "running": self.running, "kept": self.kept, "add_only_new": self.add_only_new,
                "est_requests": round(self.est_requests)}


def apply(env: Env, a: Actions) -> None:
    """done/failed tasks go back to pending together with their final priority and the plan's fresh params in ONE
    transaction (State.requeue_with) -- a lane can no longer claim a task between the status change and the params
    change and run it with stale params (e.g. history `hi` = an old D). Then State.add(replace_pending): new tasks are
    inserted, pending ones get the final priority and fresh params. On a dry run `env.state` is a private copy."""
    fresh = {t.key: t for t in a.daily}
    keys = list(dict.fromkeys(a.requeue))
    with_params = [fresh[k] for k in keys if k in fresh]
    plain = [k for k in keys if k not in fresh]
    requeue_with = getattr(env.state, "requeue_with", None)
    if with_params and requeue_with is not None:
        for ch in _chunks(with_params):
            requeue_with(ch)
    else:
        plain = keys
    for ch in _chunks(plain):
        env.state.requeue(a.dataset, ch)
    if a.daily:
        env.state.add(a.daily, replace_pending=True)
    if a.add_only:
        env.state.add(a.add_only)


def _params(r: Row) -> dict:
    try:
        return json.loads(r.params or "{}")
    except ValueError:
        return {}


def _row_task(dataset: str, r: Row, priority: float, extra: dict | None = None, drop: tuple = ()) -> Task:
    params = {k: v for k, v in _params(r).items() if k not in drop}
    return Task(dataset, r.key, r.lane, priority, {**params, **(extra or {})})


def _band_priority(item: Item, rank: int, i: int, own: float) -> float:
    if item.band == "maint":
        return MAINT_BASE + (own % P if own >= 0 else 0) + i * 1e-3
    return DAILY_BASE + rank * ITEM_STEP + i


def classify(env: Env, item: Item, rank: int, name: str, tasks: list[Task], before: dict[str, str],
             lo: dt.date, hi: dt.date) -> tuple[Actions, bool]:
    """Decide per task (see the module docstring). Returns (actions, capped)."""
    now = env.existing(name, [t.key for t in tasks])
    avg = env.avg_requests(name)
    a = Actions(name)
    own_band = item.band == "own"

    def inwin(t: Task) -> tuple[bool, dt.date]:
        per = task_period(t.key, t.p)
        if item.mode == "all":
            return True, per[1] if per else dt.date.min
        if item.mode == "extend" or per is None:
            return False, per[1] if per else dt.date.min
        return per[0] <= hi and per[1] >= lo, per[1]

    marked = [(t, *inwin(t)) for t in tasks]
    marked.sort(key=lambda x: (not x[1], -x[2].toordinal(), x[0].key))     # window first, newest first
    to_daily: list[tuple[Task, str]] = []
    for t, w, _end in marked:
        r = now.get(t.key)
        prev = before.get(t.key)
        if r is None:
            if (w or item.new_daily) and not own_band:
                to_daily.append((t, "new"))
            else:
                a.add_only.append(t)
                a.add_only_new += 1
        elif r.status == "running":
            a.running += 1
        elif r.status == "pending":
            if prev in ("done", "failed"):
                if own_band:
                    a.plan_requeued += 1
                else:
                    to_daily.append((t, "plan_requeued"))
            elif w and not own_band:
                to_daily.append((t, "bump"))
            else:
                a.kept += 1
        elif w and item.mode != "extend" and (r.status == "failed" or (
                r.status == "done" and item.requeue_done and item.mode in ("window", "history", "all"))):
            to_daily.append((t, "requeue"))
        else:
            a.kept += 1
    capped = len(to_daily) > item.cap
    if capped:
        log.warning("%s/%s: %d tasks for the daily band > cap %d -- plan() probably ignored the window; add-only",
                    item.id, name, len(to_daily), item.cap)
        for t, why in to_daily:
            if why == "new":
                a.add_only.append(t)
                a.add_only_new += 1
            elif why == "plan_requeued":
                a.plan_requeued += 1
            else:
                a.kept += 1
        to_daily = []
    for i, (t, why) in enumerate(to_daily):
        params = t.params
        r = now.get(t.key)
        if (r is not None and r.status == "pending" and before.get(t.key) == "pending" and _params(r).get("full")
                and not (params or {}).get("full")):
            params = {**(params or {}), "full": True}     # a queued whole-period re-fetch (QA, split) stays whole
        a.daily.append(Task(t.dataset, t.key, t.lane, _band_priority(item, rank, i, t.priority), params))
        if why == "requeue":
            a.requeue.append(t.key)
            a.requeued += 1
        elif why == "new":
            a.new += 1
        elif why == "plan_requeued":
            a.plan_requeued += 1
        else:
            a.bumped += 1
        a.est_requests += avg
    # tasks the plan requeued without returning them (e.g. AlgoPack TOTAL re-checks) keep their params
    if not own_band and any(s in ("done", "failed") for s in before.values()):
        returned = {t.key for t in tasks}
        extra = [Row(*r) for r in env.q(f"SELECT {ROW_COLS} FROM tasks WHERE dataset=? AND status='pending'",
                                         (name,))]
        extra = [r for r in extra if r.key not in returned and before.get(r.key) in ("done", "failed")]
        base_i = len(a.daily)
        for j, r in enumerate(extra):
            a.daily.append(_row_task(name, r, _band_priority(item, rank, base_i + j, r.priority)))
            a.plan_requeued += 1
            a.est_requests += avg
    return a, capped


# ── generic items ───────────────────────────────────────────────────────────────────────────────────────────────────
async def run_item(env: Env, item: Item, rank: int) -> list[dict]:
    names = [n for n in item.datasets if n in REGISTRY]
    base = {"item": item.id, "job": item.job, "mode": item.mode}
    if not names:
        return [{**base, "dataset": "|".join(item.datasets), "status": "missing",
                 "reason": "dataset not registered (module not written yet)"}]
    out = []
    for name in names:
        row: dict[str, Any] = {**base, "dataset": name}
        ds = REGISTRY[name]
        if "apim" not in env.clients and (getattr(ds, "host", "iss") == "apim" or getattr(ds, "lane", "") == "apim"):
            out.append({**row, "status": "skipped", "reason": "needs MOEX_TOKEN (apim client)"})
            continue
        t0 = time.monotonic()
        ctx = env.ctx()
        try:
            if item.mode == "candles":
                row.update(await _candles(env, item, rank, name, ctx))
            else:
                row.update(await _generic(env, item, rank, name, ctx))
        except Exception as e:  # one broken item must not stop the others
            log.exception("item %s / %s failed", item.id, name)
            row.update(status="error", reason=f"{type(e).__name__}: {str(e)[:300]}")
        notes = ctx.extra.get("plan_errors")
        if notes:
            row["plan_notes"] = [str(x)[:200] for x in notes[:5]]
        row["plan_requests"] = ctx.requests
        row["secs"] = round(time.monotonic() - t0, 1)
        env.requests += ctx.requests
        out.append(row)
    return out


async def _markets(env: Env, item: Item, name: str, ctx: Ctx, opts: dict, lo: dt.date) -> tuple[list[str], list]:
    """Markets of a history/ticks item: the ones the backfill planned (key prefixes), minus exclusions and (history)
    markets whose history ended long before the window."""
    suffix = r"/\d{4}-\d{2}$" if item.mode == "history" else r"/\d{4}-\d{2}-\d{2}$"
    planned = env.prefixes(name, suffix)
    want = opts.get("markets", "*")
    excl = set(opts.pop("exclude", None) or [])
    markets = [m for m in (planned if want == "*" else [m for m in want if m in planned]) if m not in excl]
    dead = []
    if item.mode == "history":
        for m in list(markets):
            t = await env.till(ctx, m)
            if t is not None and t < lo - dt.timedelta(days=31):
                markets.remove(m)
                dead.append(m)
    return markets, dead


async def _generic(env: Env, item: Item, rank: int, name: str, ctx: Ctx) -> dict:
    ds = REGISTRY[name]
    if item.planned_only and not env.has_tasks(name):
        return {"status": "skipped", "reason": "not planned yet (no task in the queue)"}
    lo, hi = env.window(item)
    opts = _resolve(copy.deepcopy(item.opts), env, lo, hi)
    note = ""
    if item.mode in ("history", "ticks"):
        markets, dead = await _markets(env, item, name, ctx, opts, lo)
        if not markets:
            return {"status": "skipped", "reason": f"no planned live market (dead: {dead})", "window": f"{lo}..{hi}"}
        opts["markets"] = markets
        note = ",".join(markets) + (f"; dead: {','.join(dead)}" if dead else "")
    if item.inject in ("month", "day"):
        opts.setdefault("start", (_month_start(lo) if item.inject == "month" else lo).isoformat())
        opts.setdefault("end", hi.isoformat())
    before = env.status_map(name)
    tasks = await _call_plan(ds, ctx, opts)
    if item.key_re:
        rx = re.compile(item.key_re)
        tasks = [t for t in tasks if rx.search(t.key)]
    a, capped = classify(env, item, rank, name, tasks, before, lo, hi)
    zero = _zero_tick_days(env, item, rank, a, tasks, lo, hi) if item.mode == "ticks" else 0
    apply(env, a)
    res = {"status": "capped" if capped else "ok", "window": f"{lo}..{hi}", "planned": len(tasks), **a.as_dict(),
           "sample": [t.key for t in a.daily[:3]]}
    if zero:
        res["zero_row_retry"] = zero
    if note:
        res["note"] = note
    return res


def _zero_tick_days(env: Env, item: Item, rank: int, a: Actions, tasks: list[Task], lo: dt.date,
                    hi: dt.date) -> int:
    """A tick day fetched with 0 rows on a trading day (published late?) is retried once (kv daily.ticks_zero)."""
    tried = set(env.state.kv_get("daily.ticks_zero", []) or [])
    keys = [t.key for t in tasks if t.p.get("market") in ZERO_TICK_MARKETS]
    rows = [r for r in env.existing("ticks", keys).values()
            if r.status == "done" and not r.rows and r.key not in tried]
    by_key = {t.key: t for t in tasks}
    n = 0
    for r in rows:
        d = _pdate(by_key[r.key].p.get("date"))
        if d is None or not (lo <= d <= hi) or not env.cal.is_td(d) or r.key in a.requeue:
            continue
        t = by_key[r.key]
        a.requeue.append(r.key)
        a.daily.append(Task(t.dataset, t.key, t.lane, _band_priority(item, rank, len(a.daily), t.priority),
                            t.params))
        a.requeued += 1
        tried.add(r.key)
        n += 1
    if n:
        cutoff = (env.D - dt.timedelta(days=MAX_CATCHUP_DAYS)).isoformat()
        env.state.kv_set("daily.ticks_zero", sorted(k for k in tried if k.rsplit("/", 1)[-1] >= cutoff))
    return n


# ── candles ─────────────────────────────────────────────────────────────────────────────────────────────────────────
async def traded_secids(env: Env, ctx: Ctx, engine: str, market: str, d: dt.date) -> set[str]:
    """Securities with trades on d (index: with a value). Market-wide requests per day, cached."""
    key = (engine, market, d)
    if key in env.traded_cache:
        return env.traded_cache[key]
    if engine == "stock" and market != "index":      # totals: the whole stock market (shares, bonds, ...) per day
        tk = ("stock", "*totals*", d)
        if tk not in env.traded_cache:
            t = await pages_cursor(ctx, "iss", "/history/engines/stock/totals/securities", {"date": d.isoformat()},
                                   "securities")
            s = set()
            if t.num_rows and "numtrades" in t.column_names:
                for sec, n in zip(t.column("secid").to_pylist(), t.column("numtrades").to_pylist()):
                    if sec and n:
                        s.add(sec)
            env.traded_cache[tk] = s
        out = env.traded_cache[tk]
    else:
        q: dict = {"date": d.isoformat()}
        if engine == "futures":
            q["numtrades"] = 1
        t = await pages_cursor(ctx, "iss", f"/history/engines/{engine}/markets/{market}/securities", q, "history")
        out = set()
        if t.num_rows:
            secs = t.column("secid").to_pylist()
            col = "close" if market == "index" else "numtrades"
            vals = t.column(col).to_pylist() if col in t.column_names else [1] * len(secs)
            out = {s for s, v in zip(secs, vals) if s and v}
    env.traded_cache[key] = out
    return out


def _parse_candle_key(key: str) -> tuple[str, str, str, str, int, str] | None:
    parts = key.split("/")
    if len(parts) < 6:
        return None
    try:
        iv = int(parts[-2])
    except ValueError:
        return None
    return parts[0], parts[1], parts[2], "/".join(parts[3:-2]), iv, parts[-1]


def _candle_universes(env: Env, name: str, cmod) -> dict[str, tuple[str, str, list[int], dict]]:
    """Universes already planned in the queue: {universe: (engine, market, intervals, extra plan opts)}.
    Intervals are inferred from the tasks (T1/core universes: 1, 10; the others: 60, 24, 7, 31, 4) unless
    daily_jobs.json sets candles_universes."""
    universes = dict(getattr(cmod, "UNIVERSES", {}) or {})
    conf = env.conf.get("candles_universes", {})
    out = {}
    for u, spec in universes.items():
        engine, market = spec[0], spec[1]
        if u in conf:
            c = conf[u] if isinstance(conf[u], dict) else {"intervals": conf[u]}
            ivs = [int(x) for x in c.get("intervals", [])]
            extra = {k: v for k, v in c.items() if k != "intervals"}
        else:
            cls = T1_INTERVALS if u.endswith(("_t1", "_core")) else ALL_INTERVALS
            ivs = sorted(iv for iv in cls if env.has_tasks(name, f"{engine}/{market}/*/{iv}/*"))
            extra = {}
        if ivs:
            out[u] = (engine, market, ivs, extra)
    return out


async def _candles(env: Env, item: Item, rank: int, name: str, ctx: Ctx) -> dict:
    """(1) extension: plan() of every planned universe, add-only (new instruments, new tier members, new years) --
    their tasks keep the backfill priority; (2) re-run of the current-period task of every (secid, interval) that
    traded in the window and was fetched before the window ended, incl. fetched tasks parked pending outside the daily
    band (weekly sweep); a task never fetched is left to the backfill (its first run fetches the whole year anyway);
    done tasks re-run without a leftover `full` (tail refresh); (3) forced: every fetched candle file of a secid with a
    split is re-fetched whole ONCE after the split (params full=true + split_full=<split date>), the current period of
    expiring FORTS contracts. datasets/candles.py has TAIL_REFRESH = True (a re-run fetches ~1-2 pages), so (2) has no
    budget; without it (2) is limited to `candles_budget` estimated requests a day, stalest first
    (`candles_budget_idle` once lane iss has no backfill left). The weekly sweep goes to the maintenance band."""
    ds = REGISTRY[name]
    if not env.has_tasks(name):
        return {"status": "skipped", "reason": "not planned yet (no task in the queue)"}
    cmod = sys.modules.get(type(ds).__module__)
    tail = bool(getattr(cmod, "TAIL_REFRESH", False))
    lo, hi = env.window(item)
    universes = _candle_universes(env, name, cmod)
    res: dict[str, Any] = {"window": f"{lo}..{hi}", "universes": {u: v[2] for u, v in universes.items()},
                           "tail": tail}

    # (1) extension, add-only
    ext_new = 0
    if item.job == "daily":
        for u, (engine, market, ivs, extra) in universes.items():
            try:
                tasks = await _call_plan(ds, ctx, {"universe": u, "intervals": ivs, **extra})
            except Exception as e:
                res.setdefault("errors", []).append(f"extend {u}: {type(e).__name__}: {str(e)[:200]}")
                continue
            known = env.existing_keys(name, [t.key for t in tasks])
            new = [t for t in tasks if t.key not in known]
            if new:
                env.state.add(new)
            ext_new += len(new)
    res["extend_new"] = ext_new

    # traded instruments per (engine, market) over the window's trading days
    tdays = env.cal.days(lo, env.D) or [env.D]
    em_pairs = sorted({(e, m) for e, m, _, _ in universes.values()})
    traded: dict[tuple[str, str], set[str]] = {}
    for e, m in em_pairs:
        s: set[str] = set()
        for d in tdays:
            try:
                s |= await traded_secids(env, ctx, e, m, d)
            except Exception as ex:
                res.setdefault("errors", []).append(f"traded {e}/{m} {d}: {type(ex).__name__}: {str(ex)[:150]}")
        traded[(e, m)] = s
    res["traded"] = {f"{e}/{m}": len(s) for (e, m), s in traded.items()}

    fresh_after = msk_day_start_utc(hi + D1)          # fetched after the window ended -> already complete
    years = sorted({lo.year, hi.year})
    cand: dict[str, Row] = {}
    running = fresh = never = queued = parked = 0
    for e, m in em_pairs:
        secs = traded[(e, m)]
        if not secs:
            continue
        for y in years:
            for r in env.rows_glob(name, f"{_glob_escape(e)}/{_glob_escape(m)}/*/{y}"):
                pk = _parse_candle_key(r.key)
                if not pk or pk[3] not in secs:
                    continue
                if r.status in ("done", "failed"):
                    if r.status == "done" and r.updated >= fresh_after:
                        fresh += 1
                        continue
                    cand[r.key] = r
                elif r.status == "pending":
                    if BAND_LO <= r.priority < BAND_HI:
                        queued += 1                    # already in the daily band (yesterday's run, QA, split)
                    elif r.rows is not None and item.band != "maint":
                        # fetched before but parked outside the daily band -- the weekly sweep's maintenance band
                        # (after the whole backfill) or a manual requeue: bump it, else the sweep would stop the
                        # daily refresh of every file it touched until the backfill ends (review fix)
                        cand[r.key] = r
                        parked += 1
                    else:
                        never += 1                     # never fetched: its first run takes the whole year anyway
                else:
                    running += 1

    # (3) forced: splits and expiries (not limited by the budget)
    forced: dict[str, tuple[Row, dict | None]] = {}
    oldest = env.q("SELECT min(updated) FROM tasks WHERE dataset=? AND status IN ('done','failed')", (name,))
    oldest_s = (oldest[0][0] or "9999") if oldest else "9999"
    if item.band != "maint":
        for secid, sdate, _ in env.splits:
            cutoff = msk_day_start_utc(sdate + D1)         # ISS rewrites the candles of the secid on the split day
            if oldest_s >= cutoff:                         # every candle file was first fetched after this split
                continue
            # Every file of the secid fetched before must be re-fetched WHOLE once after the split (params
            # full=true + marker split_full=<split date>). `updated` is no proof: candles.py tail-refreshes (keeps the
            # stored rows before the last bar - 3 days), so a file re-run after the split without full=true -- e.g. a
            # task that was pending in the daily band or parked by the weekly sweep -- keeps unadjusted old rows.
            sd = sdate.isoformat()
            for r in env.rows_glob(name, f"stock/*/*/{_glob_escape(secid)}/*/*"):
                pk = _parse_candle_key(r.key)
                if not pk or pk[3] != secid or r.status == "running":
                    continue                               # running: decided on the next run
                prm = _params(r)
                marked = str(prm.get("split_full") or "") >= sd
                if r.status == "done" and marked:
                    continue                               # re-fetched whole after this split
                if r.status == "pending" and (r.rows is None or (marked and prm.get("full"))):
                    continue                               # never fetched (first run is whole) / already queued
                forced[r.key] = (r, {"full": True, "split_full": sd})
        for secid, d in env.expiring:
            for r in env.rows_glob(name, f"futures/*/*/{_glob_escape(secid)}/*/{d.year}"):
                pk = _parse_candle_key(r.key)
                if pk and pk[3] == secid and r.status in ("done", "failed") and r.updated < msk_day_start_utc(d + D1):
                    forced.setdefault(r.key, (r, None))    # the tail refresh takes the final bars

    def cost(r: Row, whole: bool = False) -> float:    # tail: ~1-2 pages; whole: pages of the period file + 1
        return 2.0 if tail and not whole else math.ceil((r.rows or 0) / CANDLE_PAGE) + 1

    if item.band == "maint" or tail:
        budget = math.inf
    else:
        idle = not env.q("SELECT 1 FROM tasks WHERE lane='iss' AND status IN ('pending','running') AND priority >= 0 "
                         "AND priority < ? LIMIT 1", (MAINT_BASE,))
        budget = float(env.conf.get("candles_budget_idle", DEFAULT_CANDLES_BUDGET_IDLE) if idle
                       else env.candles_budget)
        res["iss_backfill_done"] = idle
    chosen, deferred, spent = [], 0, 0.0
    for r in sorted((r for k, r in cand.items() if k not in forced), key=lambda r: (r.updated, cost(r), r.key)):
        c = cost(r)
        if spent + c > budget:
            deferred += 1
            continue
        chosen.append(r)
        spent += c
    order = list(forced.values()) + [(r, None) for r in chosen]
    daily = []
    for i, (r, extra) in enumerate(order):
        # a done task re-runs as a tail refresh: drop a `full` left from its last whole re-fetch (QA, split), else
        # every later daily re-run of that file would download the whole year again; failed/pending keep theirs
        drop = ("full",) if r.status == "done" and not extra else ()
        daily.append(_row_task(name, r, _band_priority(item, rank, i, r.priority), extra, drop))
    a = Actions(name, daily=daily, requeue=[r.key for r, _ in order])
    a.requeued = sum(1 for r, _ in order if r.status in ("done", "failed"))
    a.bumped, a.running, a.kept = len(order) - a.requeued, running, fresh + never + queued
    a.est_requests = spent + sum(cost(r, bool(x)) for r, x in forced.values())
    apply(env, a)
    res.update(status="ok", candidates=len(cand), never_fetched=never, queued=queued, parked_bumped=parked,
               forced=len(forced), fresh=fresh, deferred_budget=deferred,
               budget=None if math.isinf(budget) else budget, **a.as_dict(), sample=[r.key for r, _ in order[:3]])
    return res


# ── events (§6.4) ───────────────────────────────────────────────────────────────────────────────────────────────────
def _event(env: Env, kind: str, engine: str | None, market: str | None, secid: str | None, board: str | None = None,
           detail: str = "", action: str = "") -> dict:
    return {"run_date": env.today, "d": env.D, "event": kind, "engine": engine, "market": market, "boardid": board,
            "secid": secid, "detail": detail, "action": action}


async def events_step(env: Env) -> dict:
    """Splits, changeover, FORTS expiries (3 small requests) and the listing diff. The first run of a root only
    saves the baselines (kv daily.splits_seen / daily.changeover_seen, state/daily/listing/*)."""
    ctx = env.ctx()
    res: dict[str, Any] = {}
    # when D equals last_D, don't re-fetch expirations of the same day (avoid duplicates in daily_events)
    if env.last_D and env.last_D == env.D:
        lo_exp = env.D + D1  # empty window (lo > hi)
    else:
        lo_exp = (env.last_D + D1) if env.last_D and env.last_D < env.D else env.D
        lo_exp = max(lo_exp, env.D - dt.timedelta(days=MAX_CATCHUP_DAYS))
    try:
        doc = await ctx.get("iss", "/statistics/engines/stock/splits")
        sp = [(r["secid"], _pdate(r["tradedate"]), f"{r.get('before')}:{r.get('after')}")
              for r in block_rows(doc, "splits") if r.get("secid") and _pdate(r.get("tradedate"))]
        env.splits = [s for s in sp if s[1] <= env.today]
        seen = env.state.kv_get("daily.splits_seen")
        if seen is not None:
            seen_s = set(seen)
            for s, d, ratio in sp:
                if f"{s}|{d}" not in seen_s:
                    env.events.append(_event(env, "split", "stock", "shares", s, None, f"{d} {ratio}",
                                             "requeue every candle of the secid fetched before the split"))
        env.state.kv_set("daily.splits_seen", sorted({f"{s}|{d}" for s, d, _ in sp} | set(seen or [])))
        res["splits"] = len(sp)
    except Exception as e:
        res["splits_error"] = f"{type(e).__name__}: {e}"
    try:
        doc = await ctx.get("iss", "/history/engines/stock/markets/shares/securities/changeover")
        co = [(r.get("action_date"), r.get("old_secid"), r.get("new_secid")) for r in block_rows(doc, "changeover")]
        seen = env.state.kv_get("daily.changeover_seen")
        if seen is not None:
            seen_s = set(seen)
            for d, old, new in co:
                if f"{d}|{old}|{new}" not in seen_s:
                    env.events.append(_event(env, "changeover", "stock", "shares", new, None, f"{d} {old}->{new}",
                                             "link old/new secid in the identity table (catalog)"))
        env.state.kv_set("daily.changeover_seen", sorted({f"{d}|{o}|{n}" for d, o, n in co} | set(seen or [])))
        res["changeover"] = len(co)
    except Exception as e:
        res["changeover_error"] = f"{type(e).__name__}: {e}"
    try:
        doc = await ctx.get("iss", "/statistics/engines/futures/markets/forts/series", {"show_expired": 1})
        for r in block_rows(doc, "series"):
            d = _pdate(r.get("expiration_date"))
            if d and lo_exp <= d <= env.D and r.get("secid"):
                env.expiring.append((r["secid"], d))
                env.events.append(_event(env, "expiry", "futures", "forts", r["secid"], None, d.isoformat(),
                                         "final candles of the contract"))
        res["expiring"] = len(env.expiring)
    except Exception as e:
        res["series_error"] = f"{type(e).__name__}: {e}"
    env.requests += ctx.requests
    try:
        res["listing"] = listing_diff(env)
    except Exception as e:  # a corrupt baseline file: report it, the other events are kept
        log.exception("listing diff failed")
        res["listing_error"] = f"{type(e).__name__}: {str(e)[:300]}"
    return res


LISTING_COLS = ["secid", "boardid", "shortname", "name", "history_from", "history_till"]


def listing_diff(env: Env) -> dict:
    """Compare every lake listing with the copy saved by the previous run: new (secid, board), delisted (history_till
    stopped growing), relisted, renamed. The first run only saves the baseline."""
    snapdir = env.paths.state / "daily" / "listing"
    stats: dict[str, Any] = {}
    renamed: set[str] = set()
    for f in sorted((env.paths.lake / "listing").glob("engine=*/market=*/listing.parquet")):
        engine = f.parent.parent.name.split("=", 1)[1]
        market = f.parent.name.split("=", 1)[1]
        try:
            cur_meta = read_meta(f)
            cur = pq.read_table(f)
        except Exception as e:
            stats[f"{engine}/{market}"] = f"unreadable: {e}"
            continue
        cur = cur.select([c for c in LISTING_COLS if c in cur.column_names])
        snap = snapdir / f"{engine}__{market}.parquet"
        cur_asof = cur_meta.get("fetched_at", "")
        n_new = n_del = n_rel = n_ren = 0
        if snap.exists():
            prev_meta = read_meta(snap)
            if prev_meta.get("fetched_at") == cur_asof:
                stats[f"{engine}/{market}"] = "unchanged"
                continue
            prev = {(r["secid"], r.get("boardid")): r for r in pq.read_table(snap).to_pylist()}
            act_prev = env.cal.back(env.cal.last_on_or_before(_pdate(prev_meta.get("fetched_at")) or env.D), 3)
            act_cur = env.cal.back(env.cal.last_on_or_before(_pdate(cur_asof) or env.D), 3)
            for r in cur.to_pylist():
                k = (r["secid"], r.get("boardid"))
                p = prev.get(k)
                if p is None:
                    n_new += 1
                    env.events.append(_event(env, "new_listing", engine, market, r["secid"], r.get("boardid"),
                                             f"history_from {r.get('history_from')}",
                                             "cards (daily 'cards'), candles (extension), history is market-wide"))
                    continue
                was = p.get("history_till") is not None and p["history_till"] >= act_prev
                now = r.get("history_till") is not None and r["history_till"] >= act_cur
                if was and not now:
                    n_del += 1
                    env.events.append(_event(env, "delisted", engine, market, r["secid"], r.get("boardid"),
                                             f"history_till {r.get('history_till')}",
                                             "no more intraday refreshes (not traded)"))
                elif now and not was and p.get("history_till") is not None:
                    n_rel += 1
                    env.events.append(_event(env, "relisted", engine, market, r["secid"], r.get("boardid"),
                                             f"history_till {p.get('history_till')} -> {r.get('history_till')}"))
                if (p.get("shortname"), p.get("name")) != (r.get("shortname"), r.get("name")):
                    n_ren += 1
                    renamed.add(r["secid"])
                    env.events.append(_event(env, "renamed", engine, market, r["secid"], r.get("boardid"),
                                             f"{p.get('shortname')} -> {r.get('shortname')}",
                                             "card refreshed by the weekly 'cards_live'"))
            stats[f"{engine}/{market}"] = {"new": n_new, "delisted": n_del, "relisted": n_rel, "renamed": n_ren}
        else:
            stats[f"{engine}/{market}"] = "baseline"
        if not env.dry:
            snap.parent.mkdir(parents=True, exist_ok=True)
            write_parquet(snap, cur, {"fetched_at": cur_asof, "src": str(f)})
    if renamed:
        stats["renamed_secids"] = sorted(renamed)[:50]
    return stats


EVENT_SCHEMA = pa.schema([("run_date", pa.date32()), ("d", pa.date32()), ("event", pa.string()),
                          ("engine", pa.string()), ("market", pa.string()), ("boardid", pa.string()),
                          ("secid", pa.string()), ("detail", pa.string()), ("action", pa.string())])


def write_events(env: Env) -> Path | None:
    if env.dry or not env.events:
        return None
    path = lake_file(env.paths, "daily_events", f"year={env.today.year}", name=env.today.isoformat())
    rows = env.events
    if path.exists():                 # several runs a day: keep earlier events of the day, deduplicated
        rows = pq.read_table(path).to_pylist() + rows
    seen, uniq = set(), []
    for r in rows:
        k = tuple(r.get(c) for c in EVENT_SCHEMA.names)
        if k not in seen:
            seen.add(k)
            uniq.append({c: r.get(c) for c in EVENT_SCHEMA.names})
    write_parquet(path, pa.Table.from_pylist(uniq, schema=EVENT_SCHEMA), {"dataset": "daily_events", "src": "daily"})
    return path


# ── QA (§7): act on the `verify` dataset's results ──────────────────────────────────────────────────────────────────
QA_FAIL = ("fail", "missing", "stale_split", "extra")


def qa_step(env: Env, rank: int) -> dict:
    """Rows of lake/quality (written by the `verify` dataset) with a failed status and suggested requeue keys: the
    task is re-run (whole period, params full=true) when it ran before the check (tasks.updated < checked_at); at most
    QA_MAX_ATTEMPTS re-runs per key (BACKFILL_PLAN §6.4: 6), then an incident (logs/daily/incidents.log). Ticks rows:
    dates of the last QA_DAYS days; stale splits: any date."""
    base = env.paths.lake / "quality"
    if not base.exists():
        return {"status": "no quality results yet (dataset verify)"}
    lo = env.D - dt.timedelta(days=QA_DAYS)
    # verify.quality_path: check_name={check}/market={e}.{m}/year={Y}/{name}.parquet ('check=' = its first layout).
    # Recent years of every check; every year of candles_vs_history (a stale split concerns candle files of any year).
    found: set[Path] = set()
    for top in ("check_name", "check"):
        for y in range(lo.year, env.D.year + 1):
            found.update(base.glob(f"{top}=*/market=*/year={y}/*.parquet"))
        found.update(base.glob(f"{top}=candles_vs_history/market=*/year=*/*.parquet"))
    files = sorted(f.as_posix() for f in found)
    if not files:
        return {"status": "no recent quality results"}
    lst = "[" + ", ".join("'" + f.replace("'", "''") + "'" for f in files) + "]"
    con = duckdb.connect()
    try:
        got = con.execute(
            f"SELECT ds, k, status, max(checked_at), min(d) FROM (SELECT requeue_dataset AS ds, "
            f"unnest(requeue_keys) AS k, status, checked_at, \"date\" AS d "
            f"FROM read_parquet({lst}, union_by_name=true, hive_partitioning=false) "
            f"WHERE status IN ('fail','missing','stale_split','extra') AND requeue_keys IS NOT NULL "
            f"AND (\"date\" >= ? OR status = 'stale_split') AND (\"date\" <= ? OR status = 'stale_split')) "
            f"GROUP BY 1, 2, 3", [lo, env.D.isoformat()]).fetchall()
    finally:
        con.close()
    attempts: dict = env.state.kv_get("daily.qa_attempts", {}) or {}
    out: dict[str, Any] = {"rows": len(got), "requeued": defaultdict(int), "waiting": 0, "incidents": 0,
                           "not_done": 0, "sample": []}
    by_ds: dict[str, list] = defaultdict(list)
    for ds, key, status, checked, _d in got:
        if ds and key and ds in REGISTRY:
            by_ds[ds].append((key, status, checked))
    today = env.today.isoformat()
    for ds, lst_ in by_ds.items():
        cur = env.existing(ds, [k for k, _, _ in lst_])
        a = Actions(ds)
        for key, status, checked in lst_:
            r = cur.get(key)
            if r is None or r.status not in ("done", "failed"):
                out["not_done"] += 1
                continue
            ck = checked.replace(tzinfo=dt.timezone.utc).isoformat(timespec="seconds") if checked else ""
            if r.updated >= ck:                     # re-ran after the check: wait for the next verify
                out["waiting"] += 1
                continue
            n, last = (attempts.get(f"{ds}|{key}") or [0, None])[:2]
            if last == today:
                continue
            if n >= QA_MAX_ATTEMPTS:
                if n == QA_MAX_ATTEMPTS:
                    _incident(env, f"QA {status} persists after {n} re-runs: {ds} {key}")
                    out["incidents"] += 1
                    attempts[f"{ds}|{key}"] = [n + 1, today]
                continue
            # whole period: history/candles/indices keep stored rows before their tail unless full=true, so a plain
            # re-run would not re-fetch the older day the check flagged (ticks ignore the flag)
            a.requeue.append(key)
            a.daily.append(_row_task(ds, r, DAILY_BASE + rank * ITEM_STEP + len(a.daily), {"full": True}))
            attempts[f"{ds}|{key}"] = [n + 1, today]
            out["requeued"][ds] += 1
            if len(out["sample"]) < 10:
                out["sample"].append(f"{ds} {key} ({status}, attempt {n + 1})")
        if a.daily:
            apply(env, a)
    cutoff = (env.today - dt.timedelta(days=120)).isoformat()
    env.state.kv_set("daily.qa_attempts", {k: v for k, v in attempts.items() if (v[1] or "") >= cutoff})
    out["requeued"] = dict(out["requeued"])
    return out


FWD_CHECK_MARKETS = ("forts", "options", "shares", "bonds")


def fwd_check_step(env: Env, days: int = 4) -> dict:
    """fwd_trades (apim, forward-only) against the tick history of the same day: every on-book trade in both. A
    mismatch is an incident (forts/options can still be re-taken through previous_session within a day; shares/bonds
    cannot: the tail is gone for good). No requests."""
    from .datasets.forward import reconcile_with_ticks
    out: dict[str, Any] = {"checked": 0, "bad": []}
    for m in FWD_CHECK_MARKETS:
        for k in range(1, days + 1):
            d = env.D - dt.timedelta(days=k)
            r = reconcile_with_ticks(env.paths, m, d)
            if r.get("ok") is None:
                continue
            out["checked"] += 1
            if not r["ok"]:
                out["bad"].append({"market": m, "date": d.isoformat(), "missing": r["missing"], "extra": r["extra"]})
                _incident(env, f"fwd_trades {m} {d}: {r['missing']} trades missing / {r['extra']} extra vs ticks")
    return out


def _incident(env: Env, msg: str) -> None:
    log.error("INCIDENT %s", msg)
    if env.dry:
        return
    f = env.paths.logs / "daily" / "incidents.log"
    f.parent.mkdir(parents=True, exist_ok=True)
    with f.open("a", encoding="utf-8") as fh:
        fh.write(f"{dt.datetime.now().isoformat(timespec='seconds')} D={env.D} {msg}\n")


# ── housekeeping ────────────────────────────────────────────────────────────────────────────────────────────────────
def fix_unknown(env: Env) -> dict:
    """A lane started before a dataset module existed fails its tasks with 'unknown dataset': requeue them once the
    dataset is registered here (the lane must have been restarted to know it -- see lanes in the summary)."""
    rows = env.q("SELECT dataset, key FROM tasks WHERE status='failed' AND error LIKE 'AccessDenied: unknown dataset%'")
    by: dict[str, list[str]] = defaultdict(list)
    for ds, key in rows:
        if ds in REGISTRY:
            by[ds].append(key)
    for ds, keys in by.items():
        for ch in _chunks(keys):
            env.state.requeue(ds, ch, statuses=("failed",))
    return {ds: len(k) for ds, k in by.items()}


def lanes_status(p: Paths) -> dict[str, bool]:
    from .runner import _alive
    out = {}
    for lane, fname in (("iss", "lane-iss.lock"), ("ticks", "lane-ticks.lock"), ("apim", "lane-apim.lock"),
                        ("live", "live.lock")):
        f = p.state / fname
        pid = 0
        try:
            pid = int(f.read_text().strip() or 0) if f.exists() else 0
        except (OSError, ValueError):
            pid = 0
        out[lane] = bool(pid and _alive(pid))
    return out


async def barrier(env: Env, keys: dict[str, list[str]], timeout_min: float) -> dict:
    """Wait until the reference tasks queued by this run are done (bounded), so that the listing diff and the
    candle extension see today's listings. Skipped on a dry run, without lane iss, or with timeout 0."""
    total = sum(len(v) for v in keys.values())
    if not total:
        return {"status": "nothing queued"}
    if env.dry:
        return {"status": "skipped (dry-run)", "tasks": total}
    if timeout_min <= 0:
        return {"status": "skipped (timeout 0)", "tasks": total}
    if not env.lanes.get("iss"):
        return {"status": "skipped: lane iss is not running", "tasks": total}
    t0 = time.monotonic()
    while True:
        open_ = 0
        for ds, ks in keys.items():
            open_ += sum(1 for r in env.existing(ds, ks).values() if r.status in ("pending", "running"))
        waited = (time.monotonic() - t0) / 60
        if not open_:
            return {"status": "done", "tasks": total, "waited_min": round(waited, 1)}
        if waited >= timeout_min:
            return {"status": "timeout", "tasks": total, "open": open_, "waited_min": round(waited, 1)}
        await asyncio.sleep(10)


def backlog(env: Env) -> dict:
    rows = env.q("SELECT lane, dataset, status, count(*) FROM tasks WHERE priority >= ? AND priority < ? AND status IN "
                 "('pending','running','failed') GROUP BY 1, 2, 3 ORDER BY 1, 2, 3", (BAND_LO, BAND_HI))
    failed = env.q("SELECT dataset, key, substr(coalesce(error,''), 1, 160) FROM tasks WHERE priority >= ? AND "
                   "priority < ? AND status='failed' ORDER BY updated DESC LIMIT 15", (BAND_LO, BAND_HI))
    pend = env.q("SELECT lane, count(*) FROM tasks WHERE status='pending' GROUP BY 1")
    return {"daily_open": [list(r) for r in rows], "daily_failed_sample": [list(r) for r in failed],
            "queue_pending_by_lane": dict(pend)}


# ── exact queue diff (summary; the dry-run report) ──────────────────────────────────────────────────────────────────
class QueueDiff:
    """Snapshot of (status, priority, updated) of every task at the start of the run in a TEMP table of this
    connection (never in the shared file); report() lists what this run changed. Lanes only move pending -> running
    -> done/pending, so 'done/failed -> anything else or updated again' and 'pending with another priority' are
    changes made by this job (or by the plan() functions it called)."""

    def __init__(self, db: sqlite3.Connection):
        self.db = db
        db.execute("DROP TABLE IF EXISTS temp.daily_base")
        db.execute("CREATE TEMP TABLE daily_base AS SELECT dataset, key, status, priority, updated FROM main.tasks")
        db.execute("CREATE INDEX temp.daily_base_k ON daily_base (dataset, key)")

    def changes(self) -> list[tuple]:
        return self.db.execute(
            "SELECT t.dataset, t.key, CASE WHEN b.key IS NULL THEN 'added' WHEN b.status IN ('done','failed') "
            "THEN 'requeued' ELSE 'bumped' END, b.status, t.status, b.priority, t.priority, t.lane "
            "FROM main.tasks t LEFT JOIN temp.daily_base b ON b.dataset = t.dataset AND b.key = t.key "
            "WHERE b.key IS NULL OR (b.status IN ('done','failed') AND (t.status <> b.status OR t.updated > b.updated)) "
            "OR (b.status = 'pending' AND t.priority <> b.priority) ORDER BY t.dataset, t.priority, t.key").fetchall()

    @staticmethod
    def report(ch: list[tuple], sample: int = 5) -> dict:
        out: dict[str, dict] = {}
        for ds, key, kind, _ob, _ns, _op, np_, lane in ch:
            d = out.setdefault(ds, {"lane": lane, "added": 0, "requeued": 0, "bumped": 0, "daily_band": 0,
                                    "sample": []})
            d[kind] += 1
            d["daily_band"] += BAND_LO <= np_ < BAND_HI
            if len(d["sample"]) < sample:
                d["sample"].append(f"{kind}:{key}")
        return out

    def close(self) -> None:
        try:
            self.db.execute("DROP TABLE IF EXISTS temp.daily_base")
        except sqlite3.Error:
            pass


def _copy_state(src: Path, dst: Path) -> Path:
    """Consistent private copy of the queue for a dry run (sqlite online backup; the lanes may keep writing)."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    d = sqlite3.connect(dst)
    if src.exists():
        s = sqlite3.connect(src, timeout=60)
        try:
            s.backup(d)
        finally:
            s.close()
    d.close()
    return dst


# ── start condition ─────────────────────────────────────────────────────────────────────────────────────────────────
async def published_tills(ctx: Ctx, markets: list[str]) -> dict[str, dt.date | None]:
    out = {}
    for em in markets:
        e, m = em.split("/")
        try:
            doc = await ctx.get("iss", f"/history/engines/{e}/markets/{m}/dates")
            r = block_rows(doc, "dates")
            out[em] = _pdate(r[0]["till"]) if r else None
        except Exception as ex:
            log.warning("dates %s: %s", em, ex)
            out[em] = None
    return out


async def start_condition(ctx: Ctx, cal: Calendar, today: dt.date, wait: bool, max_wait_min: float,
                          poll_min: float) -> dict:
    """Ready when `till` of every REQUIRED market >= L (the last trading day before today). D = the smallest
    required `till` (= L when ready; later than L if the calendar missed a trading day; the last published day when
    the wait timed out)."""
    L = cal.last_on_or_before(today - D1)
    t0 = time.monotonic()
    while True:
        tills = await published_tills(ctx, REQUIRED_MARKETS + INFO_MARKETS)
        req = [tills[m] for m in REQUIRED_MARKETS]
        ready = all(req) and min(req) >= L
        waited = (time.monotonic() - t0) / 60
        if ready or not wait or waited + poll_min > max_wait_min:
            break
        log.info("start condition: tills %s < last trading day %s; waiting %.0f min",
                 {k: _iso(v) for k, v in tills.items()}, L, poll_min)
        await asyncio.sleep(poll_min * 60)
    D = min(min(req), today - D1) if all(req) else L
    if not ready:
        log.warning("start condition not met after %.0f min: tills %s, last trading day %s; D=%s", waited,
                    {k: _iso(v) for k, v in tills.items()}, L, D)
    return {"last_trading_day": L, "D": D, "ready": ready, "tills": tills,
            "waited_min": round((time.monotonic() - t0) / 60, 1)}


# ── configuration override ──────────────────────────────────────────────────────────────────────────────────────────
def load_conf(p: Paths) -> dict:
    f = p.root / "daily_jobs.json"
    if not f.exists():
        return {}
    try:
        return json.loads(f.read_text(encoding="utf-8"))
    except ValueError as e:
        log.error("daily_jobs.json is not valid JSON (%s); ignored", e)
        return {}


def effective_items(conf: dict) -> list[Item]:
    items = {it.id: it for it in ITEMS}
    order = [it.id for it in ITEMS]
    names = {f.name for f in fields(Item)}
    for spec in conf.get("items", []):
        spec = {k: v for k, v in spec.items() if k in names}
        if "id" not in spec:
            continue
        if spec["id"] in items:
            items[spec["id"]] = replace(items[spec["id"]], **spec)
        elif "datasets" in spec:
            items[spec["id"]] = Item(**spec)
            order.append(spec["id"])
    disabled = set(conf.get("disable", []))
    return [items[i] for i in order if i not in disabled]


# ── the run ─────────────────────────────────────────────────────────────────────────────────────────────────────────
def select_items(items: list[Item], jobs: list[str], only: list[str] | None, slot: str | None,
                 today: dt.date) -> tuple[list[Item], list[str]]:
    """Items of the jobs (and --only), of the snapshot slot when one is given; items whose `weekdays` exclude today
    are returned separately (reported as not scheduled today)."""
    sel = [it for it in items if it.job in jobs and (not only or it.id in only)]
    if slot is not None:
        sel = [it for it in sel if not it.slots or slot in it.slots]
    off = [it.id for it in sel if it.weekdays and today.isoweekday() not in it.weekdays]
    return [it for it in sel if it.id not in off], off


def _due_weekly(state: State, today: dt.date) -> bool:
    last = _pdate(state.kv_get("daily.weekly"))
    if last == today:
        return False
    return today.isoweekday() == 7 or (last is not None and (today - last).days >= 8)


def _due_monthly(state: State, cal: Calendar, D: dt.date) -> bool:
    last = state.kv_get("daily.monthly")
    if last == f"{D:%Y-%m}":
        return False
    if last is None:
        # month changed since the last run (track from daily.last to handle missed first day)
        last_run = state.kv_get("daily.last") or {}
        last_D = _pdate(last_run.get("D"))
        return not last_D or last_D.month != D.month
    return True


def _slot_now() -> str:
    now = dt.datetime.now(dt.timezone.utc) + MSK
    mins = now.hour * 60 + now.minute

    def dist(s: str) -> int:
        x = int(s[:2]) * 60 + int(s[2:])
        return min(abs(mins - x), 1440 - abs(mins - x))
    return min(SNAPSHOT_SLOTS, key=dist)


class _JobLock:
    """One daily-type job at a time per root (daily/post/weekly/monthly share a lock; snapshots have their own).
    Waits up to `wait_min` for a running job to finish."""

    def __init__(self, path: Path, wait_min: float):
        self.path, self.wait_min, self.lock = path, wait_min, None

    async def __aenter__(self):
        from .runner import LaneLock
        t0 = time.monotonic()
        while True:
            try:
                self.lock = LaneLock(self.path).__enter__()
                return self
            except RuntimeError:
                if (time.monotonic() - t0) / 60 >= self.wait_min:
                    raise
                await asyncio.sleep(30)

    async def __aexit__(self, *exc):
        if self.lock:
            self.lock.__exit__(*exc)


async def run(root: str | None = None, date: str | None = None, job: str = "daily", dry: bool = False,
              wait: bool = True, max_wait_min: float = 180, poll_min: float = 10, force: bool = False,
              auto: bool = True, only: list[str] | None = None, candles_budget: float | None = None,
              rate: float = 2.0, slot: str | None = None, ref_wait_min: float = 20, dump: str | None = None,
              lock_wait_min: float = 120) -> dict:
    p = get_paths(root)
    if job not in JOBS:
        raise ValueError(f"job must be one of {JOBS}")
    if dry:
        return await _run_dry(p, date, job, max_wait_min, poll_min, force, auto, only, candles_budget, rate, slot,
                              ref_wait_min, dump)
    lock = p.state / ("daily-snapshots.lock" if job == "snapshots" else "daily.lock")
    async with _JobLock(lock, lock_wait_min):
        state = State(p.state / "tasks.sqlite")
        try:
            return await _run(p, state, date, job, False, wait, max_wait_min, poll_min, force, auto, only,
                              candles_budget, rate, slot, ref_wait_min, dump)
        finally:
            state.close()


async def _run_dry(p: Paths, date, job, max_wait_min, poll_min, force, auto, only, candles_budget, rate, slot,
                   ref_wait_min, dump) -> dict:
    tmp = Path(tempfile.mkdtemp(prefix="moexdata_daily_dry_"))
    try:
        state = State(_copy_state(p.state / "tasks.sqlite", tmp / "tasks.sqlite"))
        try:
            return await _run(p, state, date, job, True, False, max_wait_min, poll_min, force, auto, only,
                              candles_budget, rate, slot, ref_wait_min, dump)
        finally:
            state.close()
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


async def _run(p: Paths, state: State, date: str | None, job: str, dry: bool, wait: bool, max_wait_min: float,
               poll_min: float, force: bool, auto: bool, only: list[str] | None, candles_budget: float | None,
               rate: float, slot: str | None, ref_wait_min: float, dump: str | None) -> dict:
    conf = load_conf(p)
    clients = {"iss": Client("iss", rate=rate, max_connections=2)}
    if token():
        clients["apim"] = Client("apim", rate=rate, max_connections=2)
    t_start = time.monotonic()
    started = dt.datetime.now(dt.timezone.utc)
    diff = None
    try:
        diff = QueueDiff(state.db)
        ctx = Ctx(p, state, clients)
        today = today_msk()
        cal = await Calendar.load(ctx)
        if date:
            D = dt.date.fromisoformat(date)
            info: dict[str, Any] = {"D": D, "ready": True, "explicit": True}
        elif job == "snapshots":
            D = cal.last_on_or_before(today - D1)
            info = {"D": D, "ready": True}
        else:
            info = await start_condition(ctx, cal, today, wait and not dry and job == "daily", max_wait_min,
                                         poll_min)
            D = info["D"]
        Y = last_day_of(cal, D, today)
        last = state.kv_get("daily.last") or {}
        last_D = _pdate(last.get("D"))
        env = Env(p, state, clients, cal, today, D, Y, last_D, dry, job,
                  slot=slot or (_slot_now() if job == "snapshots" else ""), conf=conf,
                  candles_budget=candles_budget if candles_budget is not None
                  else conf.get("candles_budget", DEFAULT_CANDLES_BUDGET))
        env.requests += ctx.requests
        env.tills.update(info.get("tills") or {})
        env.lanes = lanes_status(p)
        items = effective_items(conf)
        jobs = [job]
        if job == "daily" and auto:
            if _due_weekly(state, today):
                jobs.append("weekly")
            if _due_monthly(state, cal, D):
                jobs.append("monthly")
        same_D = last_D == D and last.get("job") == "daily" and not force and not date and job == "daily"
        head = {"run_date": today, "D": D, "Y": Y, "last_D": last_D, "jobs": jobs, "dry_run": dry, "start": info,
                "same_D": same_D, "slot": env.slot or None, "lanes": env.lanes}
        log.info("daily run: %s", json.dumps(head, default=str))
        summary: dict[str, Any] = {**head, "backlog": backlog(env), "unknown_requeued": fix_unknown(env)}
        sel, off_day = select_items(items, jobs, only, env.slot if job == "snapshots" else None, today)
        if off_day:
            summary["not_today"] = off_day
        rank = 0
        # stage 1: reference snapshots, then wait for them (listing diff / candle extension need today's listing)
        ref = [it for it in sel if it.barrier]
        for it in ref:
            env.summary.extend(await run_item(env, it, rank))
            rank += 1
        if ref:
            keys = {}
            for it in ref:
                for n in it.datasets:
                    if n in REGISTRY:
                        keys[n] = [k for (k,) in env.q("SELECT key FROM tasks WHERE dataset=? AND status IN "
                                                       "('pending','running') AND priority >= ? AND priority < ?",
                                                       (n, BAND_LO, BAND_HI))]
            summary["barrier"] = await barrier(env, keys, ref_wait_min)
        if "daily" in jobs or "weekly" in jobs:
            try:
                summary["events"] = await events_step(env)
            except Exception as e:  # report, go on with the items
                log.exception("events step failed")
                summary["events"] = {"events_error": f"{type(e).__name__}: {str(e)[:300]}"}
            for k, v in summary["events"].items():     # splits / changeover / series / listing: exit code 1
                if k.endswith("_error"):
                    env.summary.append({"item": "events", "job": job, "mode": "events", "dataset": k[:-6],
                                        "status": "error", "reason": str(v)[:300]})
        for it in sel:
            if it.barrier:
                continue
            if same_D and it.job == "daily" and it.anchor == "D" and it.mode in ("window", "history"):
                env.summary.append({"item": it.id, "job": it.job, "mode": it.mode, "dataset": ",".join(it.datasets),
                                    "status": "skipped", "reason": f"D={D} already processed (use --force)"})
                rank += 1
                continue
            env.summary.extend(await run_item(env, it, rank))
            rank += 1
        if job in ("daily", "post") and (not only or "qa" in only):
            try:
                summary["qa"] = qa_step(env, rank)
            except Exception as e:  # a broken quality file must not lose the summary and daily.last of the run
                log.exception("qa step failed")
                summary["qa"] = {"status": "error", "reason": f"{type(e).__name__}: {str(e)[:300]}"}
                env.summary.append({"item": "qa", "job": job, "mode": "qa", "dataset": "verify", "status": "error",
                                    "reason": summary["qa"]["reason"]})
        if job == "post" and (not only or "fwd_check" in only):
            try:
                summary["fwd_check"] = fwd_check_step(env)
            except Exception as e:
                log.exception("fwd check failed")
                summary["fwd_check"] = {"status": "error", "reason": f"{type(e).__name__}: {str(e)[:300]}"}
        summary["items"] = env.summary
        try:
            summary["events_written"] = str(write_events(env) or "")
        except Exception as e:
            log.exception("writing the events file failed")
            env.summary.append({"item": "events_file", "job": job, "mode": "events", "dataset": "daily_events",
                                "status": "error", "reason": f"{type(e).__name__}: {str(e)[:300]}"})
        summary["n_events"] = len(env.events)
        summary["events_sample"] = [{k: str(v) for k, v in e.items()} for e in env.events[:20]]
        summary["requests"] = env.requests
        changes = diff.changes()
        summary["queue_changes"] = QueueDiff.report(changes)
        tot = defaultdict(int)
        for d in summary["queue_changes"].values():
            for k in ("added", "requeued", "bumped", "daily_band"):
                tot[k] += d[k]
        summary["queue_totals"] = dict(tot)
        summary["errors"] = [r for r in env.summary if r.get("status") == "error"]
        if dump:
            _dump(Path(dump), changes)
            summary["dump"] = dump
        if not dry and not only:
            if job == "daily" and (last_D is None or D >= last_D):
                state.kv_set("daily.last", {"D": D.isoformat(), "job": "daily", "at": started.isoformat(
                    timespec="seconds"), "ready": info.get("ready", True)})
            if "weekly" in jobs:
                state.kv_set("daily.weekly", today.isoformat())
            if "monthly" in jobs:
                state.kv_set("daily.monthly", f"{D:%Y-%m}")
        summary["secs"] = round(time.monotonic() - t_start, 1)
        _write_summary(p, summary, job, dry, started)
        return summary
    finally:
        if diff:
            diff.close()
        for c in clients.values():
            await c.aclose()


def _dump(path: Path, changes: list[tuple]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["dataset", "key", "change", "old_status", "new_status", "old_priority", "new_priority", "lane"])
        w.writerows(changes)


def _write_summary(p: Paths, summary: dict, job: str, dry: bool, started: dt.datetime) -> Path:
    msk = started + MSK
    slot = f"-{summary['slot']}" if summary.get("slot") else ""
    f = p.logs / "daily" / f"{msk:%Y-%m-%d_%H%M%S}_{job}{slot}{'_dry' if dry else ''}.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    summary["summary_file"] = str(f)
    f.write_text(json.dumps(summary, default=str, ensure_ascii=False, indent=1), encoding="utf-8")
    return f


def format_summary(s: dict) -> str:
    lines = [f"{'DRY-RUN (nothing changed) ' if s['dry_run'] else ''}daily {s['jobs']} run {s['run_date']}  "
             f"D={s['D']}  Y={s['Y']}  last_D={s['last_D']}{'  slot=' + str(s['slot']) if s.get('slot') else ''}"]
    st = s.get("start", {})
    if st.get("tills"):
        lines.append(f"start condition: ready={st.get('ready')} last_trading_day={st.get('last_trading_day')} "
                     f"tills={ {k: str(v) for k, v in st['tills'].items()} } waited={st.get('waited_min')} min")
    lines.append(f"lanes alive: {s.get('lanes')}")
    if s.get("unknown_requeued"):
        lines.append(f"requeued 'unknown dataset' failures: {s['unknown_requeued']}")
    if s.get("barrier"):
        lines.append(f"reference barrier: {s['barrier']}")
    if s.get("not_today"):
        lines.append(f"items not scheduled for this weekday: {s['not_today']}")
    hdr = f"{'item':20} {'dataset':22} {'status':8} {'window':23} {'new':>5} {'requeue':>7} {'plan_rq':>7} " \
          f"{'bump':>5} {'run':>4} {'kept':>6} {'add+':>6} {'~req':>6}  note"
    lines += [hdr, "-" * len(hdr)]
    for r in s.get("items", []):
        note = r.get("reason") or r.get("note") or ""
        if r.get("universes") is not None:
            note = f"traded={r.get('traded')} forced={r.get('forced')} fresh={r.get('fresh')} " \
                   f"never_fetched={r.get('never_fetched')} budget={r.get('budget')} " \
                   f"deferred={r.get('deferred_budget')} extend_new={r.get('extend_new')}" + \
                   (f" errors={r['errors']}" if r.get("errors") else "")
        if r.get("plan_notes"):
            note = (note + " | " if note else "") + "; ".join(r["plan_notes"])
        lines.append(f"{r['item'][:20]:20} {str(r.get('dataset', ''))[:22]:22} {r.get('status', ''):8} "
                     f"{str(r.get('window', '')):23} {r.get('new', ''):>5} {r.get('requeue', ''):>7} "
                     f"{r.get('plan_requeued', ''):>7} {r.get('bump', ''):>5} {r.get('running', ''):>4} "
                     f"{r.get('kept', ''):>6} {r.get('add_only_new', ''):>6} {r.get('est_requests', ''):>6}  "
                     f"{str(note)[:110]}")
    qc = s.get("queue_changes") or {}
    lines.append(("would change" if s["dry_run"] else "queue changes") +
                 f" (exact diff): {s.get('queue_totals')}")
    for ds, d in sorted(qc.items()):
        lines.append(f"  {ds:22} lane={d['lane']:6} added {d['added']:6} requeued {d['requeued']:6} bumped "
                     f"{d['bumped']:6} (daily band {d['daily_band']})  e.g. {', '.join(d['sample'][:3])}")
    ev = s.get("events", {})
    if ev:
        lines.append(f"events: {s.get('n_events')} ({ {k: v for k, v in ev.items() if k != 'listing'} }); "
                     f"listing {ev.get('listing')}")
    if s.get("qa"):
        lines.append(f"qa: {s['qa']}")
    bl = s.get("backlog", {})
    if bl.get("daily_open"):
        lines.append(f"open daily-band tasks at start: {bl['daily_open']}")
    if s.get("errors"):
        lines.append(f"ERRORS: {[(e['item'], e.get('dataset'), e.get('reason')) for e in s['errors']]}")
    lines.append(f"{s.get('requests')} planning requests, {s.get('secs')} s; summary: {s.get('summary_file')}")
    return "\n".join(lines)


def list_items(conf: dict) -> str:
    lines = [f"{'item':22} {'job':19} {'mode':8} {'window':>10} {'anc':3} {'band':5} registered / missing datasets"]
    for it in effective_items(conf):
        win = it.window or (f"cal-{it.calendar_back}" if it.calendar_back is not None else f"D-{it.back}")
        if it.mode in ("replan", "all", "extend"):
            win = "-"
        reg = [n for n in it.datasets if n in REGISTRY]
        miss = [n for n in it.datasets if n not in REGISTRY]
        job = it.job + ("@" + ",".join(it.slots) if it.slots else "")
        lines.append(f"{it.id:22} {job:19} {it.mode:8} {win:>10} {it.anchor:3} {it.band:5} "
                     f"{reg or '-'}{' / missing ' + str(miss) if miss else ''}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    from .runner import setup_logging
    ap = argparse.ArgumentParser(prog="python -m moexdata.daily", description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=None, help="data root (default MOEX_DATA_ROOT or D:\\moex_data)")
    ap.add_argument("--job", default="daily", choices=JOBS)
    ap.add_argument("--slot", default=None, choices=SNAPSHOT_SLOTS, help="snapshots job slot (default: nearest)")
    ap.add_argument("--date", default=None, help="process this D (YYYY-MM-DD); skips the start condition")
    ap.add_argument("--dry-run", action="store_true", help="work on a copy of the queue; print what would change")
    ap.add_argument("--dump", default=None, help="CSV with every changed task (dataset, key, change, ...)")
    ap.add_argument("--no-wait", action="store_true", help="check the start condition once, do not wait")
    ap.add_argument("--max-wait-min", type=float, default=180)
    ap.add_argument("--poll-min", type=float, default=10)
    ap.add_argument("--ref-wait-min", type=float, default=20, help="max wait for the reference snapshots (0 = no)")
    ap.add_argument("--force", action="store_true", help="re-run D-anchored items even if D was processed")
    ap.add_argument("--no-auto", action="store_true", help="do not add due weekly/monthly jobs to a daily run")
    ap.add_argument("--only", default=None, help="comma-separated item ids (+ 'qa')")
    ap.add_argument("--candles-budget", type=float, default=None)
    ap.add_argument("--rate", type=float, default=2.0, help="requests/s of the planner itself (default 2)")
    ap.add_argument("--list", action="store_true", help="show the item table and which datasets exist")
    ap.add_argument("--json", action="store_true", help="print the summary as JSON")
    a = ap.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):      # a console code page must not crash the report (pythonw: None)
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    p = get_paths(a.root)
    if a.list:
        print(list_items(load_conf(p)))
        return 0
    setup_logging(p.logs / "daily.log")
    s = aio.run(run(a.root, a.date, a.job, a.dry_run, not a.no_wait, a.max_wait_min, a.poll_min, a.force,
                        not a.no_auto, a.only.split(",") if a.only else None, a.candles_budget, a.rate, a.slot,
                        a.ref_wait_min, a.dump))
    print(json.dumps(s, default=str, ensure_ascii=False, indent=1) if a.json else format_summary(s))
    return 1 if s.get("errors") else 0


if __name__ == "__main__":
    sys.exit(main())
