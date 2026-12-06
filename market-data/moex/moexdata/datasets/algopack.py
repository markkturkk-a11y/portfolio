"""AlgoPack (datashop) and the MOEX analytical products futoi / netflow2.

algopack      A1 eq / A2 fx / A3 fo -- /iss/datashop/algopack/{eq|fo|fx}/{tradestats|orderstats|obstats|hi2|alerts}
              ?date=D (apim, token). Whole market per calendar date, page 1000 rows, `start += rows received`,
              `data.cursor` TOTAL, no `limit` (ISS_API §4, §8.5). Datasets from 2020-01-03, alerts from 2024-01-03,
              fx/alerts does not exist. One task = (market, dataset, date):
                  lake/algopack/market={m}/dataset={ds}/year={Y}/{YYYY-MM-DD}.parquet   (no file for empty days)
              Planned up to min(data.dates.till, yesterday) of each dataset -> fo/orderstats' ~3-day batch lag is
              respected; each plan re-checks TOTAL of the last `verify_days` done dates (1 tiny request per date) and
              requeues the dates whose TOTAL changed (late batches, recalculations).
              An empty day (TOTAL=0) is accepted only after sanity checks (AlgoPack._check_empty): data.dates present,
              date <= till, no file of that date in the lake yet, and -- for a possible session day -- one tiny probe
              showing the latest published date is not empty (an unhealthy backend must not close tasks as empty).
futoi         F4 -- /iss/analyticalproducts/futoi/securities/{ticker}?from=&till= : open interest of individuals (FIZ)
              and legal entities (YUR) per underlying, 5-minute snapshots, since 2020-01-03. At most 1000 rows per
              answer, newest first, no pagination: windows are walked from the newest date down, a full (1000-row)
              answer is cut at its oldest (possibly partial) day and the next window ends at that day.
              Anonymous for dates older than 14 days -> this dataset runs on lane iss for months that ended >= 16 days
              ago (final version); one task = (ticker, month):
                  lake/futoi/ticker={t}/year={Y}/{YYYY-MM}.parquet
futoi_recent  the same files for the months that overlap the last 16 days, through apim (token), lane apim;
              re-planned daily (refresh), rewritten until the month is complete; `futoi` later rewrites the month once
              more anonymously when it is older than 16 days.
netflow2      56 -- /iss/analyticalproducts/netflow2/securities/{ticker}?from=&till= : daily "smart money" flows,
              2007-01-15 ... 2023-07-14 (product closed). Walked ascending with from = last date + 1 until an empty
              answer (asked twice), never stopping on a short answer. One-off archive, one task per ticker (anonymous,
              lane iss):
                  lake/netflow2/ticker={t}/netflow2.parquet
Ticker universes (futoi, netflow2) are built from dated snapshots of the list endpoints (futoi weekly since 2020,
netflow2 monthly 2007-2023) and cached in the state kv table; see docs/datasets/algopack.md.
Timestamps stay naive Moscow time; AlgoPack `tradetime` is the right edge of its 5-minute interval.
Token: an expired / revoked token makes apim answer HTTP 401, which the client raises as http.TokenRejected; the runner
puts the task back without spending an attempt and stops the apim lane (state/stop-apim). The module checks X-MicexPassport-Marker
(doc['_marker'], BACKFILL_PLAN §8): a 'granted' marker or no marker is accepted; any other marker (e.g., 'denied' for a
resource outside subscription) raises NotGranted (AccessDenied). Token_guard probes the token: if the probe also fails,
it's TokenRejected (apim refuses everything), if the probe succeeds, the resource is permanently denied (AccessDenied).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import logging

import pyarrow as pa
import pyarrow.compute as pc

from ..blocks import block_table, concat, cursor, rows
from ..http import AccessDenied, TokenRejected, TransientError
from ..state import Task
from ..store import lake_file, read_meta, write_parquet
from .base import Ctx, Dataset, IncompleteData, RetryLater, days, get_retry_empty, months, register, today_msk

log = logging.getLogger("moexdata.datasets.algopack")

P = 1e9                                   # priority = phase * 1e9 + order inside the phase (BACKFILL_PLAN §4)
REF_DAY = dt.date(2100, 1, 1)             # "newest first" without depending on the planning day

# ── AlgoPack ────────────────────────────────────────────────────────────────────────────────────────────────────────
FIRST = dt.date(2020, 1, 3)
FIRST_BY_DS = {"alerts": dt.date(2024, 1, 3)}
WEEKEND_SESSIONS_FROM = dt.date(2025, 3, 1)  # first weekend session in AlgoPack eq (research/algopack.md §2.3)
# Traded weekend days before WEEKEND_SESSIONS_FROM: the complete list of `dailytable.is_work_day=1` Sat/Sun of
# /iss/engines/{stock,currency,futures} (exchange calendar exceptions since 2018-05-09; checked 2026-09-26). These are
# full sessions (eq/fo/fx tradestats 2024-04-27: 22 806 / 10 986 / 569 rows) and must get the empty-day health probe
# like any weekday. 2022-03-05 is a work day of stock/currency but has 0 rows in all three AlgoPack markets.
WORKING_WEEKEND_DAYS = frozenset(dt.date.fromisoformat(x) for x in (
    "2021-02-20", "2022-03-05", "2024-04-27", "2024-11-02", "2024-12-28"))
STALL_DAYS = 14                             # data.dates.till older than this -> plan warns (source stopped publishing?)
DATASETS = {
    "eq": ["tradestats", "obstats", "orderstats", "hi2", "alerts"],
    "fo": ["tradestats", "obstats", "orderstats", "hi2", "alerts"],
    "fx": ["tradestats", "obstats", "orderstats", "hi2"],            # fx/alerts: data.dates = [None, None]
}
PHASE = {"eq": 1, "fx": 4, "fo": 5}
DS_ORDER = {"tradestats": 0, "obstats": 1, "orderstats": 2, "hi2": 3, "alerts": 4}
# key that must be unique inside one (market, dataset, date) file; None = whole row (alerts are events)
KEYS = {"tradestats": ("tradetime", "secid"), "obstats": ("tradetime", "secid"),
        "orderstats": ("tradetime", "secid"), "hi2": ("tradetime", "secid", "metric"), "alerts": None}
DEFAULT_VERIFY_DAYS = 7
# Duplicate keys that reproduce on a re-fetch are kept as a source quirk only while they are few (production
# 2026-09-26: 1-2 whole-row duplicates on some eq/alerts days). More is broken paging, not the source: a server that
# ignores `start` but echoes INDEX repeats page 1, and when TOTAL is a multiple of the page the row count still
# matches TOTAL -- the repeat reproduces on the re-fetch too (third review).
MAX_SOURCE_DUPS = 20
MAX_SOURCE_DUP_SHARE = 0.01


def _cols(s: str) -> list[str]:
    return s.split()


_TS = _cols("tradedate tradetime secid pr_open pr_high pr_low pr_close pr_std vol val trades pr_vwap pr_change "
            "trades_b trades_s val_b val_s vol_b vol_s disb pr_vwap_b pr_vwap_s systime sec_pr_open sec_pr_high "
            "sec_pr_low sec_pr_close")
_OS_FO = _cols("tradedate tradetime secid asset_code put_orders_b put_orders_s put_val_b put_val_s put_vol_b "
               "put_vol_s put_vwap_b put_vwap_s cancel_orders_b cancel_orders_s cancel_val_b cancel_val_s "
               "cancel_vol_b cancel_vol_s cancel_vwap_b cancel_vwap_s systime")
_OB_FO = _cols("tradedate tradetime secid asset_code mid_price micro_price spread_l1 spread_l2 spread_l3 spread_l5 "
               "spread_l10 spread_l20 levels_b levels_s vol_b_l1 vol_b_l2 vol_b_l3 vol_b_l5 vol_b_l10 vol_b_l20 "
               "vol_s_l1 vol_s_l2 vol_s_l3 vol_s_l5 vol_s_l10 vol_s_l20 vwap_b_l3 vwap_b_l5 vwap_b_l10 vwap_b_l20 "
               "vwap_s_l3 vwap_s_l5 vwap_s_l10 vwap_s_l20 systime")
_HI2 = _cols("tradedate tradetime secid metric value reference systime")
_ALERTS = _cols("tradedate tradetime secid alert_type threshold value reference systime")
EXPECTED_COLUMNS = {   # research/algopack.md §2.5, verified live 2026-09-26 (types stable 2020 -> 2026)
    ("eq", "tradestats"): set(_TS),
    ("fx", "tradestats"): set(_TS),
    ("fo", "tradestats"): set(_TS) | {"asset_code", "im", "oi_open", "oi_high", "oi_low", "oi_close"},
    ("eq", "orderstats"): (set(_OS_FO) - {"asset_code"}) | set(_cols(
        "put_vol put_val put_orders cancel_vol cancel_val cancel_orders")),
    ("fo", "orderstats"): set(_OS_FO),
    ("fx", "orderstats"): set(_OS_FO) - {"asset_code"},
    ("eq", "obstats"): set(_cols("tradedate tradetime secid spread_bbo spread_lv10 spread_1mio levels_b levels_s "
                                 "vol_b vol_s val_b val_s imbalance_vol_bbo imbalance_val_bbo imbalance_vol "
                                 "imbalance_val vwap_b vwap_s vwap_b_1mio vwap_s_1mio systime")),
    ("fo", "obstats"): set(_OB_FO),
    ("fx", "obstats"): set(_OB_FO) - {"asset_code", "spread_l20", "vol_b_l20", "vwap_b_l20", "vwap_s_l20"},
    ("eq", "hi2"): set(_HI2), ("fx", "hi2"): set(_HI2), ("fo", "hi2"): set(_HI2) | {"asset_code"},
    ("eq", "alerts"): set(_ALERTS), ("fo", "alerts"): set(_ALERTS) | {"asset_code"},
}


def _as_list(v) -> list | None:
    """Plan option -> list: JSON list, 'eq,fo', or '[eq,fo]' (PowerShell 5.1 strips the inner quotes of '["eq"]')."""
    if v is None:
        return None
    if isinstance(v, str):
        return [x.strip().strip("'\"") for x in v.strip().strip("[]").split(",") if x.strip().strip("'\"")]
    return [str(x) for x in v]


def _date(v) -> dt.date | None:
    """'YYYY-MM-DD', 'YYYY-MM' (first day) or 'YYYY' / 2024 (Jan 1st)."""
    if v is None or v == "":
        return None
    if isinstance(v, dt.date):
        return v
    s = str(v).strip()
    return dt.date.fromisoformat(s if len(s) > 7 else (s + "-01" if len(s) > 4 else s + "-01-01"))


def _month_end(y: int, m: int) -> dt.date:
    return dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)


def _date_hi(v) -> dt.date | None:
    """An `end` option is inclusive of its whole period: 'YYYY-MM-DD' as is, 'YYYY-MM' -> last day of the month,
    'YYYY' / 2024 -> Dec 31 (with _date, end='2024-12' would have meant 2024-12-01)."""
    d = _date(v)
    if d is None or isinstance(v, dt.date):
        return d
    s = str(v).strip()
    if len(s) <= 4:
        return dt.date(d.year, 12, 31)
    return _month_end(d.year, d.month) if len(s) <= 7 else d


def may_trade(d: dt.date) -> bool:
    """Can `d` be a session day of some AlgoPack market? Weekdays, the traded weekend days of the exchange calendar,
    and every day since the weekend sessions started."""
    return d.weekday() < 5 or d in WORKING_WEEKEND_DAYS or d >= WEEKEND_SESSIONS_FROM


def algopack_priority(m: str, ds: str, d: dt.date) -> float:
    return PHASE[m] * P + 1e6 + (REF_DAY - d).days * 10 + DS_ORDER[ds]


def dup_count(t: pa.Table, keys: tuple[str, ...] | None) -> int:
    """Rows beyond the first per key (whole row when keys is None)."""
    if not t.num_rows:
        return 0
    cols = list(keys) if keys else t.column_names
    try:
        return t.num_rows - t.group_by(cols).aggregate([]).num_rows
    except (pa.ArrowNotImplementedError, pa.ArrowInvalid, pa.ArrowTypeError):
        seen = set(zip(*[t.column(c).to_pylist() for c in cols]))
        return t.num_rows - len(seen)


TOKEN_PROBE = ("/datashop/algopack/eq/tradestats", {"date": "2019-01-01", "iss.only": "data.dates"})


def _note(ctx: Ctx, msg: str) -> None:
    """A plan-time remark: logged by the CLI, kept in the daily.py summary (plan_errors)."""
    ctx.extra.setdefault("plan_errors", []).append(msg)


class NotGranted(AccessDenied):
    """apim answered JSON whose X-MicexPassport-Marker is not 'granted': the data of this answer is not honoured
    (possibly empty or delayed). Resource-level (data outside the subscription -- apim answers 'denied' JSON e.g. for
    CETS marketdata with a valid token, http.py 2026-09-27) until the token probe says the token itself is refused."""


def _granted(doc: dict) -> bool:
    mk = doc.get("_marker")
    return mk is None or str(mk).lower() == "granted"


def check_grant(doc: dict, host: str, what: str) -> dict:
    """BACKFILL_PLAN §8: an apim answer must carry X-MicexPassport-Marker 'granted' (doc['_marker'], http.py; checked
    live on all 14 AlgoPack datasets 2026-09-27 and on futoi). Any other value -> NotGranted, an AccessDenied: the
    answer is never used (a 'denied' JSON could look like an empty day). The caller's token_guard decides: token probe
    refused too -> TokenRejected (lane stops, no attempt spent); probe granted -> only this resource is refused
    (permanent failure of the task, the lane goes on). No header at all (None) is not judged."""
    if host == "apim" and not _granted(doc):
        raise NotGranted(f"apim {what}: X-MicexPassport-Marker={doc.get('_marker')!r}, not 'granted'")
    return doc


async def token_guard(ctx: Ctx, err: AccessDenied) -> None:
    """Called when an apim request raised AccessDenied (HTTP 403, an HTML page, or NotGranted; a 401 is raised by the
    client itself as TokenRejected). One cheap probe of an always-subscribed resource:
    - the probe is refused too (AccessDenied, or a marker other than 'granted'; TokenRejected straight from the
      client) -> apim refuses everything (token / subscription / maintenance page): TokenRejected -- the runner puts
      the task back without spending an attempt and, on lane apim, creates state/stop-apim;
    - the probe is fine -> this resource really is refused: return (the caller re-raises / reports the AccessDenied).
    Before the third review a 'denied' marker raised TokenRejected directly: one resource outside the subscription
    would have stopped the whole apim lane (forward-only datasets included) on every restart."""
    try:
        doc = await ctx.get("apim", *TOKEN_PROBE)
    except AccessDenied as probe_err:
        log.error("apim refuses even the token probe (%s) after %s -- token / subscription / apim down", probe_err, err)
        raise TokenRejected(f"apim refuses the token probe too ({probe_err}); first refusal: {err}") from err
    if not _granted(doc):
        log.error("apim token probe answered X-MicexPassport-Marker=%r after %s -- token not honoured",
                  doc.get("_marker"), err)
        raise TokenRejected(f"apim token probe marker {doc.get('_marker')!r}; first refusal: {err}") from err


async def algopack_dates(ctx: Ctx, m: str, ds: str) -> tuple[dt.date | None, dt.date | None]:
    """Global (from, till) of an AlgoPack dataset -- `data.dates` (reliable in the by-date mode)."""
    doc = check_grant(await ctx.get("apim", f"/datashop/algopack/{m}/{ds}",
                                    {"date": "2019-01-01", "iss.only": "data.dates"}), "apim", f"{m}/{ds} data.dates")
    r = rows(doc, "data.dates")
    if not r:
        raise IncompleteData(f"algopack {m}/{ds}: no data.dates block")
    return _date(r[0].get("from")), _date(r[0].get("till"))


async def algopack_day(ctx: Ctx, path: str, date: str) -> tuple[pa.Table, int, tuple]:
    """Every row of one date: `start += rows received` until TOTAL; TOTAL and INDEX checked on every page."""
    tables, start, total, rng = [], 0, None, (None, None)
    while True:
        doc = check_grant(await get_retry_empty(ctx, "apim", path, {"date": date, "start": start}, "data"), "apim",
                          f"{path} {date}")
        if not isinstance(doc.get("data"), dict):
            raise IncompleteData(f"{path} {date}: no data block")
        cur = cursor(doc, "data")
        if cur is None:
            raise IncompleteData(f"{path} {date}: no data.cursor")
        if total is None:
            total = int(cur["TOTAL"])
        elif int(cur["TOTAL"]) != total:
            raise IncompleteData(f"{path} {date}: TOTAL changed {total} -> {cur['TOTAL']} while paging")
        if int(cur.get("INDEX", start)) != start:
            raise IncompleteData(f"{path} {date}: INDEX {cur.get('INDEX')} != start {start}")
        dr = rows(doc, "data.dates")
        if dr:
            rng = (_date(dr[0].get("from")), _date(dr[0].get("till")))
        t = block_table(doc, "data")
        if t.num_rows == 0:
            break
        tables.append(t)
        start += t.num_rows
        if start >= total:
            break
    table = concat(tables)
    if table.num_rows != total:
        raise IncompleteData(f"{path} {date}: {table.num_rows} rows != TOTAL {total}")
    return table, total, rng


@register
class AlgoPack(Dataset):
    name = "algopack"
    lane = "apim"
    host = "apim"
    description = "AlgoPack eq/fo/fx tradestats, orderstats, obstats, hi2, alerts: whole market per date (token)"

    async def plan(self, ctx: Ctx, markets=None, datasets=None, start: str | None = None, end: str | None = None,
                   verify_days: int = DEFAULT_VERIFY_DAYS, **_) -> list[Task]:
        if "apim" not in ctx.clients:
            raise RuntimeError("algopack needs the apim client (MOEX_TOKEN)")
        yday = today_msk() - dt.timedelta(days=1)
        last = yday                                         # the current day is never planned (incomplete)
        if end:
            last = min(last, _date_hi(end))                 # end='2024-12' = up to 2024-12-31
        mks = [x.lower() for x in _as_list(markets)] if markets else list(DATASETS)
        want = [x.lower() for x in _as_list(datasets)] if datasets else None
        for x in [*[m for m in mks if m not in DATASETS], *[d for d in want or [] if d not in DS_ORDER]]:
            _note(ctx, f"algopack: unknown market/dataset {x!r} ignored (markets {list(DATASETS)}, datasets "
                       f"{list(DS_ORDER)})")                 # was a KeyError (markets=EQ) or a silent 0-task plan
        out: list[Task] = []
        for m in [m for m in mks if m in DATASETS]:
            for ds in [d for d in (want or DATASETS[m]) if d in DATASETS[m]]:
                try:
                    out += await self._plan_one(ctx, m, ds, start, last, yday, verify_days)
                except (TransientError, IncompleteData) as e:
                    # one dataset's failed data.dates request must not cancel the plan of the other 13 (daily.py
                    # plans them all in one call): reported, and the next plan adds this dataset's dates
                    _note(ctx, f"algopack {m}/{ds}: not planned this time ({type(e).__name__}: {str(e)[:200]})")
                except AccessDenied as e:
                    await token_guard(ctx, e)                  # token refused -> TokenRejected: the plan fails
                    _note(ctx, f"algopack {m}/{ds}: refused although the token works -- not in the subscription? "
                               f"not planned ({str(e)[:200]})")
        return out

    async def _plan_one(self, ctx: Ctx, m: str, ds: str, start, last: dt.date, yday: dt.date,
                        verify_days) -> list[Task]:
        lo_src, till = await algopack_dates(ctx, m, ds)
        if lo_src is None or till is None:
            _note(ctx, f"algopack {m}/{ds}: no data range, skipped")
            return []
        if (yday - till).days > STALL_DAYS:                    # planning stops at till: say so when it stops moving
            _note(ctx, f"algopack {m}/{ds}: data.dates.till {till} is {(yday - till).days} days behind yesterday -- "
                       f"source not publishing? dates after it are not planned")
        first = await self._first(ctx, m, ds, lo_src)
        lo = max(first, _date(start)) if start else first
        hi = min(till, last)                                   # fo/orderstats: till lags 3-6 days
        out = [self.task(f"{m}/{ds}/{d.isoformat()}", algopack_priority(m, ds, d), market=m, dataset=ds,
                         date=d.isoformat()) for d in days(lo, hi)]   # calendar days: weekend sessions exist
        # the TOTAL re-check covers the last `verify_days` days up to hi whatever `start` is: it only looks at done
        # tasks (daily.py passes start = first day of the month, which would shrink it to 1-4 days at the beginning
        # of every month)
        if verify_days and hi >= first:
            await self._verify(ctx, m, ds, max(first, hi - dt.timedelta(days=int(verify_days))), hi)
        return out

    async def _first(self, ctx: Ctx, m: str, ds: str, lo_src: dt.date) -> dt.date:
        """First date to plan. The known start (2020-01-03, alerts 2024-01-03) equals data.dates.from today; if the
        source ever reports OLDER history (an extension), it is taken once a probe shows rows on that first date --
        a bogus `from` cannot flood the queue with empty days. Before: the known start capped it silently."""
        known = FIRST_BY_DS.get(ds, FIRST)
        if lo_src >= known:
            return lo_src
        try:
            doc = check_grant(await ctx.get("apim", f"/datashop/algopack/{m}/{ds}",
                                            {"date": lo_src.isoformat(), "iss.only": "data.cursor"}), "apim",
                              f"{m}/{ds} {lo_src} probe")
            cur = cursor(doc, "data")
            total = int(cur["TOTAL"]) if cur else 0
        except TransientError:
            total = 0
        _note(ctx, f"algopack {m}/{ds}: data.dates.from {lo_src} is before the known start {known}; TOTAL there = "
                   f"{total} -> planned from {lo_src if total > 0 else known}")
        return lo_src if total > 0 else known

    async def _verify(self, ctx: Ctx, m: str, ds: str, lo: dt.date, hi: dt.date) -> None:
        """Requeue done dates in [lo, hi] whose current TOTAL differs from the rows written. A transient failure
        stops the re-check (reported) without losing what it found so far or the plan itself."""
        done = ctx.state.db.execute(
            "SELECT key, rows FROM tasks WHERE dataset=? AND status='done' AND key BETWEEN ? AND ?",
            (self.name, f"{m}/{ds}/{lo.isoformat()}", f"{m}/{ds}/{hi.isoformat()}")).fetchall()
        bad, blind, checked = [], [], 0
        try:
            for key, n in done:
                doc = check_grant(await ctx.get("apim", f"/datashop/algopack/{m}/{ds}",
                                                {"date": key.rsplit("/", 1)[1], "iss.only": "data.cursor"}), "apim",
                                  key)
                checked += 1
                cur = cursor(doc, "data")
                if cur is None:
                    blind.append(key)                          # not verifiable now: say so, do not pass silently
                elif int(cur["TOTAL"]) != int(n or 0):
                    bad.append(key)
        except TransientError as e:
            _note(ctx, f"algopack {m}/{ds}: TOTAL re-check stopped after {checked} of {len(done)} dates "
                       f"({str(e)[:160]})")
        if bad:
            ctx.state.requeue(self.name, bad)
            _note(ctx, f"algopack {m}/{ds}: TOTAL changed, requeued {len(bad)}: {bad[:5]}")
        if blind:
            _note(ctx, f"algopack {m}/{ds}: verify got no data.cursor for {len(blind)} dates (not checked): {blind[:5]}")

    async def run(self, ctx: Ctx, task: Task) -> int:
        try:
            return await self._run(ctx, task)
        except AccessDenied as e:
            await token_guard(ctx, e)
            raise

    async def _run(self, ctx: Ctx, task: Task) -> int:
        m, ds, date = task.p["market"], task.p["dataset"], task.p["date"]
        d = dt.date.fromisoformat(date)
        path = f"/datashop/algopack/{m}/{ds}"
        out = lake_file(ctx.paths, "algopack", f"market={m}", f"dataset={ds}", f"year={d.year}", name=date)
        table, total, (lo_src, till) = await algopack_day(ctx, path, date)
        if total == 0:
            await self._check_empty(ctx, path, d, lo_src, till, out)
            return 0                                           # holiday / weekend / before the dataset starts
        dates = set(table.column("tradedate").to_pylist()) if "tradedate" in table.column_names else {None}
        if dates != {d}:
            raise IncompleteData(f"{path} {date}: rows for other dates {sorted(map(str, dates))[:3]}")
        meta = {"dataset": self.name, "key": task.key, "src": path, "params": {"date": date}, "total": total,
                "dates_till": till}
        dups = dup_count(table, KEYS[ds])
        if dups > max(MAX_SOURCE_DUPS, MAX_SOURCE_DUP_SHARE * table.num_rows):
            raise IncompleteData(f"{path} {date}: {dups} duplicate keys {KEYS[ds]} in {table.num_rows} rows -- a "
                                 f"repeated page (start ignored?), not a source quirk")
        if dups:
            again, _, _ = await algopack_day(ctx, path, date)  # reproducible duplicates recorded with flag (found in sources eq/alerts, fo/hi2, fo/alerts: 9 files)
            if not again.equals(table):
                raise IncompleteData(f"{path} {date}: {dups} duplicate keys {KEYS[ds]}, not reproducible")
            meta["duplicate_keys"] = dups                      # reproducible -> in the source: keep and flag
            ctx.extra["note"] = f"duplicate_keys={dups}"
            log.warning("algopack %s/%s %s: %d duplicate keys in the source (kept)", m, ds, date, dups)
        exp = EXPECTED_COLUMNS.get((m, ds))
        if exp and set(table.column_names) != exp:
            meta["schema_diff"] = {"new": sorted(set(table.column_names) - exp),
                                   "missing": sorted(exp - set(table.column_names))}
            log.warning("algopack %s/%s %s: schema differs %s", m, ds, date, meta["schema_diff"])
        return write_parquet(out, table, meta)

    @staticmethod
    async def _check_empty(ctx: Ctx, path: str, d: dt.date, lo_src: dt.date | None, till: dt.date | None,
                           out) -> None:
        """An empty day (TOTAL=0) is accepted as 'no trading' only if the source looks healthy; otherwise
        IncompleteData (retry) -- an empty answer is the one outcome the TOTAL / INDEX checks cannot catch:
        - no data.dates block in the answer: not a normal by-date answer;
        - d > data.dates.till: not published yet -- only planned dates reach here, so till moved back (a batch or a
          full recalculation in progress, fo/orderstats): RetryLater, the wait spends no attempt;
        - the lake already holds rows of this date (a verify requeue after a TOTAL change): never replace data by
          'nothing' silently -- the file is kept and the task retried / failed visibly;
        - a date that can be a session (may_trade: Mon-Fri, the traded Saturdays of the exchange calendar, any day
          since the weekend sessions of 2025-03-01) inside [from, till]: one tiny probe of the dataset's latest
          published date must show TOTAL > 0. An apim backend answering 'TOTAL 0' for everything would otherwise mark
          the whole queue done with 0 rows."""
        if till is None:
            raise IncompleteData(f"{path} {d}: empty answer without data.dates")
        if d > till:
            raise RetryLater(f"{path} {d}: not published yet (data.dates.till={till})", 3600)
        if d == till:                                          # till is the last date WITH rows (checked live)
            raise IncompleteData(f"{path} {d}: TOTAL=0 for data.dates.till itself: source not healthy")
        if out.exists():
            n = read_meta(out).get("rows")
            raise IncompleteData(f"{path} {d}: source now answers TOTAL=0, the lake holds {n} rows of this date "
                                 f"(file kept; requeue after checking the source)")
        if (lo_src is None or d >= lo_src) and may_trade(d):
            doc = check_grant(await ctx.get("apim", path, {"date": till.isoformat(), "iss.only": "data.cursor"}),
                              "apim", f"{path} {till} probe")
            cur = cursor(doc, "data")
            if cur is None or int(cur["TOTAL"]) <= 0:
                raise IncompleteData(f"{path} {d}: empty day, and the latest published date {till} answers "
                                     f"TOTAL={cur and cur['TOTAL']}: source not healthy")


# ── futoi ───────────────────────────────────────────────────────────────────────────────────────────────────────────
FUTOI_PATH = "/analyticalproducts/futoi/securities"
FUTOI_CAP = 1000                     # rows per answer, no pagination
# A short (final) answer whose oldest day is more than this many days after the window start is confirmed with one
# request for [start, oldest day - 1]: weekends + a Monday holiday leave <= 3 days; a ticker's first month, long
# January holidays -- or a lowered server cap -- leave more (third review; ~1 extra request per ticker and year)
FUTOI_GAP_DAYS = 3
ANON_LAG = 16                        # anonymous answers refuse the last 14 days; +2 days of margin
FUTOI_SAMPLE_EVERY = 7               # days between universe snapshots
PLAN_PACE_S = 0.3                    # pause between plan-time snapshot requests (~350 once): keep the host calm
FUTOI_MARGIN = dt.timedelta(days=14)  # around first/last seen date (> sampling step)
# row key: the source can hold two versions of the same snapshot (Si 2026-09-04 14:00-23:50: seqnum 85 and 86 with
# different pos) -- both are kept, so the key includes sess_id and seqnum
FUTOI_KEY = ("tradedate", "tradetime", "clgroup", "sess_id", "seqnum")
# liquidity order of the underlyings (research/futures.md: top ASSETCODE by turnover); others by snapshot count
FUTOI_TOP = ["si", "cr", "br", "mx", "gd", "ng", "ri", "mm", "sv", "eu", "usdrubf", "cnyrubf", "imoexf", "gldrubf",
             "gz", "sr", "rb", "lk", "vb", "rn", "gk", "mn", "pz", "ed", "eurrubf", "sberf", "gazpf"]


class Refused(Exception):
    """futoi / netflow2 answered with an ERROR_MESSAGE column (14-day limit of anonymous access)."""


def anon_cutoff() -> dt.date:
    """Latest date that is safe to ask anonymously (futoi, netflow2)."""
    return today_msk() - dt.timedelta(days=ANON_LAG)


def _error_message(doc: dict, block: str) -> str | None:
    b = doc.get(block)
    if isinstance(b, dict) and any(c.lower() == "error_message" for c in b.get("columns", [])):
        i = [c.lower() for c in b["columns"]].index("error_message")
        return str(b["data"][0][i]) if b.get("data") else "ERROR_MESSAGE"
    return None


async def _futoi_get(ctx: Ctx, host: str, ticker: str, lo: dt.date, hi: dt.date) -> pa.Table:
    path = f"{FUTOI_PATH}/{ticker}"
    doc = check_grant(await get_retry_empty(ctx, host, path, {"from": lo.isoformat(), "till": hi.isoformat()}, "futoi"),
                      host, f"futoi {ticker} {lo}..{hi}")
    if not isinstance(doc.get("futoi"), dict):
        raise IncompleteData(f"{host}{path}: no futoi block")
    err = _error_message(doc, "futoi")
    if err:
        raise Refused(f"{host}{path} {lo}..{hi}: {err}")
    return block_table(doc, "futoi")


async def _futoi_walk(ctx: Ctx, host: str, ticker: str, lo: dt.date, hi: dt.date,
                      used: list | None = None) -> list[pa.Table]:
    """[lo, hi] of one ticker through `host`, newest window first; a 1000-row answer drops its oldest day, and the
    next window ends at that day. A continuation window therefore always contains the cut day as its newest day, with
    every row already seen of it -- an empty answer or a missing row there is an ISS glitch (IncompleteData), never
    the end of the data. An empty first window is asked twice (an empty month is written as 'no file').
    Two assumptions of the cut are checked, not trusted (third review): answers are newest first (an ascending answer
    would keep the oldest days and drop the newest ones), and a short answer really is the end -- when its oldest day
    lies more than FUTOI_GAP_DAYS after `lo`, one request confirms the days before it are empty; rows there mean the
    server cap is below FUTOI_CAP (the answer was cut): its size becomes the cap and the walk goes on.
    `used` (optional) collects the host switched to after an anonymous refusal (file metadata `hosts`)."""
    parts, till = [], hi
    cut: tuple[dt.date, set] | None = None                    # (day cut off the previous full answer, its row keys)
    reasked = False
    cap = FUTOI_CAP
    while till >= lo:
        try:
            t = await _futoi_get(ctx, host, ticker, lo, till)
        except Refused:
            if host == "iss" and "apim" in ctx.clients:       # clock skew around the 14-day border
                host = "apim"
                if used is not None:
                    used.append(host)
                continue
            raise
        if t.num_rows == 0:
            if cut is not None:
                raise IncompleteData(f"futoi {ticker} {lo}..{till}: empty answer, but {cut[0]} had {len(cut[1])}+ rows")
            if not reasked:
                reasked = True
                await asyncio.sleep(1)
                continue
            break
        dates = t.column("tradedate")
        dmin, dmax = pc.min(dates).as_py(), pc.max(dates).as_py()
        if dates.null_count or dmin is None or dmin < lo or dmax > till:
            raise IncompleteData(f"futoi {ticker} {lo}..{till}: rows outside the window ({dmin}..{dmax})")
        if not _newest_first(dates):
            raise IncompleteData(f"futoi {ticker} {lo}..{till}: rows are not newest first -- the day cut would lose "
                                 f"the newest days")
        if cut is not None:
            have = _row_keys(t.filter(pc.equal(dates, pa.scalar(cut[0], pa.date32()))))
            if dmax != cut[0] or not cut[1] <= have:
                raise IncompleteData(f"futoi {ticker} {lo}..{till}: continuation window starts at {dmax}, "
                                     f"{len(cut[1] - have)} of {len(cut[1])} rows seen of {cut[0]} are missing")
        full = t.num_rows >= cap
        if not full and (dmin - lo).days > FUTOI_GAP_DAYS:
            if (await _futoi_get(ctx, host, ticker, lo, dmin - dt.timedelta(days=1))).num_rows:
                cap = t.num_rows                               # the answer was cut: the server's cap is lower
                log.warning("futoi %s %s..%s: a %d-row answer was cut (older rows exist) -- server cap below %d?",
                            ticker, lo, till, cap, FUTOI_CAP)
                ctx.extra.setdefault("notes", []).append(f"futoi answers capped at {cap} rows (< {FUTOI_CAP})")
                full = True
        if not full:
            parts.append(t)
            break
        if dmin == dmax:
            raise IncompleteData(f"futoi {ticker} {dmin}: one day has >= {cap} rows, cannot page")
        older = pc.equal(dates, pa.scalar(dmin, pa.date32()))
        parts.append(t.filter(pc.invert(older)))
        cut = (dmin, _row_keys(t.filter(older)))
        till = dmin                                            # re-read the cut day completely
    return parts


def _row_keys(t: pa.Table) -> set:
    """Keys of futoi rows inside one day: (tradetime, clgroup, sess_id, seqnum)."""
    return set(zip(*[t.column(c).to_pylist() for c in FUTOI_KEY[1:]]))


def _newest_first(dates) -> bool:
    """tradedate never increases along the answer (futoi sends newest first; checked live 2026-09-27)."""
    a = dates.combine_chunks() if isinstance(dates, pa.ChunkedArray) else dates
    return len(a) < 2 or bool(pc.all(pc.greater_equal(a.slice(0, len(a) - 1), a.slice(1))).as_py())


async def futoi_range(ctx: Ctx, ticker: str, lo: dt.date, hi: dt.date) -> tuple[pa.Table, list[str]]:
    """All futoi rows of a ticker in [lo, hi]: anonymous host for dates <= anon_cutoff() when the lane has it,
    apim for the rest. Returns (table sorted by time, hosts used)."""
    cutoff = anon_cutoff()
    segs = []
    if hi > cutoff:
        if "apim" not in ctx.clients:
            raise RuntimeError(f"futoi {ticker}: dates after {cutoff} need the apim client (token)")
        segs.append(("apim", max(lo, cutoff + dt.timedelta(days=1)) if "iss" in ctx.clients else lo, hi))
    if lo <= cutoff and (hi <= cutoff or "iss" in ctx.clients):
        segs.append(("iss" if "iss" in ctx.clients else "apim", lo, min(hi, cutoff)))
    parts, hosts = [], []
    for host, a, b in segs:
        if a > b:
            continue
        used = [host]
        parts += await _futoi_walk(ctx, host, ticker, a, b, used)
        hosts += [h for h in used if h not in hosts]           # every host asked (iss, then apim after a refusal)
    t = concat(parts)
    if t.num_rows:
        t = t.sort_by([(c, "ascending") for c in FUTOI_KEY])
    return t, hosts


def _rank(tk: str, info: dict) -> int:
    return FUTOI_TOP.index(tk) if tk in FUTOI_TOP else 100 + max(0, 800 - int(info.get("n", 0)))


async def futoi_universe(ctx: Ctx, tickers=None, sample_every: int = FUTOI_SAMPLE_EVERY,
                         resample: bool = False) -> dict[str, dict]:
    """{ticker_lower: {ticker, first, last, n}} from end-of-day snapshots
    /iss/analyticalproducts/futoi/securities?date=D&latest=1 every `sample_every` days since 2020-01-03 plus the
    latest trading day (apim). Cached in kv 'futoi:universe'; later plans only sample the new dates."""
    today = today_msk()
    if tickers:
        return {t.lower(): {"ticker": t, "first": FIRST.isoformat(), "last": today.isoformat(), "n": 0}
                for t in _as_list(tickers)}
    cache = None if resample else ctx.state.kv_get("futoi:universe")
    info: dict[str, dict] = dict(cache["tickers"]) if cache else {}
    last_sample = _date(cache["last_sample"]) if cache else None
    cutoff, yday = anon_cutoff(), today - dt.timedelta(days=1)
    step = max(1, int(sample_every))
    samples = [FIRST + dt.timedelta(days=i) for i in range(0, (yday - FIRST).days + 1, step)]
    samples = [d for d in samples if last_sample is None or d > last_sample]
    if "apim" in ctx.clients and (last_sample is None or yday > last_sample):
        samples.append(yday)
    sampled = []

    def add(doc, d):
        for r in rows(doc, "futoi"):
            tk = str(r.get("ticker") or "")
            if not tk:
                continue
            x = info.setdefault(tk.lower(), {"ticker": tk, "first": d.isoformat(), "last": d.isoformat(), "n": 0})
            x["first"], x["last"] = min(x["first"], d.isoformat()), max(x["last"], d.isoformat())
            x["n"] += 1

    for d in sorted(set(samples)):
        host = "iss" if d <= cutoff else ("apim" if "apim" in ctx.clients else None)
        if host is None:
            continue
        await asyncio.sleep(PLAN_PACE_S)
        doc = check_grant(await ctx.get(host, FUTOI_PATH, {"date": d.isoformat(), "latest": 1}), host, f"futoi {d}")
        if _error_message(doc, "futoi"):
            continue
        if not rows(doc, "futoi") and d == yday:              # weekend / holiday: take the previous session
            prev = _date((rows(doc, "futoi.dates") or [{}])[0].get("prev"))
            if prev:
                doc = check_grant(await ctx.get(host, FUTOI_PATH, {"date": prev.isoformat(), "latest": 1}), host,
                                  f"futoi {prev}")
                d = prev
        add(doc, d)
        sampled.append(d)
    if sampled:
        ctx.state.kv_set("futoi:universe", {"every": step, "tickers": info,
                                            "last_sample": max([*sampled, *([last_sample] if last_sample else [])])
                                            .isoformat()})
    return info


def _futoi_months(info: dict, lo: dt.date, hi: dt.date) -> list[tuple[int, int]]:
    a = max(lo, _date(info["first"]) - FUTOI_MARGIN)
    b = min(hi, _date(info["last"]) + FUTOI_MARGIN)
    return months(a, b) if a <= b else []


def _futoi_file(ctx: Ctx, ticker: str, y: int, m: int):
    return lake_file(ctx.paths, "futoi", f"ticker={ticker}", f"year={y}", name=f"{y:04d}-{m:02d}")


@register
class Futoi(Dataset):
    name = "futoi"
    lane = "iss"
    host = "iss"
    description = "futoi: FIZ/YUR open interest per underlying, 5 min, months older than 16 days (anonymous)"

    async def plan(self, ctx: Ctx, tickers=None, start: str | None = None, end: str | None = None,
                   sample_every: int = FUTOI_SAMPLE_EVERY, resample: bool = False, **_) -> list[Task]:
        cutoff = anon_cutoff()
        uni = await futoi_universe(ctx, tickers, sample_every, resample)
        # tasks are months: compare at month granularity. (Before: start='2020-01' was clipped to FIRST 2020-01-03
        # while end='2020-01' meant 2020-01-01 -> lo > hi, the first month of history could not be planned.)
        lo = (max(FIRST, _date(start)) if start else FIRST).replace(day=1)
        hi = min(cutoff, _date_hi(end)) if end else cutoff    # 'YYYY-MM' or a date: months up to that one
        out = []
        for tk, info in uni.items():
            rank = _rank(tk, info)
            for y, m in _futoi_months(info, lo, hi):
                if _month_end(y, m) > cutoff:                  # not final yet -> futoi_recent
                    continue
                out.append(self.task(f"{tk}/{y:04d}-{m:02d}", 5 * P + 4e8 + (2100 * 12 - (y * 12 + m)) * 1000 + rank,
                                     ticker=tk, year=y, month=m))
        return out

    async def run(self, ctx: Ctx, task: Task) -> int:
        try:
            return await self._run(ctx, task)
        except AccessDenied as e:
            if str(e).startswith("apim") and "apim" in ctx.clients:
                await token_guard(ctx, e)
            raise

    async def _run(self, ctx: Ctx, task: Task) -> int:
        tk, y, m = task.p["ticker"], task.p["year"], task.p["month"]
        lo = max(dt.date(y, m, 1), FIRST)
        hi = min(_month_end(y, m), today_msk() - dt.timedelta(days=1))
        if hi < lo:
            return 0
        t, hosts = await futoi_range(ctx, tk, lo, hi)
        if not t.num_rows:
            return 0
        bad = {x for x in t.column("ticker").to_pylist() if str(x).lower() != tk}
        if bad:
            raise IncompleteData(f"futoi {tk} {y}-{m:02d}: rows of other tickers {sorted(map(str, bad))[:3]}")
        meta = {"dataset": self.name, "key": task.key, "src": f"{FUTOI_PATH}/{tk}", "from": lo, "till": hi,
                "hosts": hosts}
        meta["versions"] = dup_count(t, FUTOI_KEY[:3])        # snapshots present in more than one version
        dups = dup_count(t, FUTOI_KEY)
        if dups:                                  # windows are disjoint by tradedate: only the source can do this
            again, _ = await futoi_range(ctx, tk, lo, hi)
            if not again.equals(t):
                raise IncompleteData(f"futoi {tk} {y}-{m:02d}: {dups} duplicate {FUTOI_KEY}, not reproducible")
            meta["duplicate_keys"] = dups
            ctx.extra["note"] = f"duplicate_keys={dups}"
            log.warning("futoi %s %d-%02d: %d duplicate keys in the source (kept)", tk, y, m, dups)
        return write_parquet(_futoi_file(ctx, tk, y, m), t, meta)


@register
class FutoiRecent(Futoi):
    name = "futoi_recent"
    lane = "apim"
    host = "apim"
    description = "futoi of the months overlapping the last 16 days (token), rewritten daily until final"

    async def plan(self, ctx: Ctx, tickers=None, refresh: bool = True, sample_every: int = FUTOI_SAMPLE_EVERY,
                   resample: bool = False, **_) -> list[Task]:
        if "apim" not in ctx.clients:
            raise RuntimeError("futoi_recent needs the apim client (MOEX_TOKEN)")
        cutoff, yday = anon_cutoff(), today_msk() - dt.timedelta(days=1)
        uni = await futoi_universe(ctx, tickers, sample_every, resample)
        out, stale = [], []
        for tk, info in uni.items():
            if _date(info["last"]) + FUTOI_MARGIN <= cutoff:     # not seen for a long time: nothing recent
                continue
            for y, m in months(cutoff + dt.timedelta(days=1), yday):
                key = f"{tk}/{y:04d}-{m:02d}"
                out.append(self.task(key, 5 * P + _rank(tk, info), ticker=tk, year=y, month=m))
                if refresh:
                    f = _futoi_file(ctx, tk, y, m)
                    need = min(_month_end(y, m), yday)
                    till = _date(read_meta(f).get("till")) if f.exists() else None
                    if till is None or till < need:
                        stale.append(key)
        if stale:
            n = ctx.state.requeue(self.name, stale, statuses=("done",))
            if n:
                ctx.extra.setdefault("plan_errors", []).append(f"futoi_recent: refreshed {n} month files")
        return out


# ── netflow2 ────────────────────────────────────────────────────────────────────────────────────────────────────────
NF_PATH = "/analyticalproducts/netflow2/securities"
NF_FIRST = dt.date(2007, 1, 1)
NF_LAST_KNOWN = dt.date(2023, 7, 14)     # the product stopped; later dates are still asked for (cost: nothing)
NF_CAP = 1000                            # rows per answer (informative: the walk goes on until an empty answer)


async def netflow2_universe(ctx: Ctx, tickers=None, sample_months: int = 1, resample: bool = False) -> dict:
    """{ticker_lower: {ticker, n}} from the list /iss/analyticalproducts/netflow2/securities?date=D sampled on the
    first weekday >= 15th of every `sample_months`-th month 2007-01 .. 2023-07, plus the undated (latest) list."""
    if tickers:
        return {t.lower(): {"ticker": t, "n": 0} for t in _as_list(tickers)}
    cache = None if resample else ctx.state.kv_get("netflow2:universe")
    if cache and cache.get("every") == sample_months:
        return cache["tickers"]
    info: dict[str, dict] = {}
    samples: list[dt.date | None] = [None]
    for i, (y, m) in enumerate(months(NF_FIRST, NF_LAST_KNOWN, newest_first=False)):
        if i % max(1, int(sample_months)):
            continue
        d = dt.date(y, m, 15)
        while d.weekday() >= 5:
            d += dt.timedelta(days=1)
        samples.append(min(d, NF_LAST_KNOWN))
    for d in samples:
        await asyncio.sleep(PLAN_PACE_S)
        doc = await ctx.get("iss", NF_PATH, {"date": d.isoformat()} if d else {})
        if _error_message(doc, "netflow2"):
            continue
        for r in rows(doc, "netflow2"):
            tk = str(r.get("ticker") or "")
            if tk:
                x = info.setdefault(tk.lower(), {"ticker": tk, "n": 0})
                x["n"] += 1
    ctx.state.kv_set("netflow2:universe", {"every": sample_months, "tickers": info})
    return info


@register
class Netflow2(Dataset):
    name = "netflow2"
    lane = "iss"
    host = "iss"
    description = "netflow2: daily smart-money flows per ticker 2007-01-15..2023-07-14 (closed product, one-off)"

    async def plan(self, ctx: Ctx, tickers=None, sample_months: int = 1, resample: bool = False, **_) -> list[Task]:
        uni = await netflow2_universe(ctx, tickers, sample_months, resample)
        order = sorted(uni.items(), key=lambda kv: (-int(kv[1].get("n", 0)), kv[0]))
        return [self.task(tk, 2 * P + 9e8 + i, ticker=tk) for i, (tk, _) in enumerate(order)]   # phase 2

    async def run(self, ctx: Ctx, task: Task) -> int:
        tk = task.p["ticker"]
        path = f"{NF_PATH}/{tk}"
        hi = anon_cutoff()
        tables, lo, reasked = [], NF_FIRST, None
        while lo <= hi:
            doc = await get_retry_empty(ctx, "iss", path, {"from": lo.isoformat(), "till": hi.isoformat()},
                                        "netflow2")
            if not isinstance(doc.get("netflow2"), dict):
                raise IncompleteData(f"{path}: no netflow2 block")
            err = _error_message(doc, "netflow2")
            if err:
                raise Refused(f"{path} {lo}..{hi}: {err}")
            t = block_table(doc, "netflow2")
            if t.num_rows == 0:
                if reasked != lo:                              # the end is confirmed by a second empty answer
                    reasked = lo
                    await asyncio.sleep(1)
                    continue
                break
            ds = t.column("date").to_pylist()
            if None in ds or min(ds) < lo or max(ds) > hi or ds != sorted(ds):
                raise IncompleteData(f"{path} {lo}..{hi}: dates outside the window, null or not ascending "
                                     f"({min(d for d in ds if d is not None)}..{max(d for d in ds if d is not None)}"
                                     f" if any; {ds.count(None)} nulls)" if any(d is not None for d in ds)
                                     else f"{path} {lo}..{hi}: only null dates")
            tables.append(t)
            # walk on until an EMPTY answer (+1 request per ticker): a short answer is not trusted as the end, so a
            # changed server cap (1000 -> 500) cannot silently cut the archive
            lo = max(ds) + dt.timedelta(days=1)                # ascending, one row per date
        t = concat(tables)
        if not t.num_rows:
            return 0
        bad = {x for x in t.column("ticker").to_pylist() if str(x).lower() != tk}
        if bad:
            raise IncompleteData(f"{path}: rows of other tickers {sorted(map(str, bad))[:3]}")
        if dup_count(t, ("date",)):
            raise IncompleteData(f"{path}: duplicate dates")
        return write_parquet(lake_file(ctx.paths, "netflow2", f"ticker={tk}", name="netflow2"), t,
                             {"dataset": self.name, "key": task.key, "src": path, "from": NF_FIRST, "till": hi})
