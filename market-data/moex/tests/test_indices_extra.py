"""Extra live checks of moexdata.datasets.indices (extra checks): other months, instruments and edge cases than
test_indices.py. Plain script: exit code 0 = pass. About 130 requests (A-F) + about 100 (G-L) + about 40 (M-Q) to
iss.moex.com at 2 req/s.

    python moex_data/tests/test_indices_extra.py [--reuse] [--only=M,N,P,Q]
    root: MOEX_TEST_ROOT_EXTRA or the scratch dir below; --reuse keeps part A's lake/state of a previous run;
    --only runs just the listed parts of G-Q (self-contained; A-F are skipped)

A  index_daily closed months: first month of history (1995-09 total+main), a working-Saturday month (2018-04),
   RGBI's first composition month (2016-12), the first evening archive (2021-03), the first weekend archive (2025-06),
   state/index 2012-03 (subscriber-only zip -> API). Schema stable over the years, reference-secid check, sessions.
B  idempotent re-run of a closed month -> identical table and metadata.
C  pagination boundary: one full day of the total session through _api_days == cursor TOTAL (6 pages).
D  index_weights: IMOEX 2018-04 snapshot dates == IMOEX dates in index_daily; RGBI 2016-12 starts at its first snapshot.
E  index_calcbase: a former member (EESR, left IMOEX 2008-04-29), multi-page year; a year outside membership -> 0 rows.
F  index_weights_monthly: a dead non-core index in its last year stops at its last snapshot.
Second review pass:
G  an OLD archive that lost a trading day mid-month (simulated from the real 1995-09 zip): the last-date probes do not
   see it, the reference-secid dates do; the whole month comes from the API and equals the complete archive.
I  API by date of the sessions main / morning / evening (current-month path) == the final July 2026 archive, key by key.
J  index_weights IMOEX 2015-01: the walk starts on a holiday, snapshot dates == IMOEX dates of index_daily; re-run of
   the closed month through the reuse path (last snapshot only) -> identical table.
L  index_calcbase of an early IMOEX member (joined and left in the same year <= 2004): rows == TOTAL, dates inside the
   membership, schema == the 2026 schema; re-run of the closed year -> identical table.
K  default plans of all six datasets (not queued): request cost, unique keys, priorities inside the phase band, newest
   first; scalar -o values.
Third review pass:
M  (offline, API stubbed, 0 requests) re-runs of open periods never drop stored rows: an empty/short answer on a re-run
   of index_weights, index_weights_monthly, index_calcbase and the current month of index_daily keeps the stored rows
   (API rows win for the keys they return); index_weights finds a snapshot missing before the last stored one through
   PREV_DATE and walks the month again; the merged file equals a fresh one (sorted rows).
N  index_daily around the 2022 market closure and the session pauses: total 2022-03 (closure 02-28..03-23), evening
   2022-02 (last month before the evening pause), morning 2025-01 (first month after the morning pause): final
   archives, per-day rows == API TOTAL on closure / reopening days, session codes, schema.
P  an OLD weekend-session archive that lost its last weekend (simulated from the real 2026-06 zip): the last-date probes
   are blind on a weekend session (the last weekday has no rows), the reference secid finds the lost days.
Q  index_weights_monthly of an index whose history starts mid-month (RUCBCPNS, 2020-12-02) and of its first full year:
   first snapshot of every month (checked independently through PREV_DATE), idempotent re-run of the closed year.
"""
from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import os
import sys
import time
import zipfile
from collections import Counter
from contextlib import contextmanager
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc

ROOT = Path(os.environ.get("MOEX_TEST_ROOT_EXTRA") or r"<home>\AppData\Local\Temp"
            r"\agent_tests\review-indices\root")
assert not str(ROOT.resolve()).lower().startswith("d:\\moex_data"), "never test on the real root D:\\moex_data"
os.environ["MOEX_TEST_ROOT"] = str(ROOT)          # test_indices.T() works on this root
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import test_indices as ti  # noqa: E402
from moexdata.blocks import block_table, cursor  # noqa: E402
from moexdata.config import paths as get_paths  # noqa: E402
from moexdata.datasets import REGISTRY, Ctx  # noqa: E402
from moexdata.datasets import indices as ix  # noqa: E402
from moexdata.http import Client  # noqa: E402
from moexdata.runner import setup_logging  # noqa: E402
from moexdata.state import State, Task  # noqa: E402
from moexdata.store import write_parquet  # noqa: E402

check, read, keys = ti.check, ti.read, ti.keys
D = dt.date
KD = ["boardid", "secid", "tradedate", "tradingsession"]
CANON = {"boardid": "string", "secid": "string", "tradedate": "date32[day]", "shortname": "string", "name": "string",
         "close": "double", "open": "double", "high": "double", "low": "double", "value": "double",
         "duration": "int64", "yield": "double", "decimals": "int64", "capitalization": "double",
         "currencyid": "string", "divisor": "double", "tradingsession": "string", "volume": "double",
         "trade_session_date": "date32[day]", "recalc_date": "date32[day]"}
CANON_CB = {"indexid": "string", "tradedate": "date32[day]", "ticker": "string", "shortnames": "string",
            "secids": "string", "waprice": "double", "issue_size_total": "double", "cap_total": "double",
            "ff_factor": "double", "w_factor": "double", "issue_size_index": "double", "cap_index": "double",
            "weight": "double", "value": "double", "num_trades": "int64", "volatility": "double", "factora": "double",
            "factorb": "double", "influence": "double", "determinat": "double", "tradingsession": "int64"}


def daily_file(lake, e, s, y, m):
    return lake / "index_daily" / f"engine={e}" / "market=index" / f"session={s}" / f"year={y}" / f"{y:04d}-{m:02d}.parquet"


class T2(ti.T):
    """--reuse: keep the scratch lake/state of a previous run (part A is not fetched again)."""

    def __init__(self, wipe: bool):
        if wipe:
            super().__init__()
            return
        self.p = get_paths(ROOT)
        setup_logging(self.p.logs / "test.log")
        self.requests, self.cpu = 0, []


