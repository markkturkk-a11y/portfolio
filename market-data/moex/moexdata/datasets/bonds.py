"""Bond special sets (BACKFILL_PLAN B3-B6, ISS_API §8.6). Documentation: docs/datasets/bonds.md.

bondization       B4  coupons / amortizations / offers of the whole market (matured bonds included):
                      /iss/statistics/engines/stock/markets/bonds/bondization?limit=100&start=N[&from=&till=]
                      three blocks with their own cursors, paged with ONE shared start; `limit=100` is mandatory
                      (default page 20). One task = one event-date window of a dated snapshot:
                      le1999 (till 1999-12-31, no `from` -> also the offers dated '0000-00-00'), 2000 ... 2049,
                      ge2050 (from 2050-01-01, no `till`). Sum over windows == unfiltered TOTAL (verified).
                      mode=recent: one window [D-7, D+400] for the daily increment.
                      -> lake/bondization/block={coupons|amortizations|offers}/scope={full|recent}/snapshot=D/{window}.parquet
bondization_sec   B4+ per-security bondization for listed bonds (listing stock+state) that are absent from the latest
                      complete full snapshot. Both paths are read and compared per block, the fuller one is kept:
                      /iss/statistics/engines/stock/markets/bonds/bondization/{secid}?limit=unlimited (cursors for
                      coupons/amortizations only, no offers.cursor) and /iss/securities/{secid}/bondization?limit=unlimited.
                      -> lake/bondization_sec/block={b}/{secid}.parquet
zcyc              B5  G-curve end of day /iss/engines/stock/zcyc?date=D since 2014-01-06, blocks params, yearyields,
                      securities, maxdates. One task = one month (days up to yesterday; an all-empty weekday is read
                      twice). A plan without start/end re-plans months that were planned partially (same key and file).
                      -> lake/zcyc/block={b}/year=Y/YYYY-MM.parquet
zcyc_intraday     B5  intraday G-curve parameters /iss/history/engines/stock/zcyc?date=D since 2019-11-15 (whole day in
                      one answer). One task = one day; the last row is checked against the EOD params.
                      -> lake/zcyc_intraday/year=Y/YYYY-MM-DD.parquet
monthendaccints   B6  accrued interest at month ends /iss/statistics/engines/stock/markets/bonds/monthendaccints?date=D,
                      D from `monthend_accints.index` (row count checked against its securities_count).
                      -> lake/monthendaccints/year=Y/YYYY-MM-DD.parquet
bond_yields       B3  yields and spreads of every bond row by date /iss/history/engines/stock/markets/bonds/yields?date=D
                      since 2017-12-25 (earlier rows exist but carry no values): 100 rows/page, no cursor -> the row
                      count is checked against history.cursor TOTAL of the daily history of the same date (equal on
                      every sampled date); TOTAL 0 is confirmed by an empty first yields page. One task = one day.
                      Own bounded pager (a page equal to the previous one = `start` ignored -> IncompleteData).
                      -> lake/bond_yields/year=Y/YYYY-MM-DD.parquet
By-date sets (zcyc, zcyc_intraday, bond_yields) never plan or read days after yesterday (MSK): today is not final.

Validation pattern: a missing block / cursor (transport-level damage, also on any page of a yields day), a TOTAL that
changes while paging and a page that repeats the previous one raise IncompleteData. Every other anomaly (foreign dates,
partial curve blocks, count vs another endpoint, duplicates, EOD mismatch) triggers one immediate second fetch inside
the task: identical answer -> it is a property of the source, the data is written (rows of foreign dates dropped: they
belong to their own date's task) and the anomaly is recorded in the file metadata (`notes`), in tasks.note (via
ctx.extra['note']) and in state kv `notes/<dataset>/<key>`; different answer -> IncompleteData. List plan options accept
bare CLI values (`-o secids=A,B`, `-o windows=2004`).
Strict first, lenient from attempt LENIENT_ATTEMPT (the runner has retried after 60 and 120 s by then):
  - paged bondization (cursor TOTAL vs rows, window filter): a stable source defect must not lose a whole window;
  - a GAP = a whole block / day empty while an independent reference says it has rows (yields day vs history TOTAL,
    intraday day vs EOD params, month-end date vs securities_count, a curve day without one of its four blocks). An
    immediate second read cannot tell a transient server state from a stable gap, and accepting it loses the whole
    day for good (only a note would remain), so it fails the attempt first and is accepted with a note later (R-28).
An empty result decided by one answer is confirmed by a second read (bondization window with all TOTALs 0, zcyc weekday
without blocks, bond_yields day with history TOTAL 0). A clean re-run deletes the kv note of an earlier run.
bondization_sec keeps only rows of its own secid (a path that answers another resource must not fill the file of this
secid; R-29). Daily increment: `-o refresh_days=N` re-queues the done tasks covering the last N days (reload window).
"""
from __future__ import annotations

import datetime as dt
import json
import math
from collections import defaultdict
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from ..blocks import block_table, concat, cursor, rows
from ..state import Task
from ..store import lake_file, write_parquet
from .base import (Ctx, Dataset, IncompleteData, days, get_retry_empty, month_days, months, register,
                   today_msk)

# queue: priority = phase * 1e9 + order inside the phase (BACKFILL_PLAN §4). Phase 1, step 3 comes after the bond daily
# history (history.py: stock/bonds 1e9+2e7, state/bonds 1e9+3e7) and before the 1-min share candles (1e9+5e8).
# B3 yields are phase 2, after the 60-min candles (candles bonds_all 2e9+2e8).
P = 1e9
BASE_BONDIZATION = 1 * P + 4.0e7
BASE_BONDIZATION_SEC = 1 * P + 4.1e7
BASE_ZCYC = 1 * P + 4.2e7
BASE_ZCYC_INTRADAY = 1 * P + 4.3e7
BASE_MONTHEND = 1 * P + 4.4e7
BASE_YIELDS = 2 * P + 3.0e8
_MAX_ORD = dt.date(2100, 1, 1).toordinal()
LENIENT_ATTEMPT = 3          # runner attempt from which a stable count defect of paged bondization is accepted


