"""Live test of moexdata/datasets/refdata.py on a scratch root (exit code 0 = pass).

    .venv/Scripts/python.exe moex_data/tests/test_refdata.py [--root <scratch root>]

Plans and runs a small sample of every refdata dataset against iss.moex.com (rate 2 req/s, ~100 requests):
  refdata (index, engine/futures, engine/money, changeover, splits, series, sessions, market_dates for 4 markets),
  ref_cards on a synthetic 10-secid listing (incl. a dead share, an index with '+', a FORTS contract and a
  non-existent secid), incremental add, a secid leaving the listing (card kept), a group change (card moved),
  flush-on-failure and a per-card HTML/404 (recorded, re-asked at the next plan),
  ref_emitters, ref_dividends (probe), ref_turnovers 2024-06-13..16 and ref_capitalization 2024-06-13..18, then
  extended back to 2024-06-11 (coverage `from`/`till` in the file metadata decides what a re-plan reopens),
  and a catalog build on the result (the catalog must find splits/changeover/series/dailytable/cards by columns).
Asserts row counts against known values / other sources, types, key uniqueness, date ranges, the refresh semantics
and per-task request counts. The scratch root is wiped first (lake, state, raw, catalog only).
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import shutil
import sqlite3
import sys
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

from moexdata.config import paths as get_paths
from moexdata.datasets import REGISTRY, Ctx
from moexdata.datasets.base import today_msk
from moexdata.datasets.refdata import CARD_GROUPS, _bucket, card_universe
from moexdata.http import Client, NotFound, TransientError
from moexdata.runner import run_lane
from moexdata.state import State, Task
from moexdata.store import read_meta

DEFAULT_ROOT = (r"<home>\AppData\Local\Temp"
                r"\agent_tests\refdata")
FAILS: list[str] = []


def check(cond, msg: str) -> None:
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def q(sql: str) -> list[tuple]:
    con = duckdb.connect()
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def rp(path: Path | str, hive: bool = False) -> str:
    return f"read_parquet('{Path(path).as_posix()}', hive_partitioning = {str(hive).lower()}, union_by_name = true)"


async def plan(root: Path, dataset: str, **opts) -> tuple[int, Ctx]:
    p = get_paths(root)
    st = State(p.state / "tasks.sqlite")
    async with Client("iss", rate=2) as c:
        ctx = Ctx(p, st, {"iss": c})
        tasks = await REGISTRY[dataset].plan(ctx, **opts)
        st.add(tasks)
    st.close()
    for e in ctx.extra.get("plan_errors", []):
        print("  plan note:", e)
    return len(tasks), ctx


def claimable(root: Path, datasets: list[str]) -> int:
    con = sqlite3.connect(root / "state" / "tasks.sqlite")
    try:
        return con.execute(f"SELECT count(*) FROM tasks WHERE status='pending' AND (not_before IS NULL OR not_before "
                           f"<= ?) AND dataset IN ({','.join('?' * len(datasets))})",
                           [dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), *datasets]).fetchone()[0]
    finally:
        con.close()


async def run(root: Path, datasets: list[str]) -> None:
    # the lane exits early (graceful reload) when any moexdata source file changes on disk -- the package may be
    # edited while the test runs -- so re-enter while claimable tasks of these datasets remain
    for _ in range(5):
        await run_lane("iss", rate=2, workers=2, datasets=datasets, root=str(root))
        if not claimable(root, datasets):
            break


def tasks(root: Path, dataset: str) -> list[tuple]:
    con = sqlite3.connect(root / "state" / "tasks.sqlite")
    try:
        return con.execute("SELECT key, status, rows, requests, error FROM tasks WHERE dataset=? ORDER BY key",
                           (dataset,)).fetchall()
    finally:
        con.close()


def all_done(root: Path, dataset: str) -> None:
    ts = tasks(root, dataset)
    bad = [t for t in ts if t[1] != "done"]
    check(ts and not bad, f"{dataset}: {len(ts)} tasks all done, requests {sum(t[3] or 0 for t in ts)}"
          + (f" -- not done: {[(t[0], t[1], (t[4] or '')[:200]) for t in bad]}" if bad else ""))


def write_listing(root: Path, rows: dict[tuple[str, str], list[tuple]]) -> None:
    """Synthetic lake/listing files (same layout/columns as the 'listing' dataset)."""
    for (e, m), recs in rows.items():
        f = root / "lake" / "listing" / f"engine={e}" / f"market={m}" / "listing.parquet"
        f.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(pa.table({
            "secid": [r[0] for r in recs], "shortname": [r[0] for r in recs], "name": [r[0] for r in recs],
            "boardid": [r[1] for r in recs], "decimals": pa.array([2] * len(recs), pa.int64()),
            "history_from": pa.array([r[2] for r in recs], pa.date32()),
            "history_till": pa.array([r[3] for r in recs], pa.date32())}), f)


class FlakyClient:
    """Wraps the real client: raises `exc` for requests whose path ends with one of `fail_on` (once each unless
    `always`), counts requests."""

    def __init__(self, inner: Client, fail_on: dict[str, Exception], always: bool = False):
        self.inner, self.fail_on, self.always, self.n = inner, dict(fail_on), always, 0

    async def get(self, path: str, params: dict | None = None):
        for tail, exc in list(self.fail_on.items()):
            if path.endswith("/" + tail):
                if not self.always:
                    del self.fail_on[tail]
                raise exc
        self.n += 1
        return await self.inner.get(path, params)


async def run_direct(root: Path, dataset: str, key: str, fail_on: dict, always: bool = False) -> tuple[int, int, str]:
    """Run one queued task in-process with a flaky client: (rows or -1, requests, error)."""
    p = get_paths(root)
    st = State(p.state / "tasks.sqlite")
    row = st.db.execute("SELECT params FROM tasks WHERE dataset=? AND key=?", (dataset, key)).fetchone()
    task = Task(dataset, key, "iss", 0, json.loads(row[0]))
    st.close()
    async with Client("iss", rate=2) as c:
        fc = FlakyClient(c, fail_on, always)
        ctx = Ctx(p, State(p.state / "tasks.sqlite"), {"iss": fc})
        try:
            n = await REGISTRY[dataset].run(ctx, task)
            err = ""
        except Exception as e:     # noqa: BLE001 -- the test inspects it
            n, err = -1, f"{type(e).__name__}: {e}"
        ctx.state.close()
    return n, fc.n, err


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=DEFAULT_ROOT)
    root = Path(ap.parse_args().root)
    assert "agent_tests" in root.as_posix() and not root.as_posix().lower().startswith("d:"), root
    for sub in ("lake", "state", "raw", "catalog"):
        shutil.rmtree(root / sub, ignore_errors=True)
    lake = root / "lake"
    today = today_msk()
    D = dt.date.fromisoformat

    # ── 1. refdata snapshots ────────────────────────────────────────────────────────────────────────────────────
    print("[refdata]")
    n, _ = asyncio.run(plan(root, "refdata",
                            items=["index", "engine/futures", "engine/money", "changeover", "splits", "series",
                                   "sessions", "market_dates"],
                            markets=["stock/shares", "stock/bonds", "futures/forts", "currency/selt"]))
    check(n == 9, f"refdata planned 9 tasks ({n})")
    asyncio.run(run(root, ["refdata"]))
    all_done(root, "refdata")
    for b in ("engines", "markets", "boards", "boardgroups", "durations", "securitytypes", "securitygroups",
              "securitycollections"):
        check((lake / f"ref_index_{b}" / f"index_{b}.parquet").exists(), f"ref_index_{b} written")
    (eng,), = q(f"SELECT count(*) FROM {rp(lake / 'ref_index_engines' / 'index_engines.parquet')}")
    (brd,), = q(f"SELECT count(*) FROM {rp(lake / 'ref_index_boards' / 'index_boards.parquet')}")
    check(eng >= 10 and brd >= 300, f"/iss/index: {eng} engines (>=10), {brd} boards (>=300)")
    (tt, dmin, dn, du), = q(f"SELECT (SELECT count(*) FROM {rp(lake / 'ref_timetable/engine=futures/timetable.parquet')}),"
                            f" min(date), count(*), count(DISTINCT date) "
                            f"FROM {rp(lake / 'ref_dailytable/engine=futures/dailytable.parquet')}")
    check(tt == 7 and dmin == D("2018-05-09") and dn >= 60 and dn == du,
          f"futures timetable 7 rows ({tt}); dailytable from 2018-05-09 ({dmin}), {dn} unique dates")
    (ss,), = q(f"SELECT count(*) FROM {rp(lake / 'ref_session_schedule/engine=futures/session_schedule.parquet')}")
    check(ss >= 1, f"futures session_schedule snapshot: {ss} rows")
    mon = [t for t in tasks(root, "refdata") if t[0] == "engine/money"]
    check(mon and mon[0][1] == "done", f"engine money: done without failing on its subscriber-only markets ({mon})")
    boards_f = [r[0] for r in q(f"SELECT DISTINCT boardid FROM {rp(lake / 'ref_boards/engine=futures/boards.parquet')}")]
    check("RFUD" in boards_f, f"futures boards contain RFUD ({len(boards_f)} boards)")
    (bg,), = q(f"SELECT count(*) FROM {rp(lake / 'ref_boardgroups/engine=futures/boardgroups.parquet')}")
    check(bg >= 2, f"futures boardgroups: {bg}")
    (cols,), = q(f"SELECT count(DISTINCT block) FROM {rp(lake / 'ref_columns/engine=futures/columns.parquet')}")
    check(cols >= 3, f"futures column dictionaries: {cols} blocks")
    (co, co_min, co_null), = q(f"SELECT count(*), min(action_date), count(*) FILTER (WHERE old_secid IS NULL) "
                               f"FROM {rp(lake / 'ref_changeover/changeover.parquet')}")
    check(co >= 600 and co_min == D("2003-07-10") and co_null == 0,
          f"changeover {co} rows (>=639 on 2026-09-26), from {co_min}")
    (sp, sp_min, sp_bad), = q(f"SELECT count(*), min(tradedate), count(*) FILTER (WHERE before <= 0 OR after <= 0) "
                              f"FROM {rp(lake / 'ref_splits/splits.parquet')}")
    check(sp >= 57 and sp_min == D("2018-12-12") and sp_bad == 0, f"splits {sp} rows (>=57), from {sp_min}")
    FS = lake / "ref_futures_series" / "futures_series.parquet"
    (sf, sfu, sfmin), = q(f"SELECT count(*), count(DISTINCT secid), min(start_date) FROM {rp(FS)}")
    check(sf >= 11120 and sfu == sf and sfmin == D("2001-09-07"),
          f"FORTS series {sf} rows (>=11120), secid unique ({sfu}), from {sfmin}")
    (so, sou), = q(f"SELECT count(*), count(DISTINCT name) "
                   f"FROM {rp(lake / 'ref_options_series/options_series.parquet')}")
    check(so >= 13463 and sou == so, f"options series {so} rows (>=13463), name unique ({sou})")
    ses = q(f"SELECT market, list(id ORDER BY id) FROM {rp(lake / 'ref_sessions/sessions.parquet')} "
            f"GROUP BY 1 ORDER BY 1")
    check(dict(ses).get("shares") == [0, 1, 2, 3, 5] and len(ses) == 2, f"sessions per stock market: {ses}")
    md = {f"{e}/{m}": (a, b) for e, m, a, b in q(f"SELECT engine, market, \"from\", till "
                                                 f"FROM {rp(lake / 'ref_market_dates/market_dates.parquet')}")}
    check(md.get("stock/shares", (None,))[0] == D("1997-03-24") and md.get("futures/forts", (None,))[0]
          == D("2001-09-07") and len(md) == 4 and all(b >= today - dt.timedelta(days=10) for _, b in md.values()),
          f"market dates: {md}")
    raws = list((root / "raw" / "iss" / "refdata").rglob("*.json.gz"))
    check(len(raws) == 9, f"dated raw copies: {len(raws)} files")
    check(not (lake / "refdata").exists(), "no shared 'refdata' lake directory (one directory per table)")
    # re-planning = refresh: the done task goes back to pending
    asyncio.run(plan(root, "refdata", items=["changeover"]))
    check([t[1] for t in tasks(root, "refdata") if t[0] == "changeover"] == ["pending"],
          "re-plan requeues a done snapshot (refresh semantics)")
    asyncio.run(run(root, ["refdata"]))
    all_done(root, "refdata")

    # ── 2. ref_cards on a synthetic listing ─────────────────────────────────────────────────────────────────────
    print("[ref_cards]")
    y = today - dt.timedelta(days=1)
    listing = {
        ("stock", "shares"): [("SBER", "TQBR", D("2013-03-25"), y), ("GAZP", "TQBR", D("2014-06-09"), y),
                              ("RU0009029540", "EQBR", D("1998-01-14"), D("2006-08-03"))],
        ("stock", "bonds"): [("SU26238RMFS4", "TQOB", D("2021-06-16"), y)],
        ("stock", "index"): [("IMOEX", "SNDX", D("1997-09-22"), y), ("RUCBICP3+", "RTSI", D("2010-12-30"),
                                                                        D("2023-05-31"))],
        ("currency", "selt"): [("USD000UTSTOM", "CETS", D("2003-04-15"), y)],
        ("futures", "forts"): [("SiZ6", "RFUD", D("2024-12-13"), y)],
        ("futures", "options"): [("Si80000BL6", "ROPD", D("2026-01-01"), y)],   # deferred group: not fetched
        ("stock", "ndm"): [("SBER", "PSEQ", D("2011-01-01"), y), ("ZZZNOTEXIST1", "PSEQ", D("2020-01-01"),
                                                                  D("2020-02-01"))],
    }
    write_listing(root, listing)
    # the FORTS series snapshot (written above) joins the universe: set it aside to keep this test small
    FS.rename(FS.with_suffix(".keep"))
    n, _ = asyncio.run(plan(root, "ref_cards"))
    asyncio.run(run(root, ["ref_cards"]))
    all_done(root, "ref_cards")
    CF, CD, CB = lake / "ref_cards_fetched", lake / "ref_cards_description", lake / "ref_cards_boards"
    fetched = {s: (g, c, nd, nb) for s, g, c, nd, nb in q(
        f"SELECT secid, grp, card_secid, n_description, n_boards FROM {rp(CF / '*/*.parquet', True)}")}
    expect = {"SBER": "shares", "GAZP": "shares", "RU0009029540": "shares", "SU26238RMFS4": "bonds",
              "IMOEX": "index", "RUCBICP3+": "index", "USD000UTSTOM": "selt", "SiZ6": "forts",
              "ZZZNOTEXIST1": "other"}
    check({s: v[0] for s, v in fetched.items()} == expect, f"every listed secid fetched once, in its group, "
                                                           f"options excluded ({len(fetched)} of {len(expect)})")
    buckets = {(g, _bucket(s, CARD_GROUPS[g][1])) for s, g in expect.items()}
    check(n == len(buckets), f"{n} bucket tasks planned (= distinct group buckets {len(buckets)})")
    reqs = sum(t[3] or 0 for t in tasks(root, "ref_cards"))
    check(reqs == len(expect), f"one request per card ({reqs})")
    check(fetched["ZZZNOTEXIST1"][2:] == (0, 0), "unknown secid recorded with 0 rows (not refetched)")
    check(all(v[2] > 5 and v[3] >= 1 for s, v in fetched.items() if s != "ZZZNOTEXIST1"), "cards non-empty")
    bad = q(f"SELECT secid, value FROM {rp(CD / '*/*.parquet', True)} "
            f"WHERE name = 'SECID' AND upper(value) <> upper(secid)")
    check(not bad, f"description SECID == requested secid ({bad[:3]})")
    (dup_d,), = q(f"SELECT count(*) - count(DISTINCT (secid, name)) FROM {rp(CD / '*/*.parquet', True)}")
    (dup_b,), = q(f"SELECT count(*) - count(DISTINCT (req_secid, boardid)) FROM {rp(CB / '*/*.parquet', True)}")
    check(dup_d == 0 and dup_b == 0, f"keys unique: description (secid,name) dups {dup_d}, boards dups {dup_b}")
    sber = q(f"SELECT history_from, is_primary, engine FROM {rp(CB / '*/*.parquet', True)} "
             f"WHERE req_secid = 'SBER' AND boardid = 'TQBR'")
    check(sber == [(D("2013-03-25"), 1, "stock")], f"SBER@TQBR board: {sber}")
    si = q(f"SELECT engine, market FROM {rp(CB / '*/*.parquet', True)} WHERE req_secid = 'SiZ6'")
    check(si and si[0] == ("futures", "forts"), f"SiZ6 card is a FORTS contract ({si})")
    typ = pq.read_schema(next(CB.rglob("*.parquet")))
    check(typ.field("history_from").type == pa.date32() and typ.field("is_traded").type == pa.int64(),
          "boards types: dates date32, flags int64")
    check(pq.read_schema(next(CF.rglob("*.parquet"))).field("fetched_at").type
          == pa.timestamp("ms", tz="UTC"), "fetched_at is timestamp[ms, UTC]")
    n2, _ = asyncio.run(plan(root, "ref_cards"))
    check(n2 == 0, f"re-plan with nothing new plans 0 tasks ({n2})")
    # incremental: a new secid -> only its bucket, one request, the other cards kept untouched
    before = dict(q(f"SELECT secid, fetched_at FROM {rp(CF / '*/*.parquet', True)}"))
    listing[("stock", "shares")].append(("LKOH", "TQBR", D("2013-03-25"), y))
    write_listing(root, listing)
    n3, _ = asyncio.run(plan(root, "ref_cards"))
    asyncio.run(run(root, ["ref_cards"]))
    after = dict(q(f"SELECT secid, fetched_at FROM {rp(CF / '*/*.parquet', True)}"))
    req = {t[0]: t[3] for t in tasks(root, "ref_cards")}
    check(n3 == 1 and req.get(f"shares/b{_bucket('LKOH', 32):03d}") == 1 and "LKOH" in after
          and all(after[s] == before[s] for s in before),
          f"new secid: 1 task ({n3}) with 1 request, LKOH added, old cards untouched")
    # a secid leaves the listing -> its card is KEPT (an incomplete listing file must not delete cards), no task
    listing[("stock", "shares")] = [r for r in listing[("stock", "shares")] if r[0] != "GAZP"]
    write_listing(root, listing)
    n4, _ = asyncio.run(plan(root, "ref_cards"))
    kept = q(f"SELECT count(*) FROM {rp(CD / '*/*.parquet', True)} WHERE secid = 'GAZP'")[0][0]
    check(n4 == 0 and kept > 5, f"secid gone from the listing: card kept, no task (tasks {n4}, GAZP rows {kept})")
    # a secid changes group (ndm-only 'other' -> also listed on shares): fetched in its new group, dropped from the old
    listing[("stock", "shares")].append(("ZZZNOTEXIST1", "TQBR", D("2020-01-01"), D("2020-02-01")))
    write_listing(root, listing)
    n5, _ = asyncio.run(plan(root, "ref_cards"))
    asyncio.run(run(root, ["ref_cards"]))
    grp = q(f"SELECT grp FROM {rp(CF / '*/*.parquet', True)} WHERE secid = 'ZZZNOTEXIST1'")
    req = {t[0]: t[3] for t in tasks(root, "ref_cards")}
    b_new, b_old = f"shares/b{_bucket('ZZZNOTEXIST1', 32):03d}", f"other/b{_bucket('ZZZNOTEXIST1', 48):03d}"
    check(n5 == 2 and grp == [("shares",)] and req.get(b_new) == 1 and req.get(b_old) == 0
          and not (CF / "grp=other" / f"b{_bucket('ZZZNOTEXIST1', 48):03d}.parquet").exists(),
          f"group change: 2 tasks ({n5}), card moved other -> shares with 1 request ({grp}, {req.get(b_new)}), "
          f"the emptied 'other' bucket file removed")
    all_done(root, "ref_cards")

    # flush on failure + per-card permanent error: two new shares in one bucket
    uni_before = set(card_universe(get_paths(root)))
    b_sber = _bucket("SBER", 32)
    extra = [s for s in ("MTSS", "MGNT", "NLMK", "ROSN", "TATN", "PLZL", "CHMF", "ALRS", "MOEX", "AFLT", "VTBR",
                         "NVTK", "YDEX", "OZON", "PHOR", "SNGS", "IRAO", "HYDR", "RUAL", "PIKK", "MAGN", "TRNFP",
                         "SBERP", "SNGSP", "TATNP", "FEES", "UPRO", "MTLR", "SMLT", "POSI", "SELG", "FLOT", "BSPB",
                         "CBOM", "ENPG", "RTKM", "AFKS", "LSRG", "MSNG", "MVID", "VKCO", "LENT", "ASTR", "SOFL")
             if _bucket(s, 32) == b_sber][:2]              # SBER's bucket (6 of 32): NLMK, CBOM
    if len(extra) < 2:
        check(False, f"need two extra secids in SBER's bucket {b_sber}, found {extra}")
    else:
        s1, s2 = extra
        listing[("stock", "shares")] += [(s1, "TQBR", D("2013-03-25"), y), (s2, "TQBR", D("2013-03-25"), y)]
        write_listing(root, listing)
        asyncio.run(plan(root, "ref_cards"))
        key = f"shares/b{b_sber:03d}"
        todo = sorted([s1, s2])                       # the run fetches in sorted order
        BF = CF / f"grp=shares/b{b_sber:03d}.parquet"
        n5, r5, e5 = asyncio.run(run_direct(root, "ref_cards", key,
                                            {todo[1]: TransientError("simulated network failure")}))
        got = {s for (s,) in q(f"SELECT secid FROM {rp(BF)}")}
        check(n5 == -1 and "simulated" in e5 and r5 == 1 and todo[0] in got and todo[1] not in got
              and "SBER" in got, f"failure mid-bucket: first card flushed ({todo[0]}), SBER kept, error raised")
        n6, r6, e6 = asyncio.run(run_direct(root, "ref_cards", key, {todo[1]: NotFound("simulated 404")}))
        row = q(f"SELECT n_description, n_boards, error FROM {rp(BF)} WHERE secid = '{todo[1]}'")
        (in_file,), = q(f"SELECT count(*) FROM {rp(BF)}")
        check(n6 == in_file and r6 == 0 and not e6 and row and row[0][:2] == (0, 0) and "simulated 404" in row[0][2],
              f"retry fetches only the rest; a per-card HTML/404 is recorded, task succeeds ({n6}, {row})")
        # the recorded error is not final: the next plan re-asks exactly that card (1 request) and clears the error
        n7, _ = asyncio.run(plan(root, "ref_cards"))
        asyncio.run(run(root, ["ref_cards"]))
        row = q(f"SELECT n_description, error FROM {rp(BF)} WHERE secid = '{todo[1]}'")
        r7 = {t[0]: t[3] for t in tasks(root, "ref_cards")}.get(key)
        check(n7 == 1 and r7 == 1 and row and row[0][0] > 5 and row[0][1] is None,
              f"error card re-asked at the next plan: {n7} task, {r7} request, now {row}")
        listing[("stock", "shares")] = [r for r in listing[("stock", "shares")] if r[0] not in extra]
        write_listing(root, listing)
        asyncio.run(plan(root, "ref_cards"))
        asyncio.run(run(root, ["ref_cards"]))
        check(set(card_universe(get_paths(root))) == uni_before, "extra secids removed again")
    FS.with_suffix(".keep").rename(FS)

    # ── 3. ref_emitters ─────────────────────────────────────────────────────────────────────────────────────────
    print("[ref_emitters]")
    ids = sorted(int(v) for (v,) in q(f"SELECT DISTINCT value FROM {rp(CD / '*/*.parquet', True)} "
                                      f"WHERE name = 'EMITTER_ID'"))
    n, _ = asyncio.run(plan(root, "ref_emitters"))
    asyncio.run(run(root, ["ref_emitters"]))
    all_done(root, "ref_emitters")
    em = q(f"SELECT emitter_id, found, inn, title FROM {rp(lake / 'ref_emitters' / '*.parquet')} ORDER BY 1")
    check([r[0] for r in em] == ids and len(set(r[0] for r in em)) == len(em),
          f"one row per emitter id {ids} ({[r[0] for r in em]})")
    check(all(r[1] and r[2] and r[3] for r in em), f"emitters found with INN and title ({[r[2] for r in em]})")
    n2, _ = asyncio.run(plan(root, "ref_emitters"))
    check(n2 == 0, f"emitters re-plan: nothing new ({n2})")

    # ── 4. ref_dividends (probe only) ───────────────────────────────────────────────────────────────────────────
    print("[ref_dividends]")
    n, ctx = asyncio.run(plan(root, "ref_dividends"))
    notes = ctx.extra.get("plan_errors", [])
    check(n == 0 and notes and "no 'dividends' block" in notes[0] and ctx.requests == 1,
          f"dividends endpoint broken -> 0 tasks, 1 probe request ({n}, {ctx.requests})")

    # ── 5. ref_turnovers ────────────────────────────────────────────────────────────────────────────────────────
    print("[ref_turnovers]")
    n, _ = asyncio.run(plan(root, "ref_turnovers", start="2024-06-13", end="2024-06-16"))
    check(n == 1, f"1 month task ({n})")
    asyncio.run(run(root, ["ref_turnovers"]))
    all_done(root, "ref_turnovers")
    T = rp(lake / "ref_turnovers" / "*" / "*.parquet", True)
    dates = [r[0] for r in q(f"SELECT DISTINCT tradedate FROM {T} ORDER BY 1")]
    check(dates == [D("2024-06-13"), D("2024-06-14")], f"trading dates only (weekend skipped): {dates}")
    (dups,), = q(f"SELECT count(*) - count(DISTINCT (tradedate, level, coalesce(engine, ''), name)) FROM {T}")
    check(dups == 0, f"key (tradedate, level, engine, name) unique ({dups} dups)")
    known = dict(((e, m), v) for e, m, v in q(f"SELECT engine, name, numtrades FROM {T} WHERE level = 'engine' "
                                               f"AND tradedate = DATE '2024-06-14'"))
    check(known.get(("stock", "shares")) == 3572059 and known.get(("futures", "options")) == 15369
          and known.get(("stock", "bonds")) == 180283,
          "2024-06-14 NUMTRADES shares 3 572 059, bonds 180 283, options 15 369 (docs/research/algopack.md §5)")
    mism = q(f"""SELECT x.tradedate, x.name, x.numtrades, e.numtrades FROM {T} x JOIN {T} e
                 ON e.level = 'engine' AND e.engine = x.name AND e.name = 'TOTALS' AND e.tradedate = x.tradedate
                 WHERE x.level = 'exchange' AND x.numtrades IS DISTINCT FROM e.numtrades""")
    check(not mism, f"engine TOTALS == exchange row per engine ({mism[:3]})")
    (eng_n,), = q(f"SELECT count(DISTINCT engine) FROM {T} WHERE level = 'engine'")
    check(eng_n >= 4, f"engine-level rows for {eng_n} active engines (stock, currency, futures, agro, otc)")
    sch = pq.read_schema(next((lake / "ref_turnovers").rglob("*.parquet")))
    check(sch.field("tradedate").type == pa.date32() and sch.field("numtrades").type == pa.int64()
          and sch.field("updatetime").type == pa.timestamp("ms"), "turnovers types")
    tm = read_meta(next((lake / "ref_turnovers").rglob("*.parquet")))
    check((tm.get("from"), tm.get("till"), tm.get("gaps"), tm.get("kept")) == ("2024-06-13", "2024-06-16", [], 0),
          f"turnovers file covers 2024-06-13..16 (from/till metadata), no gaps, nothing kept: {tm.get('from')}.."
          f"{tm.get('till')}")

    # ── 6. ref_capitalization ───────────────────────────────────────────────────────────────────────────────────
    print("[ref_capitalization]")
    n, _ = asyncio.run(plan(root, "ref_capitalization", start="2024-06-13", end="2024-06-17"))
    asyncio.run(run(root, ["ref_capitalization"]))
    all_done(root, "ref_capitalization")
    cap = q(f"SELECT tradedate, capitalization FROM {rp(lake / 'ref_capitalization' / '*' / '*.parquet', True)} "
            f"ORDER BY 1")
    check([r[0] for r in cap] == [D("2024-06-13"), D("2024-06-14"), D("2024-06-17")],
          f"capitalization on trading days only: {[r[0] for r in cap]}")
    check(any(r[0] == D("2024-06-14") and abs(r[1] - 58898942916244.98) < 1e3 for r in cap),
          "2024-06-14 capitalization 58.9 trn RUB (probe value)")
    reqs = sum(t[3] or 0 for t in tasks(root, "ref_capitalization"))
    check(reqs == 5, f"one request per calendar day ({reqs})")
    # coverage-based refresh: a covered month stays done; a longer range reopens it; recent=N forces it
    asyncio.run(plan(root, "ref_capitalization", start="2024-06-13", end="2024-06-17"))
    check([t[1] for t in tasks(root, "ref_capitalization")] == ["done"], "re-plan of a covered month: stays done")
    asyncio.run(plan(root, "ref_capitalization", start="2024-06-13", end="2024-06-18"))
    check([t[1] for t in tasks(root, "ref_capitalization")] == ["pending"], "file till < new end: month requeued")
    asyncio.run(run(root, ["ref_capitalization"]))
    cap2 = q(f"SELECT max(tradedate), count(*) FROM {rp(lake / 'ref_capitalization' / '*' / '*.parquet', True)}")
    cm = read_meta(next((lake / "ref_capitalization").rglob("*.parquet")))
    check(cap2 == [(D("2024-06-18"), 4)] and (cm.get("from"), cm.get("till")) == ("2024-06-13", "2024-06-18"),
          f"extended month: {cap2}, covers {cm.get('from')}..{cm.get('till')}")
    # a later start inside the covered range does not reopen the month; an earlier start does (from > needed start)
    asyncio.run(plan(root, "ref_capitalization", start="2024-06-14", end="2024-06-18"))
    s_in = [t[1] for t in tasks(root, "ref_capitalization")]
    asyncio.run(plan(root, "ref_capitalization", start="2024-06-11", end="2024-06-18"))
    s_out = [t[1] for t in tasks(root, "ref_capitalization")]
    check(s_in == ["done"] and s_out == ["pending"], f"start inside the coverage: {s_in}; start before it: {s_out}")
    asyncio.run(run(root, ["ref_capitalization"]))
    cm = read_meta(next((lake / "ref_capitalization").rglob("*.parquet")))
    cap3 = q(f"SELECT min(tradedate), count(*) FROM {rp(lake / 'ref_capitalization' / '*' / '*.parquet', True)}")
    check(cap3 == [(D("2024-06-11"), 5)] and (cm.get("from"), cm.get("till")) == ("2024-06-11", "2024-06-18"),
          f"month extended backwards to 2024-06-11 ({cap3}: 11, 13, 14, 17, 18 -- 12 is a holiday), covers "
          f"{cm.get('from')}..{cm.get('till')}")
    asyncio.run(plan(root, "ref_capitalization", start="2024-06-13", end="2024-06-18", recent=1))
    check([t[1] for t in tasks(root, "ref_capitalization")] == ["pending"], "recent=1 forces the newest month")

    # ── 7. catalog on top of the refdata lake ───────────────────────────────────────────────────────────────────
    print("[catalog]")
    try:
        from moexdata import catalog
        res = catalog.build(str(root))
        roles = res["roles"]
        want = {"splits": "ref_splits", "changeover": "ref_changeover", "futures_series": "ref_futures_series",
                "dailytable": "ref_dailytable", "cards_boards": "ref_cards_boards",
                "cards_description": "ref_cards_description"}
        check(all(roles.get(k) == v for k, v in want.items()), f"catalog roles found by columns: "
              f"{ {k: roles.get(k) for k in want} }")
        con = catalog.connect(str(root))
        try:
            (se,), = con.execute("SELECT count(*) FROM split_events").fetchall()
            (tl,), = con.execute("SELECT count(*) FROM ticker_links WHERE kind = 'changeover'").fetchall()
            im = con.execute("SELECT secid, isin, emitter_id FROM instrument_master WHERE secid = 'SBER' "
                             "AND boardid = 'TQBR'").fetchall()
            views = {r[0] for r in con.execute("SELECT view_name FROM duckdb_views()").fetchall()}
            cdt = (con.execute("SELECT count(*) FROM calendar_dailytable WHERE engine = 'futures'").fetchone()[0]
                   if "calendar_dailytable" in views else "n/a (needs history)")
        finally:
            con.close()
        # the catalog drops the self-links of the source (old_secid = new_secid, e.g. TGKE -> TGKE: 10 rows)
        (co_links,), = q(f"SELECT count(DISTINCT (old_secid, new_secid, action_date)) "
                         f"FROM {rp(lake / 'ref_changeover/changeover.parquet')} WHERE old_secid <> new_secid")
        check(se == sp and tl == co_links, f"catalog split_events {se} = ref_splits {sp}; changeover links {tl} = "
                                           f"{co_links} (ref_changeover {co} rows minus self-links)")
        check(im and im[0][1] == "RU0009029540" and im[0][2], f"instrument_master gets card attributes: {im}")
        errs = [x for x in res["problems"] if any(k in x for k in ("split", "ticker", "instrument", "calendar"))]
        check(not errs, f"no catalog errors in objects built on refdata ({errs[:3]}); dailytable view rows {cdt}")
    except Exception as e:   # noqa: BLE001
        check(False, f"catalog build on the refdata lake failed: {type(e).__name__}: {e}")

    # ── summary ─────────────────────────────────────────────────────────────────────────────────────────────────
    con = sqlite3.connect(root / "state" / "tasks.sqlite")
    total = con.execute("SELECT dataset, sum(requests) FROM tasks GROUP BY 1").fetchall()
    con.close()
    print("requests by dataset (last run of each task):", total)
    print("FAILED:" if FAILS else "PASSED", *FAILS, sep="\n  ")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