async def part_af(t: T2, reuse: bool) -> None:
    lake = t.p.lake

    # ── A: index_daily, closed months of different eras / sessions ─────────────────────────────────────────────────
    print("\n== A index_daily closed months")
    if not reuse:
        await t.plan("index_daily", engines=["stock"], sessions=["total", "main"], months=["1995-09"])
        await t.plan("index_daily", engines=["stock"], sessions=["total"], months=["2018-04", "2016-12"])
        await t.plan("index_daily", engines=["stock"], sessions=["evening"], months=["2021-03"])
        await t.plan("index_daily", engines=["stock"], sessions=["weekend"], months=["2025-06"])
        st_tasks = await t.plan("index_daily", engines=["state"], months=["2012-03"])
        check(len(st_tasks) == 1 and st_tasks[0].priority >= 7e9,
              f"state/index task in phase 7 ({st_tasks[0].priority:.0f})")
        await t.run(["index_daily"])
    check(t.statuses("index_daily") == {"done": 7}, f"index_daily done: {t.statuses('index_daily')}")

    cases = [("total", 1995, 9, "3"), ("main", 1995, 9, "1"), ("total", 2018, 4, "3"), ("total", 2016, 12, "3"),
             ("evening", 2021, 3, "2"), ("weekend", 2025, 6, "5")]
    tabs = {}
    for s, y, m, code in cases:
        f = daily_file(lake, "stock", s, y, m)
        if not f.exists():
            check(False, f"{s} {y}-{m:02d}: file written")
        tb, md = read(f)
        tabs[(s, y, m)] = tb
        rc = md.get("ref_check") or {}
        print(f"  {s} {y}-{m:02d}: rows {tb.num_rows}, mode {md['mode']}, check {md['check']}, api_check "
              f"{md.get('api_check')}, ref {rc}, problems {md.get('problems')}")
        check(md["mode"] == "archive" and md["check"] == "probes", f"{s} {y}-{m:02d}: final archive, probes")
        check(rc.get("missing") == [] and rc.get("api_dates", -1) == rc.get("archive_dates"),
              f"{s} {y}-{m:02d}: reference {rc.get('secid')} dates archive == API ({rc.get('api_dates')})")
        check(len(set(keys(tb, KD))) == tb.num_rows, f"{s} {y}-{m:02d}: unique keys")
        lo, hi = D(y, m, 1), ix._month_end(y, m)
        check(all(lo <= d <= hi for d in tb.column("tradedate").to_pylist()), f"{s} {y}-{m:02d}: dates in month")
        check(set(tb.column("tradingsession").to_pylist()) == {code}, f"{s} {y}-{m:02d}: tradingsession {code}")
        sch = {x.name: str(x.type) for x in tb.schema}
        check(sch == CANON, f"{s} {y}-{m:02d}: schema == 2026 schema (20 columns, same types)"
              + ("" if sch == CANON else f" diff {set(sch.items()) ^ set(CANON.items())}"))

    t95 = tabs[("total", 1995, 9)]
    check(ix._ref_secid(t95) == "RTSI" and t95.num_rows == 84 and len(set(t95.column("tradedate").to_pylist())) == 21,
          f"1995-09 (first month of history): 84 rows, 21 dates, reference RTSI ({t95.num_rows})")
    tw = tabs[("weekend", 2025, 6)]
    check(all(d.weekday() >= 5 for d in tw.column("tradedate").to_pylist()), "2025-06 weekend: Sat/Sun only")
    check(all(b is not None and b > a for a, b in zip(tw.column("tradedate").to_pylist(),
                                                     tw.column("trade_session_date").to_pylist())),
          "2025-06 weekend: trade_session_date after tradedate")
    te = tabs[("evening", 2021, 3)]
    check(all(d.weekday() < 5 for d in te.column("tradedate").to_pylist()), "2021-03 evening: weekdays only")
    t18 = tabs[("total", 2018, 4)]
    imoex18 = sorted({d for sid, d in zip(t18.column("secid").to_pylist(), t18.column("tradedate").to_pylist())
                      if sid == "IMOEX"})
    print(f"  IMOEX 2018-04: {len(imoex18)} dates, Saturday 2018-04-28 {'present' if D(2018, 4, 28) in imoex18 else 'absent'}")

    fs = daily_file(lake, "state", "total", 2012, 3)
    ts_, ms_ = read(fs)
    print(f"  state 2012-03: rows {ts_.num_rows}, mode {ms_['mode']}, archive_error {ms_.get('archive_error')}, "
          f"cols {ts_.column_names}")
    check(ms_["mode"] == "api" and "AccessDenied" in (ms_.get("archive_error") or ""),
          "state/index: subscriber-only zip (HTML) -> month from the API")
    check("trend" in ts_.column_names and "tradingsession" not in ts_.column_names, "state/index schema has trend")
    check(len(set(keys(ts_, ["boardid", "secid", "tradedate"]))) == ts_.num_rows and ts_.num_rows > 0,
          f"state/index: unique keys, {ts_.num_rows} rows")
    check(all(D(2012, 3, 1) <= d <= D(2012, 3, 31) for d in ts_.column("tradedate").to_pylist()), "state dates in month")
    # independent: the per-security history of RGBI on state/index (GNDX board ends 2012-03-02)
    doc = await ti.iss_get("/history/engines/state/markets/index/securities/RGBI", {"from": "2012-03-01",
                                                                                    "till": "2012-03-31"})
    t.requests += 1
    api_rgbi = sorted(block_table(doc, "history").column("tradedate").to_pylist())
    got_rgbi = sorted(d for sid, d in zip(ts_.column("secid").to_pylist(), ts_.column("tradedate").to_pylist())
                      if sid == "RGBI")
    check(api_rgbi == got_rgbi and api_rgbi, f"state/index RGBI dates == per-security API {[str(d) for d in api_rgbi]}")

    # ── B: idempotent re-run ────────────────────────────────────────────────────────────────────────────────────
    print("\n== B idempotent re-run")
    f95 = daily_file(lake, "stock", "total", 1995, 9)
    a_t, a_m = read(f95)
    st = State(t.p.state / "tasks.sqlite")
    st.requeue("index_daily", ["stock/index/total/1995-09"])
    st.close()
    await t.run(["index_daily"])
    b_t, b_m = read(f95)
    strip = lambda md: {k: v for k, v in md.items() if k != "fetched_at"}  # noqa: E731
    check(b_t.equals(a_t) and strip(b_m) == strip(a_m) and b_t.schema.equals(a_t.schema),
          "1995-09 re-run: identical table, schema and metadata (only fetched_at differs)")

    # ── C: pagination boundary on the API by date ───────────────────────────────────────────────────────────────
    print("\n== C pagination")
    st, c = State(t.p.state / "tasks.sqlite"), Client("iss", rate=2)
    ctx = Ctx(t.p, st, {"iss": c})
    try:
        day = D(2026, 9, 25)
        tb = await ix._api_days(ctx, "stock", "index", "total", [day])
        doc = await ctx.get("iss", "/history/engines/stock/markets/index/securities", {"date": day.isoformat(),
                                                                                       "limit": 1})
        total = cursor(doc, "history")["TOTAL"]
        print(f"  {day}: {tb.num_rows} rows, TOTAL {total}, {ctx.requests} requests")
        check(tb.num_rows == total and total > 500 and len(set(keys(tb, KD))) == tb.num_rows,
              f"{day}: {tb.num_rows} rows over {-(-total // 100)} pages == TOTAL, unique keys")
        # E: a year outside the membership of a former member -> columns, 0 rows, no file
        n0 = await REGISTRY["index_calcbase"].run(ctx, Task("index_calcbase", "IMOEX/EESR/2009", "iss", 0,
                                                            {"indexid": "IMOEX", "ticker": "EESR", "year": 2009}))
        check(n0 == 0 and not (lake / "index_calcbase/idx=IMOEX/member=EESR/2009.parquet").exists(),
              "calc base of EESR in 2009 (after it left IMOEX): 0 rows, no file")
        # F helper: the analytics list
        lst = await ix._analytics_list(ctx)
    finally:
        t.requests += ctx.requests
        await c.aclose()
        st.close()

    # ── D: index_weights ────────────────────────────────────────────────────────────────────────────────────────
    print("\n== D index_weights")
    await t.plan("index_weights", indices=["IMOEX"], months=["2018-04"])
    await t.plan("index_weights", indices=["RGBI"], months=["2016-12"])
    await t.run(["index_weights"])
    w18, mw18 = read(lake / "index_weights/idx=IMOEX/year=2018/2018-04.parquet")
    wd18 = sorted(set(w18.column("tradedate").to_pylist()))
    check(wd18 == imoex18, f"IMOEX 2018-04 snapshot dates ({len(wd18)}) == IMOEX dates in index_daily ({len(imoex18)})")
    check(99.0 <= mw18["weight_sum_min"] and mw18["weight_sum_max"] <= 101.0, f"IMOEX 2018-04 weights {mw18}")
    wr, mwr = read(lake / "index_weights/idx=RGBI/year=2016/2016-12.parquet")
    wdr = sorted(set(wr.column("tradedate").to_pylist()))
    t16 = tabs[("total", 2016, 12)]
    rgbi16 = sorted({d for sid, d in zip(t16.column("secid").to_pylist(), t16.column("tradedate").to_pylist())
                     if sid == "RGBI" and d >= D(2016, 12, 13)})
    print(f"  RGBI 2016-12 snapshots {[d.isoformat() for d in wdr]}")
    check(wdr and wdr[0] == D(2016, 12, 13), "RGBI composition starts at its first snapshot 2016-12-13")
    check(wdr == rgbi16, f"RGBI 2016-12 snapshot dates ({len(wdr)}) == RGBI dates in index_daily from 12-13 "
                         f"({len(rgbi16)})")
    check(len(set(keys(wr, ["tradedate", "ticker", "tradingsession"]))) == wr.num_rows, "RGBI unique keys")

    # ── E: index_calcbase, former member, several pages ─────────────────────────────────────────────────────────
    print("\n== E index_calcbase")
    await t.plan("index_calcbase", indices=["IMOEX"], tickers=["EESR"], years=[2008])
    await t.run(["index_calcbase"])
    cb, mcb = read(lake / "index_calcbase/idx=IMOEX/member=EESR/2008.parquet")
    doc = await ti.iss_get(f"{ix.AN}/IMOEX/tickers/EESR", {"from": "2008-01-01", "till": "2008-12-31"})
    t.requests += 1
    total = cursor(doc, "ticker")["TOTAL"]
    bd = cb.column("tradedate").to_pylist()
    print(f"  EESR 2008: {cb.num_rows} rows, TOTAL {total}, {bd[0]}..{bd[-1]}, task {t.task('index_calcbase', 'IMOEX/EESR/2008')}")
    check(cb.num_rows == total and total > 20, f"EESR 2008: {cb.num_rows} rows == TOTAL over {-(-total // 20)} pages")
    check(bd == sorted(bd) and len(set(bd)) == len(bd) and bd[-1] <= D(2008, 4, 29), "sorted, unique, until 2008-04-29")
    check(set(cb.column("ticker").to_pylist()) == {"EESR"} and set(cb.column("indexid").to_pylist()) == {"IMOEX"},
          "ticker/indexid")

    # ── F: index_weights_monthly, dead non-core index in its last year ─────────────────────────────────────────
    print("\n== F index_weights_monthly")
    dead = sorted((r for r in lst if r["indexid"] not in ix.CORE and r["till"] and r["from"]
                   and r["till"] < D(2026, 1, 1) and r["till"].year >= 2015 and r["from"].year < r["till"].year),
                  key=lambda r: (r["till"].month, r["indexid"]))
    x = dead[0]
    print(f"  dead index {x}")
    await t.plan("index_weights_monthly", indices=[x["indexid"]], years=[x["till"].year])
    await t.run(["index_weights_monthly"])
    fm = lake / "index_weights_monthly" / f"idx={x['indexid']}" / f"{x['till'].year}.parquet"
    tm, mm = read(fm)
    md = sorted(set(tm.column("tradedate").to_pylist()))
    print(f"  snapshots {[d.isoformat() for d in md]}, task {t.task('index_weights_monthly', x['indexid'] + '/' + str(x['till'].year))}")
    check(md and md[-1] <= x["till"] and len({d.month for d in md}) == len(md) == x["till"].month,
          f"{x['indexid']}: one snapshot per month Jan..{x['till'].month}, none after till {x['till']}")