def _newest_first(d: dt.date) -> float:
    return float(_MAX_ORD - d.toordinal())


def _month_prio(y: int, m: int) -> float:
    return (2100 - y) * 100 + (13 - m)


def _d(x) -> dt.date | None:
    if x is None or isinstance(x, dt.date):
        return x
    return dt.date.fromisoformat(str(x))


def _as_list(x) -> list[str] | None:
    """A list plan option. The CLI parses `-o k=v` as JSON when it can, so a bare value arrives as a string or a number
    (`-o secids=RU000A10DBB8` -> 'RU000A10DBB8', `-o windows=2001` -> 2001): iterating it would plan one task per
    character. Bare values may be comma-separated."""
    if x is None or x == "" or x == []:
        return None
    if isinstance(x, (list, tuple, set)):
        return [str(v) for v in x]
    return [s.strip() for s in str(x).split(",") if s.strip()]


# ── shared helpers ─────────────────────────────────────────────────────────────────────────────────────────────────
def _fingerprint(t: pa.Table) -> list:
    """Order-independent content of a table (for 'is the second fetch identical?')."""
    if t.num_rows == 0:
        return []
    cols = [t.column(c).to_pylist() for c in t.column_names]
    return sorted(repr(r) for r in zip(*cols))


def _dup_rows(t: pa.Table, cols: list[str] | None = None) -> int:
    if t.num_rows == 0:
        return 0
    cols = [c for c in (cols or t.column_names) if c in t.column_names]
    keys = list(zip(*[t.column(c).to_pylist() for c in cols]))
    return len(keys) - len(set(keys))


def _foreign_dates(t: pa.Table, col: str, d: dt.date) -> list:
    if t.num_rows == 0 or col not in t.column_names:
        return []
    return sorted({v for v in t.column(col).to_pylist() if v != d}, key=str)


def _only_date(t: pa.Table, col: str, d: dt.date) -> pa.Table:
    """Rows of date d only (a confirmed foreign-date answer: those rows belong to their own date's task)."""
    if t.num_rows == 0 or col not in t.column_names:
        return t
    return t.filter(pa.array([v == d for v in t.column(col).to_pylist()], type=pa.bool_()))


def _same(a: dict[str, pa.Table], b: dict[str, pa.Table]) -> bool:
    return all(_fingerprint(a[k]) == _fingerprint(b[k]) for k in a)


def _write(path: Path, table: pa.Table, meta: dict) -> int:
    """Write a non-empty table; an empty result removes a stale file of an earlier run (no empty files)."""
    if table.num_rows == 0:
        path.unlink(missing_ok=True)
        return 0
    return write_parquet(path, table, meta)


def _requeue(ctx: Ctx, dataset: str, keys: list[str]) -> int:
    """Daily reload window: send done/failed tasks back to pending (new keys are inserted by the planner)."""
    if not keys:
        return 0
    n = ctx.state.requeue(dataset, keys)
    if n:
        ctx.extra.setdefault("plan_errors", []).append(f"{dataset}: re-queued {n} task(s) of the reload window")
    return n


def _note(ctx: Ctx, task: Task, notes: list[str]) -> None:
    """Confirmed anomalies: `ctx.extra['note']` -> the runner stores it in tasks.note (<= 4 000 chars) and logs the task
    at INFO; the full list also goes to state kv `notes/<dataset>/<key>` (an empty result has no file to carry
    metadata). A clean (re-)run removes the kv record of an earlier run (the runner clears tasks.note itself), so both
    list only anomalies of the files on disk."""
    k = f"notes/{task.dataset}/{task.key}"
    if notes:
        ctx.extra["note"] = "; ".join(notes)
        ctx.state.kv_set(k, notes)
    elif ctx.state.kv_get(k) is not None:
        ctx.state.kv_delete(k)


def _gap(task: Task, where: str, gaps: list[str]) -> None:
    """A whole block / day is missing while a reference says it exists (R-28): fail the attempt before LENIENT_ATTEMPT
    (the runner retries after 60 and 120 s); from LENIENT_ATTEMPT on the caller confirms it by a second read and
    accepts it with a note. Raised before the second read: a strict attempt would discard it anyway."""
    if gaps and task.attempts < LENIENT_ATTEMPT:
        raise IncompleteData(f"{where}: {'; '.join(gaps)} (attempt {task.attempts} < {LENIENT_ATTEMPT}: retried later)")


def _yesterday() -> dt.date:
    """Last complete day (MSK). By-date sets stop here: a day still in progress is not final (the EOD curve of today
    is the curve of the last recalculation, the history of today is partial)."""
    return today_msk() - dt.timedelta(days=1)


def _hi(end: str | None) -> dt.date:
    """Planning end: `end` if given, never later than yesterday (future dates would complete empty and stay done)."""
    return min(_d(end), _yesterday()) if end else _yesterday()


# ── B4 bondization, market-wide ────────────────────────────────────────────────────────────────────────────────────
BZ_PATH = "/statistics/engines/stock/markets/bonds/bondization"
BZ_BLOCKS = ("coupons", "amortizations", "offers")
BZ_DATE = {"coupons": "coupondate", "amortizations": "amortdate", "offers": "offerdate"}
BZ_PAGE = 100


def bz_windows() -> list[tuple[str, str | None, str | None, int]]:
    """(name, from, till, year for ordering). Open ends catch '0000-00-00' offers and far-future coupons."""
    out = [("le1999", None, "1999-12-31", 1999)]
    out += [(str(y), f"{y}-01-01", f"{y}-12-31", y) for y in range(2000, 2050)]
    out.append(("ge2050", "2050-01-01", None, 2050))
    return out


async def bz_pages(ctx: Ctx, params: dict, lenient: bool = False,
                   notes: list[str] | None = None) -> tuple[dict[str, pa.Table], dict[str, int]]:
    """All pages of the three blocks with one shared start. Every page must hold exactly
    min(100, TOTAL - start) rows of each block; TOTALs must not change while paging.
    lenient: a page that stays wrong on 3 reads is accepted (recorded in `notes`) instead of raising.
    A page identical to the previous one means the server ignored `start` (several ISS lists do): always
    IncompleteData -- otherwise the duplicate check below would confirm it by a second pass and write page 1 N times."""
    tabs: dict[str, list[pa.Table]] = {b: [] for b in BZ_BLOCKS}
    totals: dict[str, int] | None = None
    start, prev = 0, None
    while True:
        q = {**params, "limit": BZ_PAGE, "start": start}
        bad: dict = {}
        for _ in range(3):                                   # a short page (false empty) is re-requested
            doc = await ctx.get("iss", BZ_PATH, q)
            tot = {}
            for b in BZ_BLOCKS:
                cur = cursor(doc, b)
                if not cur or cur.get("TOTAL") is None:
                    raise IncompleteData(f"{BZ_PATH} {q}: no {b}.cursor")
                tot[b] = int(cur["TOTAL"])
            if totals is None:
                totals = tot
            elif tot != totals:
                raise IncompleteData(f"{BZ_PATH} {params}: TOTAL changed while paging {totals} -> {tot}")
            page = {b: block_table(doc, b) for b in BZ_BLOCKS}
            want = {b: max(0, min(BZ_PAGE, totals[b] - start)) for b in BZ_BLOCKS}
            bad = {b: (page[b].num_rows, want[b]) for b in BZ_BLOCKS if page[b].num_rows != want[b]}
            if not bad:
                break
        else:
            msg = f"start={start}: rows (got, want) {bad} on 3 reads"
            if not lenient:
                raise IncompleteData(f"{BZ_PATH} {params} {msg}")
            if notes is not None:
                notes.append(f"{msg}; accepted (attempt >= {LENIENT_ATTEMPT})")
        fp = {b: _fingerprint(page[b]) for b in BZ_BLOCKS if page[b].num_rows}
        if fp and fp == prev:
            raise IncompleteData(f"{BZ_PATH} {params}: page start={start} repeats the previous page (start ignored?)")
        prev = fp
        for b in BZ_BLOCKS:
            if page[b].num_columns:
                tabs[b].append(page[b])
        start += BZ_PAGE
        if start >= max(totals.values()):
            break
    return {b: concat(v) for b, v in tabs.items()}, totals or {}


@register
class Bondization(Dataset):
    name = "bondization"
    lane = "iss"
    description = "coupons, amortizations, offers of all bonds (market-wide snapshot by event-date windows)"

    async def plan(self, ctx: Ctx, mode: str = "full", snapshot: str | None = None, windows: list[str] | None = None,
                   recent_back: int = 7, recent_ahead: int = 400, **_) -> list[Task]:
        snap = _d(snapshot) or today_msk()
        s = snap.isoformat()
        if mode == "recent":
            lo, hi = snap - dt.timedelta(days=recent_back), snap + dt.timedelta(days=recent_ahead)
            return [self.task(f"recent/{s}", BASE_BONDIZATION, scope="recent", snapshot=s, window="recent",
                              lo=lo.isoformat(), hi=hi.isoformat())]
        if mode != "full":
            raise ValueError(f"mode must be full|recent, not {mode}")
        windows = _as_list(windows)
        unknown = sorted(set(windows or []) - {w[0] for w in bz_windows()})
        if unknown:
            raise ValueError(f"unknown bondization windows {unknown}: le1999, 2000 ... 2049, ge2050")
        out = []
        for name, lo, hi, y in bz_windows():
            if windows and name not in windows:
                continue
            out.append(self.task(f"full/{s}/{name}", BASE_BONDIZATION + 1 + abs(y - snap.year), scope="full",
                                 snapshot=s, window=name, lo=lo, hi=hi))
        return out

    @staticmethod
    def _outside(t: pa.Table, b: str, lo: dt.date | None, hi: dt.date | None) -> list[bool]:
        """Per row: the event date lies outside the window (undated rows never do)."""
        col = BZ_DATE[b]
        if not t.num_rows or col not in t.column_names:
            return [False] * t.num_rows
        return [v is not None and bool((lo and v < lo) or (hi and v > hi)) for v in t.column(col).to_pylist()]

    def _clip(self, t: pa.Table, b: str, lo: dt.date | None, hi: dt.date | None) -> pa.Table:
        mask = self._outside(t, b, lo, hi)
        return t.filter(pa.array([not x for x in mask], type=pa.bool_())) if any(mask) else t

    async def run(self, ctx: Ctx, task: Task) -> int:
        p = task.p
        lo, hi = _d(p.get("lo")), _d(p.get("hi"))
        params = {"from": p.get("lo"), "till": p.get("hi")}
        lenient = task.attempts >= LENIENT_ATTEMPT
        notes: list[str] = []
        tabs, totals = await bz_pages(ctx, params, lenient, notes)
        if not any(totals.values()):
            # an empty window is decided by the cursors of ONE answer: confirm it (a false empty answer would
            # otherwise drop the whole window of this snapshot). Costs 1 request on the few really empty windows.
            tabs, totals = await bz_pages(ctx, params, lenient, notes)
        for b in BZ_BLOCKS:
            if tabs[b].num_rows != totals[b]:
                msg = f"{b} {tabs[b].num_rows} rows != TOTAL {totals[b]}"
                if not lenient:
                    raise IncompleteData(f"{BZ_PATH} {params}: {msg}")
                notes.append(f"{msg}; accepted (attempt >= {LENIENT_ATTEMPT})")
            n_out = sum(self._outside(tabs[b], b, lo, hi))
            if n_out:
                msg = f"{b} {BZ_DATE[b]} outside the window: {n_out} rows"
                if not lenient:
                    raise IncompleteData(f"{BZ_PATH} {params}: {msg}")
                # the filter let foreign rows through: they belong to (and are read by) their own window
                tabs[b] = self._clip(tabs[b], b, lo, hi)
                notes.append(f"{msg}; dropped (attempt >= {LENIENT_ATTEMPT})")
        dups = {b: _dup_rows(tabs[b]) for b in BZ_BLOCKS if _dup_rows(tabs[b])}
        if dups:                                     # a page shift or real duplicates: decide by a second pass
            tabs2, totals2 = await bz_pages(ctx, params, lenient, [])
            tabs2 = {b: self._clip(tabs2[b], b, lo, hi) for b in BZ_BLOCKS}
            if totals2 != totals or not _same(tabs, tabs2):
                raise IncompleteData(f"{BZ_PATH} {params}: duplicate rows {dups}, second pass differs")
            notes.append(f"duplicate rows in the source (confirmed by a second pass): {dups}")
        n = 0
        for b in BZ_BLOCKS:
            path = lake_file(ctx.paths, self.name, f"block={b}", f"scope={p['scope']}", f"snapshot={p['snapshot']}",
                             name=p["window"])
            n += _write(path, tabs[b], {"dataset": self.name, "key": task.key, "src": BZ_PATH, "params": params,
                                        "total": totals[b], "notes": notes})
        _note(ctx, task, notes)
        return n