# ── second review pass: G..K (self-contained; `--only G,I` runs a subset on its own root) ──────────────────────────
def _ctx(t: T2) -> tuple[Ctx, State, Client]:
    st, c = State(t.p.state / "tasks.sqlite"), Client("iss", rate=2)
    return Ctx(t.p, st, {"iss": c}), st, c


async def _close(t: T2, ctx: Ctx, st: State, c: Client) -> None:
    t.requests += ctx.requests
    await c.aclose()
    st.close()


def _zip(doc: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("securities.json", json.dumps(doc))
    return buf.getvalue()


async def part_g(t: T2) -> None:
    """An OLD (final) archive that lost a trading day in the middle of the month: the probes (last dates) cannot see it,
    the reference-secid dates must, and the month must come back complete from the API."""
    print("\n== G old archive with a mid-month day missing (simulated from the real 1995-09 zip)")
    ctx, st, c = _ctx(t)
    try:
        content = await ix._download(ctx, ix._archive_url("stock", "index", "total", 1995, 9))
        doc = ix._unzip_doc(content)
        full, _, probs = ix._archive_table(doc, "stock", "total", 1995, 9)
        check(not probs and full.num_rows == 84, f"complete 1995-09 archive: {full.num_rows} rows, no problems")
        dates = sorted(set(full.column("tradedate").to_pylist()))
        gone = dates[len(dates) // 2]
        di = doc["history"]["columns"].index("TRADEDATE")
        doc["history"]["data"] = [r for r in doc["history"]["data"] if r[di] != gone.isoformat()]
        gapped = _zip(doc)
        orig = ix._download

        async def fake_download(ctx_, url, attempts=5):
            ctx_.requests += 1
            return gapped

        ix._download = fake_download
        n0 = ctx.requests
        try:
            tab, meta = await REGISTRY["index_daily"]._closed(ctx, {
                "engine": "stock", "market": "index", "session": "total", "year": 1995, "month": 9,
                "file_url": "/iss/downloads/test/gap/securities.json.zip"})
        finally:
            ix._download = orig
        print(f"  gap {gone}: mode {meta['mode']}, check {meta['check']}, api_check {meta['api_check']}, "
              f"ref {meta.get('ref_check')}, api_days {meta.get('api_days')}, {ctx.requests - n0} requests")
        check(meta["check"] == "probes" and all(n_a >= n_api for n_a, n_api in meta["api_check"].values()),
              "the last-date probes alone do not see the gap")
        check((meta.get("ref_check") or {}).get("missing") == [gone.isoformat()],
              f"reference secid {meta['ref_check']['secid']} finds the missing day {gone}")
        check(meta["mode"] == "archive+api" and meta["api_days"] == 30, "old month -> all 30 days from the API")
        kc = ["boardid", "secid", "tradedate", "tradingsession"]
        check(sorted(keys(tab, kc)) == sorted(keys(full, kc)), f"month restored: {tab.num_rows} == {full.num_rows} rows")
        ref_close = dict(zip(keys(full, kc), full.column("close").to_pylist()))
        check(all(ref_close[k] == v for k, v in zip(keys(tab, kc), tab.column("close").to_pylist())),
              "close values equal to the complete archive")
    finally:
        await _close(t, ctx, st, c)


async def part_i(t: T2) -> None:
    """The API by date of the sessions main / morning / evening (the current-month path of these sessions, the tests
    above only use total and weekend) == the final monthly archive of the session, key by key."""
    print("\n== I sessions main/morning/evening: API by date == archive (2026-07-15)")
    day = D(2026, 7, 15)
    ctx, st, c = _ctx(t)
    try:
        for s in ("main", "morning", "evening"):
            content = await ix._download(ctx, ix._archive_url("stock", "index", s, day.year, day.month))
            arch, removed, probs = ix._archive_table(ix._unzip_doc(content), "stock", s, day.year, day.month)
            check(not probs, f"{s} {day:%Y-%m} archive: no problems ({removed} exact duplicates removed)")
            a = arch.filter(pc.equal(arch["tradedate"], pa.scalar(day, pa.date32())))
            api = await ix._api_days(ctx, "stock", "index", s, [day])
            ka, kp = keys(a, KD), keys(api, KD)
            print(f"  {s}: archive {a.num_rows} rows, API {api.num_rows} rows, codes {sorted(set(api.column('tradingsession').to_pylist()))}")
            check(api.num_rows > 0 and sorted(ka) == sorted(kp), f"{s} {day}: API keys == archive keys ({api.num_rows})")
            ca = dict(zip(ka, a.column("close").to_pylist()))
            check(all(ca[k] == v for k, v in zip(kp, api.column("close").to_pylist())), f"{s} {day}: close equal")
            check({x.name: str(x.type) for x in api.schema} == CANON, f"{s}: API schema == archive schema")
    finally:
        await _close(t, ctx, st, c)


async def part_j(t: T2) -> None:
    """index_weights across the New Year holidays (the walk starts on a holiday) and an idempotent re-run of a closed
    month through the reuse path (only the last snapshot re-fetched)."""
    print("\n== J index_weights over the New Year holidays, re-run of a closed month")
    lake = t.p.lake
    await t.plan("index_daily", engines=["stock"], sessions=["total"], months=["2015-01"])
    await t.plan("index_weights", indices=["IMOEX"], months=["2015-01"])
    await t.run(["index_daily", "index_weights"])
    td, _ = read(daily_file(lake, "stock", "total", 2015, 1))
    imoex = sorted({d for s, d in zip(td.column("secid").to_pylist(), td.column("tradedate").to_pylist()) if s == "IMOEX"})
    f = lake / "index_weights/idx=IMOEX/year=2015/2015-01.parquet"
    w1, m1 = read(f)
    wd = sorted(set(w1.column("tradedate").to_pylist()))
    print(f"  IMOEX 2015-01: daily dates {[d.day for d in imoex]}, snapshots {[d.day for d in wd]}, "
          f"task {t.task('index_weights', 'IMOEX/2015-01')}")
    check(wd == imoex and wd[0] > D(2015, 1, 2), f"snapshot dates == IMOEX trading dates, first after the holidays {wd[0]}")
    check(99.0 <= m1["weight_sum_min"] and m1["weight_sum_max"] <= 101.0, "weights sum to ~100")
    st = State(t.p.state / "tasks.sqlite")
    st.requeue("index_weights", ["IMOEX/2015-01"])
    st.close()
    await t.run(["index_weights"])
    w2, m2 = read(f)
    info = t.task("index_weights", "IMOEX/2015-01")
    check(w2.equals(w1) and w2.schema.equals(w1.schema), "re-run of the closed month: identical table")
    last_n = sum(1 for d in w1.column("tradedate").to_pylist() if d == wd[-1])
    check(m2["reused_rows"] == w1.num_rows - last_n and info["requests"] <= 2,
          f"re-run reused {m2['reused_rows']} rows, {info['requests']} requests (last snapshot only)")


async def part_l(t: T2) -> None:
    """index_calcbase of an early IMOEX member (first years of the calc base): rows == TOTAL, schema == the modern one,
    and an idempotent re-run of the closed year through the reuse path."""
    print("\n== L index_calcbase: early member, schema across years, re-run")
    lake = t.p.lake
    await t.plan("index_tickers", indices=["IMOEX"])
    await t.run(["index_tickers"])
    tt, _ = read(lake / "index_tickers/idx=IMOEX/tickers.parquet")
    early = [r for r in tt.to_pylist() if r["from"] and r["till"] and r["from"].year <= 2004]
    early.sort(key=lambda r: (r["till"].year != r["from"].year, (r["till"] - r["from"]).days, r["ticker"]))
    check(bool(early), f"an early IMOEX member with the shortest membership: {early[:1]}")
    x = early[0]
    y = x["from"].year
    await t.plan("index_calcbase", indices=["IMOEX"], tickers=[x["ticker"]], years=[y])
    await t.run(["index_calcbase"])
    fc = lake / "index_calcbase/idx=IMOEX" / f"member={x['ticker']}" / f"{y}.parquet"
    b1, m1 = read(fc)
    doc = await ti.iss_get(f"{ix.AN}/IMOEX/tickers/{x['ticker']}", {"from": f"{y}-01-01", "till": f"{y}-12-31"})
    t.requests += 1
    total = cursor(doc, "ticker")["TOTAL"]
    bd = b1.column("tradedate").to_pylist()
    print(f"  {x['ticker']} {y}: {b1.num_rows} rows, TOTAL {total}, {bd[0]}..{bd[-1]} (member {x['from']}..{x['till']})")
    check(b1.num_rows == total and bd == sorted(bd) and len(set(bd)) == len(bd), "rows == TOTAL, sorted, unique")
    check(x["from"] <= bd[0] and bd[-1] <= x["till"], "dates inside the membership interval")
    sch = {f.name: str(f.type) for f in b1.schema}
    check(sch == CANON_CB, f"{y} calc-base schema == the 2026 schema" + ("" if sch == CANON_CB else
                                                                         f" diff {set(sch.items()) ^ set(CANON_CB.items())}"))
    st = State(t.p.state / "tasks.sqlite")
    st.requeue("index_calcbase", [f"IMOEX/{x['ticker']}/{y}"])
    st.close()
    await t.run(["index_calcbase"])
    b2, m2 = read(fc)
    info = t.task("index_calcbase", f"IMOEX/{x['ticker']}/{y}")
    check(b2.equals(b1) and m2["reused_rows"] > 0 and info["requests"] <= 2,
          f"re-run of the closed year: identical table, reused {m2['reused_rows']} rows, {info['requests']} requests")


async def part_k(t: T2) -> None:
    """Default plans of every dataset (not added to the queue): request cost, unique keys, priorities inside the phase
    band of BACKFILL_PLAN §4, newest first; scalar -o values (CLI) accepted."""
    print("\n== K default plans: cost, keys, phase bands, order")
    ctx, st, c = _ctx(t)
    try:
        async def plan(ds, **opts):
            n0 = ctx.requests
            tasks = await REGISTRY[ds].plan(ctx, **opts)
            keys_ = [x.key for x in tasks]
            check(len(set(keys_)) == len(keys_), f"{ds} {opts}: {len(tasks)} tasks, unique keys, "
                                                 f"{ctx.requests - n0} requests")
            return tasks, ctx.requests - n0

        tasks, n = await plan("index_daily")
        by = Counter(x.p["session"] for x in tasks if x.p["engine"] == "stock")
        stk = [x for x in tasks if x.p["engine"] == "stock"]
        sta = [x for x in tasks if x.p["engine"] == "state"]
        print(f"  index_daily: stock {len(stk)} {dict(by)}, state {len(sta)}")
        check(n == 2 and by["total"] >= 373 and by["main"] >= 373 and by["evening"] >= 61 and by["morning"] >= 24
              and by["weekend"] >= 16 and len(sta) >= 112, "index_daily: every session of the listing, 2 requests")
        check(all(0 <= x.priority < 1e9 for x in stk) and all(7e9 <= x.priority < 8e9 for x in sta),
              "index_daily: stock in phase 0, state/index in phase 7")
        tot = sorted((x for x in stk if x.p["session"] == "total"), key=lambda x: x.priority)
        check(all((a.p["year"], a.p["month"]) > (b.p["year"], b.p["month"]) for a, b in zip(tot, tot[1:])),
              "index_daily total: newest month first")
        check(any((x.p["year"], x.p["month"]) == (ti.TODAY.year, ti.TODAY.month) for x in tot), "current month planned")

        for ds, lo_ph, min_n, max_req in [("index_weights", 3, 4000, 1), ("index_weights_monthly", 7, 1500, 1),
                                          ("index_calcbase", 3, 900, 3), ("index_tickers", 0, 250, 1),
                                          ("index_analytics", 0, 1, 0)]:
            tasks, n = await plan(ds)
            check(len(tasks) >= min_n and n <= max_req and all(lo_ph * 1e9 <= x.priority < (lo_ph + 1) * 1e9
                                                                 for x in tasks),
                  f"{ds}: {len(tasks)} tasks in phase {lo_ph}, {n} requests")
            if ds == "index_weights":
                check({x.p["indexid"] for x in tasks} <= set(ix.CORE), "index_weights: core indices only")
            if ds == "index_weights_monthly":
                check(not {x.p["indexid"] for x in tasks} & set(ix.CORE), "index_weights_monthly: no core index")
            if ds == "index_calcbase":
                first = min(tasks, key=lambda x: x.priority)
                check(first.p["year"] == ti.TODAY.year, f"index_calcbase: newest year of the heaviest member first "
                                                        f"({first.key})")
        check(ix._calcbase_priority(8, 287, 1827, 2001) < 9e9 and ix._calcbase_priority(3, 0, 0, 2026) >= 3e9,
              "calc-base priority of 288 indices x 1 828 members stays inside its phase band")
        tasks, _ = await plan("index_weights_monthly", indices="RUGBITR5+", years=2025)
        check([x.key for x in tasks] == ["RUGBITR5+/2025"], "scalar -o years=2025 / indices=RUGBITR5+ accepted")
        tasks, _ = await plan("index_daily", engines="stock", sessions="total", months="2026-08")
        check([x.key for x in tasks] == ["stock/index/total/2026-08"], "scalar -o months=2026-08 accepted")
    finally:
        await _close(t, ctx, st, c)


# ── third review pass: M..Q (self-contained) ──────────────────────────────────────────────────────────────────────
@contextmanager
def _patched(**kw):
    """Temporarily replace module-level functions of indices (stubbed API answers)."""
    old = {k: getattr(ix, k) for k in kw}
    for k, v in kw.items():
        setattr(ix, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(ix, k, v)


def _snap_rows(x: str, d: dt.date, tickers: list[str]) -> pa.Table:
    """A composition snapshot in the schema of /analytics/{INDEX}?date=."""
    n = len(tickers)
    return pa.table({"indexid": pa.array([x] * n, pa.string()), "tradedate": pa.array([d] * n, pa.date32()),
                     "ticker": pa.array(tickers, pa.string()), "shortnames": pa.array(tickers, pa.string()),
                     "secids": pa.array(tickers, pa.string()), "weight": pa.array([100.0 / max(n, 1)] * n, pa.float64()),
                     "tradingsession": pa.array([3] * n, pa.int64()), "trade_session_date": pa.array([d] * n, pa.date32())})


def _stub_snapshots(book: dict, calls: list):
    """_snapshot stub: book = {date: (tickers, PREV_DATE, NEXT_DATE)}; a date not in the book answers 0 rows and no
    neighbours."""
    async def fake(ctx_, x, d):
        calls.append(d)
        tickers, prev, nxt = book.get(d, ([], None, None))
        return _snap_rows(x, d, tickers), {"TOTAL": len(tickers), "PREV_DATE": prev and prev.isoformat(),
                                           "NEXT_DATE": nxt and nxt.isoformat()}
    return fake


def _hist_rows(days: list[dt.date], secids: list[str], close: float = 1.0) -> pa.Table:
    """Daily index history rows (a subset of the history columns)."""
    rows = [(d, s) for d in days for s in secids]
    n = len(rows)
    return pa.table({"boardid": pa.array(["SNDX"] * n, pa.string()), "secid": pa.array([s for _, s in rows], pa.string()),
                     "tradedate": pa.array([d for d, _ in rows], pa.date32()), "close": pa.array([close] * n, pa.float64()),
                     "tradingsession": pa.array(["3"] * n, pa.string())})


def _cb_rows(x: str, days: list[dt.date], w: float = 1.0) -> pa.Table:
    """Calc-base rows (a subset of the /tickers/{T} columns)."""
    n = len(days)
    return pa.table({"indexid": pa.array([x] * n, pa.string()), "tradedate": pa.array(days, pa.date32()),
                     "ticker": pa.array(["AAA"] * n, pa.string()), "weight": pa.array([w] * n, pa.float64()),
                     "tradingsession": pa.array([3] * n, pa.int64())})


async def part_m(t: T2) -> None:
    """Re-runs of open periods (daily increment) never drop stored rows: a transient empty or short answer used to
    replace the stored rows of the re-fetched window, for good on the last re-run of the period. Offline: the API
    answers are stubbed, the handlers run on files of the scratch lake."""
    print("\n== M re-runs keep stored rows (offline, API stubbed)")
    ctx, st, c = _ctx(t)
    p, x = t.p, "ZTEST"
    reg = REGISTRY
    try:
        # M1 index_weights: stored snapshots 08-03 and 08-04 (last); the re-fetch of 08-04 answers 0 rows
        a1, a3, a4, a5 = D(2026, 8, 1), D(2026, 8, 3), D(2026, 8, 4), D(2026, 8, 5)
        fw = ix.lake_file(p, "index_weights", f"idx={x}", "year=2026", name="2026-08")
        stored = pa.concat_tables([_snap_rows(x, a3, ["B", "A"]), _snap_rows(x, a4, ["B", "A"])])
        write_parquet(fw, stored, {"dataset": "index_weights"})
        wtask = Task("index_weights", f"{x}/2026-08", "iss", 0, {"indexid": x, "year": 2026, "month": 8,
                                                                  "lo": "2020-01-02"})
        calls: list = []
        ctx.extra.clear()
        with _patched(_snapshot=_stub_snapshots({a4: ([], a3, None)}, calls)):
            n = await reg["index_weights"].run(ctx, wtask)
        got, md = read(fw)
        print(f"  M1 index_weights: rows {n}, calls {calls}, meta kept {md['stored_rows_kept']}, notes {ctx.extra.get('notes')}")
        check(calls == [a4] and n == 4 and md["stored_rows_kept"] == 2 and md["missing_snapshot_found"] is None,
              "index_weights: an empty re-fetch of the last snapshot keeps it")
        check(got.equals(ix._sorted_snapshots(stored)), "index_weights: file == the stored snapshots, sorted")
        check(any("stored rows kept" in s for s in ctx.extra.get("notes", [])), "kept rows reported in the task note")

        # M2 index_weights: stored 08-03 and 08-05 (last); PREV_DATE(08-05) = 08-04 is not stored -> walk the month
        write_parquet(fw, pa.concat_tables([_snap_rows(x, a3, ["A", "B"]), _snap_rows(x, a5, ["A", "B", "C"])]),
                      {"dataset": "index_weights"})
        book = {a1: ([], None, a3), a3: (["A", "B"], None, a4), a4: (["A", "B"], a3, a5), a5: (["A", "B", "C"], a4, None)}
        calls = []
        ctx.extra.clear()
        with _patched(_snapshot=_stub_snapshots(book, calls)):
            n = await reg["index_weights"].run(ctx, wtask)
        got, md = read(fw)
        print(f"  M2 index_weights: rows {n}, calls {calls}, missing_snapshot_found {md['missing_snapshot_found']}")
        check(md["missing_snapshot_found"] == a4.isoformat() and calls == [a5, a1, a3, a4, a5] and n == 7
              and sorted(set(got.column("tradedate").to_pylist())) == [a3, a4, a5],
              "index_weights: a snapshot missing before the last stored one is found through PREV_DATE")

        # M3 index_calcbase: stored 09-21..25; a re-run re-fetches from 09-22 (last - 3 days)
        days = [D(2026, 9, d) for d in (21, 22, 23, 24, 25)]
        fc = ix.lake_file(p, "index_calcbase", f"idx={x}", "member=AAA", name="2026")
        write_parquet(fc, _cb_rows(x, days), {"dataset": "index_calcbase"})
        answers, asked = [_cb_rows(x, [])], []

        async def fake_pages(ctx_, host, path, params, block, page_size=None):
            asked.append((params["from"], params["till"]))
            return answers.pop(0)

        ctask = Task("index_calcbase", f"{x}/AAA/2026", "iss", 0, {"indexid": x, "ticker": "AAA", "year": 2026})
        with _patched(pages_cursor=fake_pages):
            n1 = await reg["index_calcbase"].run(ctx, ctask)
            g1, m1 = read(fc)
            answers.append(pa.concat_tables([_cb_rows(x, [days[1]], 2.0), _cb_rows(x, [D(2026, 9, 26)])]))
            n2 = await reg["index_calcbase"].run(ctx, ctask)
            g2, m2 = read(fc)
        print(f"  M3 index_calcbase: asked {asked}, rows {n1} / {n2}, kept {m1['stored_rows_kept']} / {m2['stored_rows_kept']}")
        check(asked[0] == ("2026-09-22", "2026-12-31") and n1 == 5 and m1["stored_rows_kept"] == 4
              and g1.column("tradedate").to_pylist() == days, "index_calcbase: an empty re-fetch keeps the stored days")
        w2 = dict(zip(g2.column("tradedate").to_pylist(), g2.column("weight").to_pylist()))
        check(n2 == 6 and m2["stored_rows_kept"] == 3 and w2[days[1]] == 2.0 and w2[D(2026, 9, 26)] == 1.0
              and g2.column("tradedate").to_pylist() == days + [D(2026, 9, 26)],
              "index_calcbase: a short answer -> re-fetched rows win, missing stored days kept, sorted")

        # M4 index_daily, current month from the API: stored 3 days; the answer lacks a row and two days
        today = ti.TODAY
        if today.day >= 4:
            y, mo = today.year, today.month
            d1, d2, d3 = (today - dt.timedelta(days=k) for k in (3, 2, 1))
            fd = ix.lake_file(p, "index_daily", "engine=stock", "market=index", "session=total", f"year={y}",
                              name=f"{y:04d}-{mo:02d}")
            write_parquet(fd, _hist_rows([d1, d2, d3], ["AAA", "BBB"]), {"dataset": "index_daily", "mode": "api"})
            asked_days: list = []

            async def fake_days(ctx_, e, m_, s, dates):
                asked_days.append(list(dates))
                return pa.concat_tables([_hist_rows([d3], ["AAA"], 2.0), _hist_rows([today], ["AAA", "BBB"])])

            dtask = Task("index_daily", f"stock/index/total/{y:04d}-{mo:02d}", "iss", 0,
                         {"engine": "stock", "market": "index", "session": "total", "year": y, "month": mo})
            with _patched(_api_days=fake_days):
                n = await reg["index_daily"].run(ctx, dtask)
            gd, mdd = read(fd)
            close = {(s, d): v for s, d, v in zip(gd.column("secid").to_pylist(), gd.column("tradedate").to_pylist(),
                                                  gd.column("close").to_pylist())}
            print(f"  M4 index_daily {y}-{mo:02d}: asked {asked_days[0][0]}..{asked_days[0][-1]}, rows {n}, "
                  f"kept {mdd['stored_rows_kept']}")
            check(asked_days[0][0] == d1 and asked_days[0][-1] == today and n == 8 and mdd["stored_rows_kept"] == 5
                  and close[("AAA", d3)] == 2.0 and ("BBB", d3) in close and ("AAA", d1) in close,
                  "index_daily current month: stored rows the answer lacks are kept, re-fetched rows win")
        else:
            print("  M4 skipped: fewer than 3 days of the current month")

        # M5 index_weights_monthly: stored Jan and Feb (last); the re-fetch of February answers 0 rows
        fm = ix.lake_file(p, "index_weights_monthly", f"idx={x}", name="2025")
        stored_m = pa.concat_tables([_snap_rows(x, D(2025, 1, 9), ["B", "A"]), _snap_rows(x, D(2025, 2, 3), ["A", "B"])])
        write_parquet(fm, stored_m, {"dataset": "index_weights_monthly"})
        calls = []
        mtask = Task("index_weights_monthly", f"{x}/2025", "iss", 0, {"indexid": x, "year": 2025, "lo": "2020-01-02"})
        with _patched(_snapshot=_stub_snapshots({}, calls)):
            n = await reg["index_weights_monthly"].run(ctx, mtask)
        gm, mm = read(fm)
        print(f"  M5 index_weights_monthly: calls {calls}, rows {n}, kept {mm['stored_rows_kept']}")
        check(calls == [D(2025, 2, 1)] and n == 4 and mm["stored_rows_kept"] == 2
              and gm.equals(ix._sorted_snapshots(stored_m)), "index_weights_monthly: an empty re-fetch keeps February")
    finally:
        await _close(t, ctx, st, c)


async def part_n(t: T2) -> None:
    """index_daily months around the 2022 market closure and the session pauses (final archives, probes, reference
    secid), plus per-day rows == API TOTAL on closure and reopening days."""
    print("\n== N index_daily: the 2022 closure, the evening and morning session pauses")
    lake = t.p.lake
    await t.plan("index_daily", engines=["stock"], sessions=["total"], months=["2022-03"])
    await t.plan("index_daily", engines=["stock"], sessions=["evening"], months=["2022-02"])
    await t.plan("index_daily", engines=["stock"], sessions=["morning"], months=["2025-01"])
    await t.run(["index_daily"])
    tabs = {}
    for s, y, m, code in [("total", 2022, 3, "3"), ("evening", 2022, 2, "2"), ("morning", 2025, 1, "0")]:
        info = t.task("index_daily", f"stock/index/{s}/{y:04d}-{m:02d}")
        f = daily_file(lake, "stock", s, y, m)
        check(info.get("status") == "done" and f.exists(), f"{s} {y}-{m:02d}: done, file written ({info})")
        tb, md = read(f)
        tabs[s] = tb
        rc = md.get("ref_check") or {}
        dates = sorted(set(tb.column("tradedate").to_pylist()))
        print(f"  {s} {y}-{m:02d}: rows {tb.num_rows}, {len(dates)} dates {dates[0]}..{dates[-1]}, mode {md['mode']}, "
              f"api_check {md.get('api_check')}, ref {rc}, requests {info.get('requests')}")
        check(md["mode"] == "archive" and md["check"] == "probes" and rc.get("missing") == []
              and rc.get("api_dates") == rc.get("archive_dates"), f"{s} {y}-{m:02d}: final archive, reference dates match")
        check(len(set(keys(tb, KD))) == tb.num_rows, f"{s} {y}-{m:02d}: unique keys")
        check(all(D(y, m, 1) <= d <= ix._month_end(y, m) for d in dates), f"{s} {y}-{m:02d}: dates inside the month")
        check(set(tb.column("tradingsession").to_pylist()) == {code}, f"{s} {y}-{m:02d}: tradingsession '{code}' only")
        sch = {x.name: str(x.type) for x in tb.schema}
        check(sch == CANON, f"{s} {y}-{m:02d}: schema == the 2026 schema")
        if s != "total":
            check(all(d.weekday() < 5 for d in dates), f"{s} {y}-{m:02d}: weekdays only")
    t22 = tabs["total"]
    per = Counter(t22.column("tradedate").to_pylist())
    imoex = sorted(d for sid, d in zip(t22.column("secid").to_pylist(), t22.column("tradedate").to_pylist())
                   if sid == "IMOEX")
    print(f"  2022-03 rows per day {dict(sorted((str(d)[5:], n) for d, n in per.items()))}")
    print(f"  IMOEX dates in 2022-03: {[d.day for d in imoex]}")
    for d in (D(2022, 3, 1), D(2022, 3, 16), D(2022, 3, 24)):          # closure, closure, first day of share trading
        doc = await ti.iss_get("/history/engines/stock/markets/index/securities", {"date": d.isoformat(), "limit": 1})
        t.requests += 1
        total = cursor(doc, "history")["TOTAL"]
        check(per.get(d, 0) == total, f"2022-03 {d}: {per.get(d, 0)} rows == API TOTAL {total}")


async def part_p(t: T2) -> None:
    """An OLD weekend-session archive that lost its last weekend: the probes (last archive date, last weekday, month end)
    cannot see it -- a weekend session has no rows on weekdays -- the reference secid must. The API answer of the
    re-fetch is served from the complete archive (API == archive is checked in part I and the main test)."""
    print("\n== P old weekend archive without its last weekend (simulated from the real 2026-06 zip)")
    ctx, st, c = _ctx(t)
    y, m = 2026, 6
    try:
        content = await ix._download(ctx, ix._archive_url("stock", "index", "weekend", y, m))
        doc = ix._unzip_doc(content)
        full, removed, probs = ix._archive_table(doc, "stock", "weekend", y, m)
        dates = sorted(set(full.column("tradedate").to_pylist()))
        # weekend-session days: Sat/Sun and weekday holidays (Fri 2026-06-12, Russia Day); the session belongs to the
        # next working day (trade_session_date later than tradedate)
        check(not probs and full.num_rows > 0 and all(
            b is not None and b > a for a, b in zip(full.column("tradedate").to_pylist(),
                                                    full.column("trade_session_date").to_pylist())),
              f"complete weekend archive {y}-{m:02d}: {full.num_rows} rows ({removed} exact duplicates removed) on "
              f"{[d.strftime('%m-%d %a') for d in dates]}, trade_session_date after tradedate")
        lost = [d for d in dates if d > dates[-1] - dt.timedelta(days=2)]
        di = doc["history"]["columns"].index("TRADEDATE")
        gone = {d.isoformat() for d in lost}
        doc["history"]["data"] = [r for r in doc["history"]["data"] if str(r[di])[:10] not in gone]
        gapped, api_calls = _zip(doc), []

        async def fake_download(ctx_, url):
            ctx_.requests += 1
            return gapped

        async def fake_api_days(ctx_, e, m_, s, days):
            api_calls.append(list(days))
            want = set(days)
            return full.filter(pa.array([d in want for d in full.column("tradedate").to_pylist()], pa.bool_()))

        n0 = ctx.requests
        with _patched(_download=fake_download, _api_days=fake_api_days):
            tab, meta = await REGISTRY["index_daily"]._closed(ctx, {
                "engine": "stock", "market": "index", "session": "weekend", "year": y, "month": m,
                "file_url": "/iss/downloads/test/weekend-tail/securities.json.zip"})
        rc = meta.get("ref_check") or {}
        print(f"  lost {[str(d) for d in lost]}: mode {meta['mode']}, api_check {meta['api_check']}, ref {rc}, "
              f"{ctx.requests - n0} requests (+1 fake download)")
        check(meta["check"] == "probes" and all(a >= b for a, b in meta["api_check"].values()),
              "the last-date probes alone do not see the lost weekend")
        check(rc.get("missing") == [d.isoformat() for d in lost], f"reference {rc.get('secid')} finds the lost weekend")
        check(meta["mode"] == "archive+api" and len(api_calls) == 1 and len(api_calls[0]) == 30,
              "old month -> all 30 days from the API")
        check(sorted(keys(tab, KD)) == sorted(keys(full, KD)), f"month restored: {tab.num_rows} == {full.num_rows} rows")
    finally:
        await _close(t, ctx, st, c)


async def part_q(t: T2) -> None:
    """index_weights_monthly: an index whose history starts mid-month (its first year has one snapshot, the first ever),
    the first full year (first snapshot of every month, checked independently through PREV_DATE), idempotent re-run."""
    print("\n== Q index_weights_monthly: history starting mid-month, first full year, re-run")
    lake, x = t.p.lake, "RUCBCPNS"
    tasks = await t.plan("index_weights_monthly", indices=[x], years=[2020, 2021])
    check(sorted(k.key for k in tasks) == [f"{x}/2020", f"{x}/2021"], f"{x}: tasks 2020 and 2021")
    lo = D.fromisoformat(tasks[0].p["lo"])
    await t.run(["index_weights_monthly"])
    t20, _ = read(lake / "index_weights_monthly" / f"idx={x}" / "2020.parquet")
    d20 = sorted(set(t20.column("tradedate").to_pylist()))
    f21 = lake / "index_weights_monthly" / f"idx={x}" / "2021.parquet"
    t21, m21 = read(f21)
    d21 = sorted(set(t21.column("tradedate").to_pylist()))
    print(f"  from {lo}; 2020 {[str(d) for d in d20]} ({t.task('index_weights_monthly', f'{x}/2020')}); "
          f"2021 {[str(d) for d in d21]} ({t.task('index_weights_monthly', f'{x}/2021')})")
    check(lo.year == 2020 and lo.day > 1 and d20 == [lo], f"{x} 2020: the only snapshot is the first one ever ({lo})")
    check([d.month for d in d21] == list(range(1, 13)), f"{x} 2021: one snapshot per month")
    check(len(set(keys(t21, ["tradedate", "ticker", "tradingsession"]))) == t21.num_rows, "unique keys")
    for d in (lo, d21[4], d21[7]):              # first ever; May (the 1st-3rd are holidays); August (the 1st is a Sunday)
        doc = await ti.iss_get(f"{ix.AN}/{ix._q(x)}", {"date": d.isoformat(), "limit": 1})
        t.requests += 1
        prev = (cursor(doc, "analytics") or {}).get("PREV_DATE") or None
        ok = prev is None if d == lo else (prev is not None and D.fromisoformat(prev[:10]) < d.replace(day=1))
        check(ok, f"{d}: PREV_DATE {prev} -> {'first snapshot ever' if d == lo else 'first snapshot of its month'}")
    st = State(t.p.state / "tasks.sqlite")
    st.requeue("index_weights_monthly", [f"{x}/2021"])
    st.close()
    await t.run(["index_weights_monthly"])
    t21b, m21b = read(f21)
    info = t.task("index_weights_monthly", f"{x}/2021")
    dec = sum(1 for d in t21.column("tradedate").to_pylist() if d.month == 12)
    check(t21b.equals(t21) and m21b["reused_rows"] == t21.num_rows - dec and m21b["stored_rows_kept"] == 0
          and info["requests"] <= 2, f"re-run of the closed year: identical table, reused {m21b['reused_rows']} rows, "
                                     f"{info['requests']} requests")


NEW_PARTS = {"G": part_g, "I": part_i, "J": part_j, "L": part_l, "K": part_k, "M": part_m, "N": part_n, "P": part_p,
             "Q": part_q}


async def main() -> None:
    reuse = "--reuse" in sys.argv
    only = next((a.split("=", 1)[1].upper().split(",") for a in sys.argv if a.startswith("--only=")), None)
    t = T2(wipe=not reuse)
    cpu0, wall0 = time.process_time(), time.perf_counter()
    if only is None:
        await part_af(t, reuse)
    for name, fn in NEW_PARTS.items():
        if only is None or name in only:
            await fn(t)

    cpu, wall = time.process_time() - cpu0, time.perf_counter() - wall0
    print("\n== CPU (whole script: plans, lane runs, checks)")
    for ds, req, nrows, c_, w_ in t.cpu:
        print(f"  {ds[:30]:30} req {req:4d} rows {nrows:7d} cpu {c_:6.2f} s wall {w_:6.1f} s "
              f"{1000 * c_ / max(req, 1):6.1f} ms/req {100 * c_ / max(w_, 1e-9):5.1f} %")
    print(f"  script: cpu {cpu:.2f} s, wall {wall:.1f} s, {100 * cpu / wall:.1f} % of one core")
    print(f"\nPASS ({t.requests} requests)")


if __name__ == "__main__":
    asyncio.run(main())