# ── B4+ per-security bondization for bonds the market-wide snapshot does not contain ───────────────────────────────
def _listing_bonds(ctx: Ctx) -> dict[str, dt.date]:
    """secid -> latest history_till over the bond listings (stock + state) collected by the `listing` dataset."""
    out: dict[str, dt.date] = {}
    found = 0
    for engine in ("stock", "state"):
        f = ctx.paths.lake / "listing" / f"engine={engine}" / "market=bonds" / "listing.parquet"
        if not f.exists():
            continue
        found += 1
        t = pq.read_table(f, columns=["secid", "history_till"])
        for s, till in zip(t.column("secid").to_pylist(), t.column("history_till").to_pylist()):
            if s:
                till = till or dt.date(1900, 1, 1)
                out[s] = max(out.get(s, till), till)
    if not found:
        raise RuntimeError("bond listings not collected yet (run dataset 'listing': stock/bonds, state/bonds)")
    return out


def _own_secid(t: pa.Table, s: str) -> tuple[pa.Table, list[str]]:
    """(rows of secid s or without a secid, sorted other secids found)."""
    if not t.num_rows or "secid" not in t.column_names:
        return t, []
    vals = t.column("secid").to_pylist()
    other = sorted({x for x in vals if x and x != s})
    if not other:
        return t, []
    return t.filter(pa.array([not x or x == s for x in vals], type=pa.bool_())), other


def _bz_snapshots(ctx: Ctx) -> dict[str, tuple[int, int]]:
    """full snapshot date -> (done windows, planned windows), from the task queue."""
    res: dict[str, list[int]] = defaultdict(lambda: [0, 0])
    for key, status in ctx.state.db.execute(
            "SELECT key, status FROM tasks WHERE dataset='bondization' AND key LIKE 'full/%'").fetchall():
        snap = key.split("/")[1]
        res[snap][1] += 1
        res[snap][0] += status == "done"
    return {k: (v[0], v[1]) for k, v in res.items()}


def _snapshot_secids(ctx: Ctx, snap: str) -> set[str]:
    out: set[str] = set()
    for b in BZ_BLOCKS:
        d = ctx.paths.lake / "bondization" / f"block={b}" / "scope=full" / f"snapshot={snap}"
        for f in d.glob("*.parquet"):
            t = pq.read_table(f, columns=["secid"])
            out |= {s for s in t.column("secid").to_pylist() if s}
    return out


@register
class BondizationSec(Dataset):
    name = "bondization_sec"
    lane = "iss"
    description = "per-security bondization of listed bonds missing from the market-wide snapshot"

    async def plan(self, ctx: Ctx, snapshot: str | None = None, allow_partial: bool = False,
                   secids: list[str] | None = None, limit: int | None = None, **_) -> list[Task]:
        secids = _as_list(secids)
        if secids:
            targets = list(dict.fromkeys(secids))
        else:
            snaps = _bz_snapshots(ctx)
            n_win = len(bz_windows())
            ok = sorted(s for s, (done, planned) in snaps.items()
                        if done and (allow_partial or (done == planned == n_win)))
            if snapshot:
                if snapshot not in ok:
                    raise RuntimeError(f"bondization snapshot {snapshot} is not complete: {snaps.get(snapshot)} "
                                       f"(done, planned) of {n_win} windows; pass allow_partial=true to use it")
                snap = snapshot
            elif ok:
                snap = ok[-1]
            else:
                raise RuntimeError("no complete bondization full snapshot yet (plan + run dataset 'bondization')")
            have = _snapshot_secids(ctx, snap)
            listed = _listing_bonds(ctx)
            targets = sorted((s for s in listed if s not in have), key=lambda s: (-listed[s].toordinal(), s))
            ctx.extra.setdefault("plan_errors", []).append(
                f"bondization_sec: snapshot {snap}: {len(have)} secids; listed {len(listed)}; missing {len(targets)}")
        if limit:
            targets = targets[:int(limit)]
        return [self.task(s, BASE_BONDIZATION_SEC + i, secid=s) for i, s in enumerate(targets)]

    async def run(self, ctx: Ctx, task: Task) -> int:
        """Both per-security paths are read and compared block by block. The statistics path has cursors only for
        coupons and amortizations (`offers.cursor` does not exist there: checked on RU000A10DBB8, RU000A0JS4Z7,
        XXNOTEXIST1), so the general path is the independent completeness check for offers and a second source for
        the rest. Per block the fuller answer is kept; a difference between the paths is a note."""
        s = task.p["secid"]
        st_src, gen_src = f"{BZ_PATH}/{s}", f"/securities/{s}/bondization"   # 'unlimited' = all rows on both
        notes: list[str] = []
        doc = await ctx.get("iss", st_src, {"limit": "unlimited"})
        if not doc.get("_empty_body"):
            missing = [x for x in (*BZ_BLOCKS, "coupons.cursor", "amortizations.cursor") if x not in doc]
            if missing:
                raise IncompleteData(f"{st_src}: blocks missing {missing}")
        st = {b: block_table(doc, b) for b in BZ_BLOCKS}
        for b in ("coupons", "amortizations"):
            cur = cursor(doc, b)
            if cur and cur.get("TOTAL") is not None and st[b].num_rows != int(cur["TOTAL"]):
                msg = f"{b} {st[b].num_rows} rows != TOTAL {cur['TOTAL']}"
                if task.attempts < LENIENT_ATTEMPT:
                    raise IncompleteData(f"{st_src}: {msg}")
                notes.append(f"{msg}; accepted (attempt >= {LENIENT_ATTEMPT})")
        gdoc = await ctx.get("iss", gen_src, {"limit": "unlimited"})
        if not all(b in gdoc for b in BZ_BLOCKS):
            raise IncompleteData(f"{gen_src}: blocks missing {[b for b in BZ_BLOCKS if b not in gdoc]}")
        gen = {b: block_table(gdoc, b) for b in BZ_BLOCKS}
        # rows of another secid never go into this secid's file (R-29): a path that answers another resource (ISS_API
        # §11 p. 2: an unknown tail returns the parent) would otherwise fill it with other bonds' schedules, and the
        # count comparison below would prefer that answer. Those rows belong to (and are read by) their own secid.
        for name, tt in (("statistics", st), ("/securities", gen)):
            for b in BZ_BLOCKS:
                tt[b], other = _own_secid(tt[b], s)
                if other:
                    notes.append(f"{b}: {name} path returned rows of other secids {other[:3]} "
                                 f"({len(other)} secid(s)), dropped")
        tabs, srcs = {}, {}
        st_known = any(t.num_rows for t in st.values())     # empty statistics answer = normal for state-only bonds
        for b in BZ_BLOCKS:
            use_gen = gen[b].num_rows > st[b].num_rows
            tabs[b], srcs[b] = (gen[b], gen_src) if use_gen else (st[b], st_src)
            if st_known and gen[b].num_rows != st[b].num_rows:
                notes.append(f"{b}: statistics path {st[b].num_rows} rows, /securities path {gen[b].num_rows}; "
                             f"kept {'/securities' if use_gen else 'statistics'}")
        n = 0
        for b in BZ_BLOCKS:
            n += _write(lake_file(ctx.paths, self.name, f"block={b}", name=s), tabs[b],
                        {"dataset": self.name, "key": task.key, "src": srcs[b], "notes": notes,
                         "rows_statistics": st[b].num_rows, "rows_securities": gen[b].num_rows})
        _note(ctx, task, notes)
        return n


# ── B5 zero-coupon yield curve (G-curve) ───────────────────────────────────────────────────────────────────────────
ZCYC_EOD = "/engines/stock/zcyc"
ZCYC_BLOCKS = ("params", "yearyields", "securities", "maxdates")
ZCYC_FROM = dt.date(2014, 1, 6)
ZCYC_PERIODS = 11                                  # yearyields terms 0.25 ... 20 years (2014-01 ... 2026-09)
ZCYC_INTRA = "/history/engines/stock/zcyc"
ZCYC_INTRA_FROM = dt.date(2019, 11, 15)            # 2019-11-14 and earlier: empty (probed)
G_COLS = ["b1", "b2", "b3", "t1"] + [f"g{i}" for i in range(1, 10)]


def gcurve_yield(prm: dict, t: float) -> float:
    """Effective yield, % p.a., of the G-curve at term t years from EOD/intraday params (ISS_API §8.6)."""
    b1, b2, b3, t1 = (float(prm[k]) for k in ("b1", "b2", "b3", "t1"))
    g = [float(prm[f"g{i}"] or 0.0) for i in range(1, 10)]
    a, b = [0.0, 0.6], [0.6]
    for i in range(2, 9):
        a.append(a[-1] + 0.6 * 1.6 ** (i - 1))
    for _ in range(8):
        b.append(b[-1] * 1.6)
    G = b1 + (b2 + b3) * (t1 / t) * (1 - math.exp(-t / t1)) - b3 * math.exp(-t / t1)
    G += sum(g[i] * math.exp(-((t - a[i]) ** 2) / b[i] ** 2) for i in range(9))
    return 100 * (math.exp(G / 10000) - 1)


def _refresh_months(today: dt.date, n: int) -> list[str]:
    if not n:
        return []
    return [f"{y:04d}-{m:02d}" for y, m in months(today - dt.timedelta(days=int(n)), today)]


def _refresh_days(today: dt.date, n: int) -> list[str]:
    if not n:
        return []
    return [d.isoformat() for d in days(today - dt.timedelta(days=int(n)), today)]


def _month_last(y: int, m: int) -> dt.date:
    return dt.date(y + (m == 12), m % 12 + 1, 1) - dt.timedelta(days=1)


def _covers_month(p: dict) -> bool:
    """zcyc task params read the whole month (planned without start/end, or with a range covering the month)."""
    if not isinstance(p.get("year"), int) or not isinstance(p.get("month"), int):
        return True
    y, m = p["year"], p["month"]
    lo, end = _d(p.get("lo")) or ZCYC_FROM, _d(p.get("end"))
    return lo <= max(dt.date(y, m, 1), ZCYC_FROM) and (end is None or end >= _month_last(y, m))


def _widen_partial_months(ctx: Ctx, name: str, tasks: list[Task]) -> None:
    """A month task planned with start/end (tests, manual reloads) reads part of the month under the same key and file
    as the whole month. A later full plan would keep it (State.add ignores known keys) and the month file would stay
    partial for good, so the full plan puts such tasks back with whole-month params (State.requeue_with: status and
    params in one transaction; a task running right now is fixed by the next full plan)."""
    want = {t.key: t for t in tasks}
    stale = [k for k, prm in ctx.state.db.execute("SELECT key, params FROM tasks WHERE dataset=? AND status IN "
                                                  "('done', 'failed', 'pending')", (name,)).fetchall()
             if k in want and not _covers_month(json.loads(prm or "{}"))]
    if stale:
        ctx.state.requeue_with([want[k] for k in stale], statuses=("done", "failed", "pending"))
        ctx.extra.setdefault("plan_errors", []).append(
            f"{name}: {len(stale)} partial month task(s) re-planned as whole months {stale[:6]}")


@register
class Zcyc(Dataset):
    name = "zcyc"
    lane = "iss"
    description = "G-curve end of day (params, yearyields, securities, maxdates) since 2014-01-06, by month"

    async def plan(self, ctx: Ctx, start: str | None = None, end: str | None = None, refresh_days: int = 0,
                   **_) -> list[Task]:
        lo = max(ZCYC_FROM, _d(start)) if start else ZCYC_FROM
        hi = _hi(end)
        _requeue(ctx, self.name, _refresh_months(today_msk(), refresh_days))
        out = [self.task(f"{y:04d}-{m:02d}", BASE_ZCYC + _month_prio(y, m), year=y, month=m, lo=lo.isoformat(),
                         end=end) for y, m in months(lo, hi)]
        if not start and not end:
            _widen_partial_months(ctx, self.name, out)
        return out

    @staticmethod
    async def _day(ctx: Ctx, d: dt.date) -> dict[str, pa.Table]:
        doc = await get_retry_empty(ctx, "iss", ZCYC_EOD, {"date": d.isoformat()}, "params")
        if not all(b in doc for b in ZCYC_BLOCKS):              # empty body / damaged document
            raise IncompleteData(f"{ZCYC_EOD} date={d}: blocks missing {[b for b in ZCYC_BLOCKS if b not in doc]}")
        return {b: block_table(doc, b) for b in ZCYC_BLOCKS}

    @staticmethod
    def _day_gaps(tabs: dict[str, pa.Table]) -> list[str]:
        """Whole blocks missing from a curve day (R-28). On every one of the 3 202 curve days 2014-01-06 ... 2026-09-25
        of the real backfill all four blocks were present (params 1 row, yearyields 11, securities 11-32, maxdates 1).
        A `maxdates` row without a curve is normal: the stock market was closed on a working day (2022-02-28 ...
        2022-03-18), and it is not a gap."""
        npar = tabs["params"].num_rows
        if npar == 0:
            return ["yearyields/securities without params"] if (tabs["yearyields"].num_rows
                                                                 or tabs["securities"].num_rows) else []
        return [f"params without {b}" for b in ("yearyields", "securities", "maxdates") if not tabs[b].num_rows]

    @classmethod
    def _day_issues(cls, tabs: dict[str, pa.Table], d: dt.date) -> list[str]:
        """Anomalies of one EOD answer: foreign dates, several params rows, missing blocks (_day_gaps), a term grid
        other than the 11 terms (no cursor on these blocks: the fixed grid is the count check)."""
        out = []
        for b, t in tabs.items():
            bad = _foreign_dates(t, "tradedate", d)
            if bad:
                out.append(f"{b}: rows of other dates {bad[:3]}")
        npar = tabs["params"].num_rows
        if npar > 1:
            out.append(f"{npar} params rows")
        out += cls._day_gaps(tabs)
        nyy = tabs["yearyields"].num_rows
        if npar and nyy and nyy != ZCYC_PERIODS:
            out.append(f"{nyy} yearyields rows (expected {ZCYC_PERIODS})")
        return out

    async def run(self, ctx: Ctx, task: Task) -> int:
        p = task.p
        y, m = p["year"], p["month"]
        hi = _hi(p.get("end"))                  # evaluated at run time: the current month grows with each refresh
        acc: dict[str, list[pa.Table]] = {b: [] for b in ZCYC_BLOCKS}
        notes, no_curve = [], []
        for d in month_days(y, m, _d(p["lo"]), hi):
            tabs = await self._day(ctx, d)
            if d.weekday() < 5 and not any(t.num_rows for t in tabs.values()):
                # a weekday without any block: a holiday, or a false empty answer that would silently drop the day.
                # One more read decides (≈ 15 holidays a year -> ≈ 15 extra requests a year).
                tabs2 = await self._day(ctx, d)
                if any(t.num_rows for t in tabs2.values()):
                    notes.append(f"{d}: empty answer on the first read, data on the second (kept the second)")
                    tabs = tabs2
            issues = self._day_issues(tabs, d)
            if issues:                         # transient damage vs a property of the source: read the day again
                _gap(task, f"{ZCYC_EOD} date={d}", self._day_gaps(tabs))
                if not _same(tabs, await self._day(ctx, d)):
                    raise IncompleteData(f"{ZCYC_EOD} date={d}: {issues}; second fetch differs")
                notes += [f"{d}: {x} (confirmed by a second fetch)" for x in issues]
                tabs = {b: _only_date(t, "tradedate", d) for b, t in tabs.items()}
            npar = tabs["params"].num_rows
            if npar == 0 and tabs["maxdates"].num_rows:
                no_curve.append(d.isoformat())
            if npar == 1:
                prm = tabs["params"].to_pylist()[0]
                try:
                    dev = max(abs(gcurve_yield(prm, r["period"]) - r["value"])
                              for r in tabs["yearyields"].to_pylist() if r["period"] and r["value"] is not None)
                except (TypeError, ValueError, ZeroDivisionError, OverflowError):
                    dev = None
                if dev is None or dev > 0.01:
                    notes.append(f"{d}: yearyields vs formula deviation {dev}")
            for b, t in tabs.items():
                if t.num_rows:
                    acc[b].append(t)
        n = 0
        for b in ZCYC_BLOCKS:
            n += _write(lake_file(ctx.paths, self.name, f"block={b}", f"year={y}", name=f"{y:04d}-{m:02d}"),
                        concat(acc[b]), {"dataset": self.name, "key": task.key, "src": ZCYC_EOD, "notes": notes,
                                         "days_without_curve": no_curve})
        _note(ctx, task, notes)
        return n


@register
class ZcycIntraday(Dataset):
    name = "zcyc_intraday"
    lane = "iss"
    description = "G-curve parameters through the day (every recalculation) since 2019-11-15, by day"

    async def plan(self, ctx: Ctx, start: str | None = None, end: str | None = None, refresh_days: int = 0,
                   **_) -> list[Task]:
        lo = max(ZCYC_INTRA_FROM, _d(start)) if start else ZCYC_INTRA_FROM
        hi = _hi(end)
        _requeue(ctx, self.name, _refresh_days(today_msk(), refresh_days))
        return [self.task(d.isoformat(), BASE_ZCYC_INTRADAY + _newest_first(d), date=d.isoformat())
                for d in days(lo, hi)]

    async def _fetch(self, ctx: Ctx, d: dt.date) -> tuple[pa.Table, pa.Table]:
        doc = await get_retry_empty(ctx, "iss", ZCYC_INTRA, {"date": d.isoformat()}, "params")
        if "params" not in doc:
            raise IncompleteData(f"{ZCYC_INTRA} date={d}: no params block")
        edoc = await ctx.get("iss", ZCYC_EOD, {"date": d.isoformat(), "iss.only": "params"})
        if "params" not in edoc:
            raise IncompleteData(f"{ZCYC_EOD} date={d}: no params block")
        return block_table(doc, "params"), block_table(edoc, "params")

    @staticmethod
    def _issues(t: pa.Table, eod: pa.Table, d: dt.date | None = None) -> list[str]:
        out = []
        if d is not None:
            for name, x in (("intraday", t), ("eod", eod)):
                bad = _foreign_dates(x, "tradedate", d)
                if bad:
                    out.append(f"{name}: rows of other dates {bad[:3]}")
            t, eod = _only_date(t, "tradedate", d), _only_date(eod, "tradedate", d)
        if eod.num_rows and not t.num_rows:
            out.append("intraday empty while EOD params exist")
        elif t.num_rows and not eod.num_rows:
            out.append("intraday rows without EOD params")
        elif t.num_rows:
            last, e = t.slice(t.num_rows - 1).to_pylist()[0], eod.slice(eod.num_rows - 1).to_pylist()[0]
            same = last.get("tradetime") == e.get("tradetime") and all(
                last.get(k) is not None and e.get(k) is not None and math.isclose(last[k], e[k], rel_tol=1e-9,
                                                                                    abs_tol=1e-9)
                for k in G_COLS)
            if not same:
                out.append(f"last intraday row {last.get('tradetime')} != EOD params {e.get('tradetime')}")
        if t.num_rows and "tradetime" in t.column_names:
            tt = t.column("tradetime").to_pylist()
            if any(a is not None and b is not None and b < a for a, b in zip(tt, tt[1:])):
                out.append("tradetime not ascending")
        return out

    async def run(self, ctx: Ctx, task: Task) -> int:
        d = _d(task.p["date"])
        t, eod = await self._fetch(ctx, d)
        notes = self._issues(t, eod, d)
        if notes:                                      # transient truncation vs a stable property of the source
            # the whole day missing while the EOD curve exists (never seen on the 1 724 days of the real backfill)
            _gap(task, f"{ZCYC_INTRA} date={d}", ["intraday empty while EOD params exist"]
                 if _only_date(eod, "tradedate", d).num_rows and not _only_date(t, "tradedate", d).num_rows else [])
            t2, eod2 = await self._fetch(ctx, d)
            if _fingerprint(t2) != _fingerprint(t) or _fingerprint(eod2) != _fingerprint(eod):
                raise IncompleteData(f"zcyc intraday {d}: {notes}; second fetch differs")
            notes = [f"{x} (confirmed by a second fetch)" for x in notes]
            t = _only_date(t, "tradedate", d)
        n = _write(lake_file(ctx.paths, self.name, f"year={d.year}", name=d.isoformat()), t,
                   {"dataset": self.name, "key": task.key, "src": ZCYC_INTRA, "notes": notes})
        _note(ctx, task, notes)
        return n


# ── B6 accrued interest at month ends ──────────────────────────────────────────────────────────────────────────────
MEA_PATH = "/statistics/engines/stock/markets/bonds/monthendaccints"
MEA_BLOCK = "monthend_accints"


def _mea_index(doc: dict) -> dict[str, int]:
    return {str(r["tradedate"]): int(r["securities_count"] or 0) for r in rows(doc, f"{MEA_BLOCK}.index")}


@register
class MonthEndAccints(Dataset):
    name = "monthendaccints"
    lane = "iss"
    description = "accrued interest of every bond at month-end dates (monthend_accints.index), since 2007-09-30"

    async def plan(self, ctx: Ctx, dates: list[str] | None = None, **_) -> list[Task]:
        dates = _as_list(dates)
        idx = _mea_index(await ctx.get("iss", MEA_PATH))
        if not idx:
            raise RuntimeError(f"{MEA_PATH}: empty {MEA_BLOCK}.index")
        out = []
        for ds, cnt in idx.items():
            if dates and ds not in dates:
                continue
            out.append(self.task(ds, BASE_MONTHEND + _newest_first(_d(ds)), date=ds, count=cnt))
        absent = sorted(set(dates or []) - set(idx))
        if absent:              # a date outside the index answers 0 rows: planning it would only fake completeness
            ctx.extra.setdefault("plan_errors", []).append(f"monthendaccints: not in {MEA_BLOCK}.index {absent}")
        return out

    async def _fetch(self, ctx: Ctx, d: dt.date) -> tuple[pa.Table, int | None]:
        doc = await get_retry_empty(ctx, "iss", MEA_PATH, {"date": d.isoformat()}, MEA_BLOCK)
        if MEA_BLOCK not in doc:
            raise IncompleteData(f"{MEA_PATH} date={d}: no {MEA_BLOCK} block")
        return block_table(doc, MEA_BLOCK), _mea_index(doc).get(d.isoformat())

    async def run(self, ctx: Ctx, task: Task) -> int:
        d = _d(task.p["date"])
        t, cnt = await self._fetch(ctx, d)
        expected = cnt if cnt is not None else task.p.get("count")
        notes = []
        bad = _foreign_dates(t, "tradedate", d)
        if bad:
            notes.append(f"rows of other dates {bad[:3]}")
        if expected is not None and t.num_rows != expected:
            notes.append(f"rows {t.num_rows} != securities_count {expected}")
        if _dup_rows(t, ["secid"]):
            notes.append(f"{_dup_rows(t, ['secid'])} duplicate secids")
        if notes:
            # a stable shortfall of a few rows is a property of the source (18 of the 84 dates, 2009-10-31 ...
            # 2013-11-30, answer 4-17 rows fewer than securities_count on every read); an empty date is a gap
            _gap(task, f"{MEA_PATH} date={d}", [f"0 rows while securities_count {expected}"]
                 if expected and not t.num_rows else [])
            t2, _ = await self._fetch(ctx, d)
            if _fingerprint(t2) != _fingerprint(t):
                raise IncompleteData(f"{MEA_PATH} date={d}: {notes}; second fetch differs")
            notes = [f"{x} (confirmed by a second fetch)" for x in notes]
            t = _only_date(t, "tradedate", d)
        n = _write(lake_file(ctx.paths, self.name, f"year={d.year}", name=d.isoformat()), t,
                   {"dataset": self.name, "key": task.key, "src": MEA_PATH, "securities_count": expected,
                    "notes": notes})
        _note(ctx, task, notes)
        return n


# ── B3 yields and spreads by date ──────────────────────────────────────────────────────────────────────────────────
Y_PATH = "/history/engines/stock/markets/bonds/yields"
Y_BLOCK = "history_yields"
Y_PAGE = 100
Y_FROM = dt.date(2017, 12, 25)                     # values filled from here; earlier rows carry keys only
H_PATH = "/history/engines/stock/markets/bonds/securities"


@register
class BondYields(Dataset):
    name = "bond_yields"
    lane = "iss"
    description = "yields, durations, G/Z-spreads of every bond row by date since 2017-12-25, by day"

    async def plan(self, ctx: Ctx, start: str | None = None, end: str | None = None, refresh_days: int = 0,
                   **_) -> list[Task]:
        lo = _d(start) if start else Y_FROM
        hi = _hi(end)
        _requeue(ctx, self.name, _refresh_days(today_msk(), refresh_days))
        return [self.task(d.isoformat(), BASE_YIELDS + _newest_first(d), date=d.isoformat()) for d in days(lo, hi)]

    async def _total(self, ctx: Ctx, d: dt.date) -> int:
        doc = await ctx.get("iss", H_PATH, {"date": d.isoformat(), "limit": 1, "iss.only": "history.cursor"})
        cur = cursor(doc, "history")
        if not cur or cur.get("TOTAL") is None:
            raise IncompleteData(f"{H_PATH} date={d}: no history.cursor")
        return int(cur["TOTAL"])

    async def _fetch(self, ctx: Ctx, d: dt.date, total: int) -> pa.Table:
        """start= pages of 100 up to a short page (no cursor here), like base.pages_short, but bounded: that helper
        loops forever if the server ignores `start` (several ISS lists do) -- the worker would hang on the day and
        pile up rows. A page equal to the previous one, or far more rows than the history TOTAL, is IncompleteData."""
        tables, start, prev = [], 0, None
        cap = 2 * total + 20000       # generous (a day has <= ~3 500 rows): the count is compared with TOTAL later, and a
        #                               false TOTAL 0 with a full day of yields must reach that comparison
        while True:
            doc = await get_retry_empty(ctx, "iss", Y_PATH, {"date": d.isoformat(), "start": start}, Y_BLOCK)
            if Y_BLOCK not in doc:
                # empty body / damaged answer: not the end of the day (a page past the end still carries the empty
                # block: 2026-09-25 start=3500), so it must not end the paging silently with the rows read so far
                raise IncompleteData(f"{Y_PATH} date={d} start={start}: no {Y_BLOCK} block (history TOTAL {total})")
            t = block_table(doc, Y_BLOCK)
            tables.append(t)
            if t.num_rows < Y_PAGE:
                break
            fp = _fingerprint(t)
            if fp == prev:
                raise IncompleteData(f"{Y_PATH} date={d}: page start={start} repeats the previous page "
                                     f"(start ignored?)")
            prev = fp
            start += t.num_rows
            if start > cap:
                raise IncompleteData(f"{Y_PATH} date={d}: more than {cap} rows paged for history TOTAL {total}")
        return concat(tables)

    @staticmethod
    def _issues(t: pa.Table, total: int, d: dt.date | None = None) -> list[str]:
        out = []
        if d is not None:
            bad = _foreign_dates(t, "tradedate", d)
            if bad:
                out.append(f"rows of other dates {bad[:3]}")
        if t.num_rows != total:
            out.append(f"rows {t.num_rows} != history TOTAL {total}")
        dup = _dup_rows(t, ["secid", "boardid"])
        if dup:
            out.append(f"{dup} duplicate (secid, boardid)")
        return out

    async def run(self, ctx: Ctx, task: Task) -> int:
        d = _d(task.p["date"])
        path = lake_file(ctx.paths, self.name, f"year={d.year}", name=d.isoformat())
        total = await self._total(ctx, d)
        if total == 0:
            # weekend / holiday -- or a false empty cursor, which would close a trading day with no data. The first
            # yields page is the independent confirmation (1 request; weekend-session bond history has no yields:
            # 2026-09-20 history tradingsession=5 TOTAL 3 207, yields 0 rows for every session value).
            first = await get_retry_empty(ctx, "iss", Y_PATH, {"date": d.isoformat(), "start": 0}, Y_BLOCK)
            if not block_table(first, Y_BLOCK).num_rows:
                _write(path, pa.table({}), {})                        # a stale file of an earlier run goes away
                _note(ctx, task, [])
                return 0
        t = await self._fetch(ctx, d, total)
        notes = self._issues(t, total, d)
        if notes:
            # a whole trading day of yields missing while the history has rows (R-28): retried before it is accepted
            _gap(task, f"{Y_PATH} date={d}", [f"0 rows while history TOTAL {total}"] if total and not t.num_rows else [])
            total2 = await self._total(ctx, d)
            t2 = await self._fetch(ctx, d, total2)
            if total2 != total or _fingerprint(t2) != _fingerprint(t):
                raise IncompleteData(f"{Y_PATH} date={d}: {notes}; second fetch differs")
            notes = [f"{x} (confirmed by a second fetch)" for x in notes]
            t = _only_date(t, "tradedate", d)
        n = _write(path, t, {"dataset": self.name, "key": task.key, "src": Y_PATH, "history_total": total,
                             "notes": notes})
        _note(ctx, task, notes)
        return n
