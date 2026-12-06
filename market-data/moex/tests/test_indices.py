"""Live test of moexdata.datasets.indices (index_daily, index_analytics, index_tickers, index_weights,
index_weights_monthly, index_calcbase). Plain script: exit code 0 = pass.

Plans a handful of real tasks on a scratch root, runs them through the lane runner (iss, 2 req/s) and checks the
Parquet written: row counts against cursors / archives / other datasets, types, key uniqueness, date ranges, the
reference-secid check of an old archive, idempotent re-runs of closed periods (index_daily, index_weights), the re-run
of an open period (reuse of stored rows). About 165 requests to iss.moex.com.

    python moex_data/tests/test_indices.py            (root: MOEX_TEST_ROOT or the scratch dir under agent_tests below)
"""
from __future__ import annotations

import asyncio
import datetime as dt
import io
import json
import os
import shutil
import sqlite3
import sys
import time
import zipfile
from collections import Counter
from pathlib import Path

import duckdb
import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from moexdata.blocks import block_table, cursor  # noqa: E402
from moexdata.config import paths as get_paths  # noqa: E402
from moexdata.datasets import REGISTRY, Ctx  # noqa: E402
from moexdata.datasets import indices as ix  # noqa: E402
from moexdata.http import Client  # noqa: E402
from moexdata.runner import run_lane, setup_logging  # noqa: E402
from moexdata.state import State  # noqa: E402

ROOT = Path(os.environ.get("MOEX_TEST_ROOT") or r"<home>\AppData\Local\Temp"
            r"\agent_tests\indices")
assert not str(ROOT.resolve()).lower().startswith("d:\\moex_data"), "never test on the real root D:\\moex_data"
AN = "/statistics/engines/stock/markets/index/analytics"
TODAY = (dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=3)).date()
CUR = f"{TODAY.year:04d}-{TODAY.month:02d}"
PREV_Y, PREV_M = (TODAY.year - (TODAY.month == 1), (TODAY.month - 2) % 12 + 1)
PREV = f"{PREV_Y:04d}-{PREV_M:02d}"


def read(path: Path) -> tuple[pa.Table, dict]:
    with open(path, "rb") as f:
        t = pq.read_table(f)
    return t, json.loads((t.schema.metadata or {}).get(b"moexdata", b"{}"))


def keys(t: pa.Table, cols: list[str]) -> list[tuple]:
    return list(zip(*(t.column(c).to_pylist() for c in cols)))


def check(cond: bool, msg: str) -> None:
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        raise AssertionError(msg)


class T:
    """Plan through the registry and run through the lane runner on the scratch root."""

    def __init__(self):
        for sub in ("lake", "raw", "state", "logs", "catalog"):
            shutil.rmtree(ROOT / sub, ignore_errors=True)
        self.p = get_paths(ROOT)
        setup_logging(self.p.logs / "test.log")
        self.requests = 0
        self.cpu: list[tuple] = []        # (datasets, requests, rows, cpu s, wall s) per lane run

    async def plan(self, dataset: str, **opts) -> list:
        st = State(self.p.state / "tasks.sqlite")
        c = Client("iss", rate=2)
        ctx = Ctx(self.p, st, {"iss": c})
        try:
            tasks = await REGISTRY[dataset].plan(ctx, **opts)
            st.add(tasks)
            for e in ctx.extra.get("plan_errors", []):
                print("  plan error:", e)
        finally:
            await c.aclose()
            st.close()
        self.requests += ctx.requests
        print(f"plan {dataset} {opts}: {len(tasks)} tasks, {ctx.requests} requests")
        return tasks

    async def run(self, datasets: list[str]) -> dict:
        start = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        cpu0, wall0 = time.process_time(), time.perf_counter()
        res = await run_lane("iss", rate=2, workers=2, datasets=datasets, root=str(ROOT))
        # the runner exits early (reload=True) when any package .py file changes on disk -- other modules are edited
        # while tests run; the tasks it left pending are finished by another run (this process keeps its code)
        for _ in range(5):
            if not res.get("reload") or not self.pending(datasets):
                break
            more = await run_lane("iss", rate=2, workers=2, datasets=datasets, root=str(ROOT))
            res = {k: (res.get(k, 0) + v if isinstance(v, int) and not isinstance(v, bool) else v)
                   for k, v in more.items()}
        cpu, wall = time.process_time() - cpu0, time.perf_counter() - wall0
        with self.db() as c:      # a re-run overwrites the task's request count: count tasks finished in this run
            used = c.execute("SELECT coalesce(sum(requests),0) FROM tasks WHERE updated>=? AND status IN "
                             "('done','failed')", (start,)).fetchone()[0]
        self.requests += used
        self.cpu.append((",".join(datasets), used, res.get("rows", 0), cpu, wall))
        print(f"run {datasets}: {res}, {used} requests, cpu {cpu:.2f} s, wall {wall:.1f} s")
        return res

    def db(self):
        return sqlite3.connect(self.p.state / "tasks.sqlite")

    def pending(self, datasets: list[str]) -> int:
        with self.db() as c:
            return c.execute(f"SELECT count(*) FROM tasks WHERE status IN ('pending','running') AND dataset IN "
                             f"({','.join('?' * len(datasets))})", datasets).fetchone()[0]

    def statuses(self, dataset: str) -> dict:
        with self.db() as c:
            return dict(c.execute("SELECT status, count(*) FROM tasks WHERE dataset=? GROUP BY 1", (dataset,)))

    def task(self, dataset: str, key: str) -> dict:
        with self.db() as c:
            r = c.execute("SELECT status, rows, requests, error FROM tasks WHERE dataset=? AND key=?",
                          (dataset, key)).fetchone()
        return dict(zip(("status", "rows", "requests", "error"), r)) if r else {}


async def iss_get(path: str, params: dict | None = None) -> dict:
    async with Client("iss", rate=2) as c:
        return await c.get(path, params)


async def iss_zip(file_url: str) -> dict:
    async with Client("iss", rate=2) as c:
        content = await c.download(file_url, magic=b"PK")
    z = zipfile.ZipFile(io.BytesIO(content))
    return json.loads(z.read(z.namelist()[0]))


async def main() -> None:
    t = T()
    lake = t.p.lake

    # ── I1 index_daily ───────────────────────────────────────────────────────────────────────────────────────────
    print("\n== index_daily")
    old = "2008-08"      # ends on a Sunday: the probes must include the last weekday (Fri 2008-08-29)
    await t.plan("index_daily", engines=["stock"], sessions=["total"], months=[PREV, old])
    await t.plan("index_daily", engines=["stock"], sessions=["weekend"], months=[CUR])
    await t.run(["index_daily"])
    check(t.statuses("index_daily") == {"done": 3}, f"index_daily tasks done: {t.statuses('index_daily')}")

    f_prev = lake / "index_daily/engine=stock/market=index/session=total" / f"year={PREV_Y}" / f"{PREV}.parquet"
    tp, mp = read(f_prev)
    print("  meta", {k: mp.get(k) for k in ("mode", "rows", "check", "problems", "exact_duplicates_removed",
                                            "zip_bytes")})
    check(mp["mode"] in ("archive", "archive+api"), f"closed month {PREV} taken from the archive ({mp['mode']})")
    check((t.p.root / mp["raw"]).exists() and (t.p.root / mp["raw"]).stat().st_size == mp["zip_bytes"],
          "raw zip kept under raw/iss_archives")
    check(tp.num_rows > 5000, f"{PREV} total rows {tp.num_rows} > 5000")
    check(len(set(keys(tp, ["boardid", "secid", "tradedate", "tradingsession"]))) == tp.num_rows, "unique keys")
    lo, hi = dt.date(PREV_Y, PREV_M, 1), dt.date(TODAY.year, TODAY.month, 1) - dt.timedelta(days=1)
    check(all(lo <= d <= hi for d in tp.column("tradedate").to_pylist()), "all tradedate inside the month")
    check(set(tp.column("tradingsession").to_pylist()) == {"3"}, "tradingsession '3' only")
    sch = {f.name: str(f.type) for f in tp.schema}
    check(sch["tradedate"] == "date32[day]" and sch["close"] == "double" and sch["duration"] == "int64"
          and sch["tradingsession"] == "string" and sch["trade_session_date"] == "date32[day]", f"types {sch}")
    per_day = Counter(tp.column("tradedate").to_pylist())
    # a month closed < 45 days ago: every calendar day checked against the API; the file has >= API rows on each
    check(mp["check"] == "every day" and len(mp["api_check"]) == (hi - lo).days + 1,
          f"recent month: all {(hi - lo).days + 1} days checked ({len(mp['api_check'])})")
    for d, (arch_n, api_n) in mp["api_check"].items():
        check(per_day.get(dt.date.fromisoformat(d), 0) >= api_n, f"{d}: file {per_day.get(dt.date.fromisoformat(d), 0)}"
              f" >= API TOTAL {api_n} (archive {arch_n})")

    # a forming archive (simulated from the real one: rows x3, the last trading day missing) must be completed from the
    # API for that day only, and give exactly the same rows as the complete archive. The per-day API TOTALs are the ones
    # the task above fetched a moment ago (its api_check metadata; saves 31 requests); the missing day's rows come
    # from the live API.
    raw_doc = ix._unzip_doc((t.p.root / mp["raw"]).read_bytes())
    di = raw_doc["history"]["columns"].index("TRADEDATE")
    last_td = max(d for d, n in per_day.items() if n > 100)
    raw_doc["history"]["data"] = [r for r in raw_doc["history"]["data"] if r[di] != last_td.isoformat()] * 3
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("securities.json", json.dumps(raw_doc))
    orig_download, orig_total = ix._download, ix._api_total
    totals = {dt.date.fromisoformat(d): v[1] for d, v in mp["api_check"].items()}

    async def fake_download(ctx, url, attempts=5):
        ctx.requests += 1
        return buf.getvalue()

    async def cached_total(ctx, e, m, s, d):
        if (e, m, s) == ("stock", "index", "total") and d in totals:
            return totals[d]
        return await orig_total(ctx, e, m, s, d)

    ix._download, ix._api_total = fake_download, cached_total
    st, c = State(t.p.state / "tasks.sqlite"), Client("iss", rate=2)
    ctx = Ctx(t.p, st, {"iss": c})
    try:
        fm, fmeta = await REGISTRY["index_daily"]._closed(ctx, {
            "engine": "stock", "market": "index", "session": "total", "year": PREV_Y, "month": PREV_M,
            "file_url": "/iss/downloads/test/forming/securities.json.zip"})
    finally:
        ix._download, ix._api_total = orig_download, orig_total
        await c.aclose()
        st.close()
    t.requests += ctx.requests
    kc = ["boardid", "secid", "tradedate", "tradingsession"]
    print("  forming archive:", {k: fmeta.get(k) for k in ("mode", "api_days", "api_rows", "problems",
                                                            "exact_duplicates_removed")}, ctx.requests, "requests")
    check(fmeta["mode"] == "archive+api" and fmeta["api_days"] == 1 and str(last_td) in fmeta["problems"][0],
          f"forming archive: only the missing day {last_td} re-fetched from the API")
    check(fmeta["exact_duplicates_removed"] == 2 * (tp.num_rows - per_day[last_td]), "x3 rows deduplicated")
    check(fm.num_rows == tp.num_rows and set(keys(fm, kc)) == set(keys(tp, kc)),
          f"completed month == complete archive ({fm.num_rows} == {tp.num_rows} rows, same keys)")
    fclose = dict(zip(keys(fm, kc), fm.column("close").to_pylist()))
    check(all(fclose[k] == v for k, v in zip(keys(tp, kc), tp.column("close").to_pylist())), "same close values")

    f_old = lake / "index_daily/engine=stock/market=index/session=total/year=2008/2008-08.parquet"
    to, mo_ = read(f_old)
    print("  meta", {k: mo_.get(k) for k in ("mode", "rows", "check", "api_check")})
    check(mo_["mode"] == "archive" and mo_["check"] == "probes", f"old month from the archive with probes "
          f"({mo_['mode']}, {mo_['check']})")
    check("2008-08-29" in mo_["api_check"] and "2008-08-31" in mo_["api_check"],
          "probes include the last weekday and the last day of the month")
    per_old = Counter(to.column("tradedate").to_pylist())
    rc = mo_.get("ref_check") or {}
    print("  ref_check", rc)
    check(rc.get("secid") == "IMOEX" and rc.get("missing") == [] and rc.get("api_dates") == rc.get("archive_dates")
          == len(per_old), "old month: reference secid IMOEX has the same trade dates in the archive and the API")
    # idempotent: a re-run of the task rewrites the same file with the same rows (only fetched_at differs)
    st = State(t.p.state / "tasks.sqlite")
    st.requeue("index_daily", ["stock/index/total/2008-08"])
    st.close()
    await t.run(["index_daily"])
    to2, mo2 = read(f_old)
    check(to2.equals(to) and {k: v for k, v in mo2.items() if k != "fetched_at"}
          == {k: v for k, v in mo_.items() if k != "fetched_at"}, "re-run of 2008-08: identical table and metadata")
    mid_old = sorted(per_old)[len(per_old) // 2]
    doc = await iss_get("/history/engines/stock/markets/index/securities", {"date": mid_old.isoformat(), "limit": 1})
    t.requests += 1
    check(per_old[mid_old] == cursor(doc, "history")["TOTAL"], f"{mid_old}: rows {per_old[mid_old]} == API TOTAL")
    check(len(set(keys(to, ["boardid", "secid", "tradedate", "tradingsession"]))) == to.num_rows, "unique keys (2008)")
    # independent: a mid-month trading date against the API cursor TOTAL
    mid = sorted(per_day)[len(per_day) // 2]
    doc = await iss_get("/history/engines/stock/markets/index/securities", {"date": mid.isoformat(), "limit": 1})
    t.requests += 1
    check(per_day[mid] == cursor(doc, "history")["TOTAL"], f"{mid}: rows {per_day[mid]} == API TOTAL "
          f"{cursor(doc, 'history')['TOTAL']}")
    imoex_dates = sorted(d for s, d in zip(tp.column("secid").to_pylist(), tp.column("tradedate").to_pylist())
                         if s == "IMOEX")
    check(len(imoex_dates) >= 18, f"IMOEX has {len(imoex_dates)} trading days in {PREV}")

    f_cur = lake / "index_daily/engine=stock/market=index/session=weekend" / f"year={TODAY.year}" / f"{CUR}.parquet"
    if f_cur.exists():
        tc, mc = read(f_cur)
        check(mc["mode"] == "api", f"current month {CUR} from the API ({mc['mode']})")
        check(set(tc.column("tradingsession").to_pylist()) == {"5"}, "weekend rows have tradingsession '5'")
        # weekend-session days are Sat/Sun and weekday holidays (Fri 2026-06-12 in the 2026-06 archive); the session
        # belongs to the next working day
        wd = sorted({d for d in tc.column("tradedate").to_pylist() if d.weekday() < 5})
        print(f"  weekend-session rows on weekdays (holidays): {[str(d) for d in wd]}")
        check(all(b > a for a, b in zip(tc.column("tradedate").to_pylist(), tc.column("trade_session_date").to_pylist())),
              "trade_session_date (the next working day) after tradedate")
        kw = ["boardid", "secid", "tradedate", "tradingsession"]
        check(len(set(keys(tc, kw))) == tc.num_rows, "unique keys (API month)")
        # independent: the current weekend archive (rows repeated) deduplicated must agree with the API month
        arch = block_table(await iss_zip(f"/iss/downloads/engines/stock/markets/index/sessions/weekend/years/"
                                         f"{TODAY.year}/months/{TODAY.month:02d}/securities.json.zip"), "history")
        t.requests += 1
        ak = set(keys(arch, kw))
        print(f"  current weekend archive: {arch.num_rows} rows, {len(ak)} distinct keys; API month {tc.num_rows}")
        check(ak <= set(keys(tc, kw)), "every archive key is in the API month")
        api_close = dict(zip(keys(tc, kw), tc.column("close").to_pylist()))
        arc_close = dict(zip(keys(arch, kw), arch.column("close").to_pylist()))
        diff = [k for k in ak if api_close[k] != arc_close[k]]
        check(len(diff) <= len(ak) * 0.01, f"close equal archive vs API ({len(diff)} of {len(ak)} differ)")
        # refresh: the open month is re-queued; the re-run keeps the older rows and re-fetches the last days
        await t.plan("index_daily", engines=["stock"], sessions=["weekend"], months=[CUR], refresh=True)
        before = t.task("index_daily", f"stock/index/weekend/{CUR}")
        check(before["status"] == "pending", "refresh sent the open month back to pending")
        await t.run(["index_daily"])
        tc2, mc2 = read(f_cur)
        after = t.task("index_daily", f"stock/index/weekend/{CUR}")
        check(after["status"] == "done", "re-run done")
        check(mc2["reused_rows"] > 0 or tc.num_rows == 0, f"re-run reused {mc2['reused_rows']} rows")
        check(sorted(keys(tc2, kw)) == sorted(keys(tc, kw)), "re-run gives the same rows")
        print(f"  re-run requests {after['requests']} (api_from {mc2['api_from']}, rows {tc.num_rows} -> {tc2.num_rows}, "
              f"stored rows kept {mc2.get('stored_rows_kept')})")
    else:
        print(f"  (no weekend session rows in {CUR} yet -- API month empty, nothing written)")

    # ── I5 index_analytics / index_tickers ────────────────────────────────────────────────────────────────────────
    print("\n== index_analytics, index_tickers")
    await t.plan("index_analytics")
    await t.plan("index_tickers", indices=["IMOEX", "RUGBITR5+"])
    await t.run(["index_analytics", "index_tickers"])
    ta, _ = read(lake / "index_analytics/analytics.parquet")
    ids = ta.column("indexid").to_pylist()
    check(ta.num_rows >= 250 and len(set(ids)) == len(ids), f"analytics list {ta.num_rows} unique indices")
    check("IMOEX" in ids and "RUGBITR5+" in ids, "IMOEX and RUGBITR5+ listed")
    check(any((t.p.raw / "iss_index" / "analytics").glob("*.json.gz")), "raw copy of the list kept")
    tt, _ = read(lake / "index_tickers/idx=IMOEX/tickers.parquet")
    check(tt.num_rows >= 100, f"IMOEX members ever: {tt.num_rows}")
    check(set(tt.column("indexid").to_pylist()) == {"IMOEX"}, "indexid column added")
    check(all(a <= b for a, b in zip(tt.column("from").to_pylist(), tt.column("till").to_pylist())), "from <= till")
    check("SBER" in tt.column("ticker").to_pylist(), "SBER is an IMOEX member")
    check((lake / "index_tickers/idx=RUGBITR5+/tickers.parquet").exists(), "index id with '+' fetched (%2B)")

    # ── I5 index_weights (daily walk) ─────────────────────────────────────────────────────────────────────────────
    print("\n== index_weights")
    await t.plan("index_weights", indices=["IMOEX"], months=[PREV])
    await t.run(["index_weights"])
    tw, mw = read(lake / "index_weights/idx=IMOEX" / f"year={PREV_Y}" / f"{PREV}.parquet")
    wdates = sorted(set(tw.column("tradedate").to_pylist()))
    print("  meta", {k: mw.get(k) for k in ("rows", "snapshots", "weight_sum_min", "weight_sum_max")})
    check(wdates == imoex_dates, f"snapshot dates ({len(wdates)}) == IMOEX trading dates in index_daily "
          f"({len(imoex_dates)})")
    check(len(set(keys(tw, ["tradedate", "ticker"]))) == tw.num_rows, "unique (tradedate, ticker)")
    check(99.0 <= mw["weight_sum_min"] and mw["weight_sum_max"] <= 101.0, "weights sum to ~100 on every date")
    per = Counter(tw.column("tradedate").to_pylist())
    check(min(per.values()) >= 30 and max(per.values()) <= 60, f"members per day {min(per.values())}..{max(per.values())}")
    last = wdates[-1]
    doc = await iss_get(f"{AN}/IMOEX", {"date": last.isoformat(), "limit": 500})
    t.requests += 1
    check(per[last] == cursor(doc, "analytics")["TOTAL"], f"{last}: {per[last]} rows == analytics TOTAL")
    # re-run of the (closed) month through the reuse path: the last snapshot re-fetched, its PREV_DATE is stored
    st = State(t.p.state / "tasks.sqlite")
    st.requeue("index_weights", [f"IMOEX/{PREV}"])
    st.close()
    await t.run(["index_weights"])
    tw2, mw2 = read(lake / "index_weights/idx=IMOEX" / f"year={PREV_Y}" / f"{PREV}.parquet")
    info = t.task("index_weights", f"IMOEX/{PREV}")
    check(tw2.equals(tw) and mw2["reused_rows"] == tw.num_rows - per[last] and mw2["stored_rows_kept"] == 0
          and mw2["missing_snapshot_found"] is None and info["requests"] <= 2,
          f"re-run: identical table, reused {mw2['reused_rows']} rows, {info['requests']} requests")

    # ── I5 index_weights_monthly ──────────────────────────────────────────────────────────────────────────────────
    print("\n== index_weights_monthly")
    y = TODAY.year - 1
    await t.plan("index_weights_monthly", indices=["RUGBITR5+"], years=[y])
    await t.run(["index_weights_monthly"])
    tm, mm = read(lake / "index_weights_monthly/idx=RUGBITR5+" / f"{y}.parquet")
    md = sorted(set(tm.column("tradedate").to_pylist()))
    print("  snapshot dates", [d.isoformat() for d in md], "requests", t.task("index_weights_monthly", f"RUGBITR5+/{y}"))
    check(len(md) == 12 and len({d.month for d in md}) == 12, "one snapshot per month")
    check(all(d.day <= 12 for d in md), "each is the first snapshot of its month")
    check(set(tm.column("indexid").to_pylist()) == {"RUGBITR5+"}, "indexid")
    check(len(set(keys(tm, ["tradedate", "ticker"]))) == tm.num_rows, "unique (tradedate, ticker)")

    # ── I6 index_calcbase ─────────────────────────────────────────────────────────────────────────────────────────
    print("\n== index_calcbase")
    await t.plan("index_calcbase", indices=["IMOEX"], tickers=["SBER"], years=[PREV_Y])
    await t.run(["index_calcbase"])
    fc = lake / "index_calcbase/idx=IMOEX/member=SBER" / f"{PREV_Y}.parquet"
    tb, mb = read(fc)
    doc = await iss_get(f"{AN}/IMOEX/tickers/SBER", {"from": f"{PREV_Y}-01-01", "till": f"{PREV_Y}-12-31"})
    t.requests += 1
    total = cursor(doc, "ticker")["TOTAL"]
    check(tb.num_rows == total, f"SBER {PREV_Y}: {tb.num_rows} rows == ticker.cursor TOTAL {total}")
    bd = tb.column("tradedate").to_pylist()
    check(bd == sorted(bd) and len(set(bd)) == len(bd), "sorted by date, one row per date")
    check(all(d.year == PREV_Y for d in bd), "dates inside the year")
    sch = {f.name: str(f.type) for f in tb.schema}
    check(sch["num_trades"] == "int64" and sch["ff_factor"] == "double" and sch["tradingsession"] == "int64",
          f"types {sch}")
    # cross-source: the weight of SBER in the calc base == its weight in the daily composition snapshot
    wsnap = {d: w for d, tk, w in zip(tw.column("tradedate").to_pylist(), tw.column("ticker").to_pylist(),
                                       tw.column("weight").to_pylist()) if tk == "SBER"}
    wbase = dict(zip(bd, tb.column("weight").to_pylist()))
    common = [d for d in wsnap if d in wbase]
    check(len(common) >= 15 and all(abs(wsnap[d] - wbase[d]) < 0.011 for d in common),
          f"SBER weight equal in index_weights and index_calcbase on {len(common)} dates")
    if PREV_Y == TODAY.year:
        await t.plan("index_calcbase", indices=["IMOEX"], tickers=["SBER"], years=[PREV_Y], refresh=True)
        await t.run(["index_calcbase"])
        tb2, mb2 = read(fc)
        info = t.task("index_calcbase", f"IMOEX/SBER/{PREV_Y}")
        check(tb2.num_rows == tb.num_rows and mb2["reused_rows"] > 0 and mb2["stored_rows_kept"] == 0
              and info["requests"] <= 2, f"refresh re-run reused {mb2['reused_rows']} rows with {info['requests']} "
                                         f"requests (no stored row missing from the answer)")

    # ── the lake as a whole ───────────────────────────────────────────────────────────────────────────────────────
    print("\n== lake")
    files = list(lake.rglob("*.parquet"))
    empty = [f for f in files if read(f)[0].num_rows == 0]
    check(not empty, f"no empty files ({len(files)} files)")
    con = duckdb.connect()
    for ds, need in [("index_weights", {"idx", "year", "indexid", "ticker", "weight"}),
                     ("index_calcbase", {"idx", "member", "indexid", "ticker", "ff_factor"}),
                     ("index_daily", {"engine", "market", "session", "year", "secid", "close"})]:
        glob = (lake / ds).as_posix() + "/**/*.parquet"
        cols = {r[0] for r in con.execute(f"DESCRIBE SELECT * FROM read_parquet('{glob}', hive_partitioning=true, "
                                          f"union_by_name=true)").fetchall()}
        check(need <= cols, f"DuckDB reads {ds} with hive keys: {sorted(need)}")
    st = {ds: t.statuses(ds) for ds in REGISTRY if ds.startswith("index_")}
    check(all(set(v) <= {"done"} for v in st.values()), f"all tasks done: {st}")

    print("\n== CPU of the lane runs (this process: HTTP + JSON + Arrow + Parquet + SQLite)")
    print(f"  {'datasets':38} {'req':>5} {'rows':>7} {'cpu s':>7} {'wall s':>7} {'cpu ms/req':>10} {'cpu %':>6}")
    for ds, req, nrows, cpu, wall in t.cpu:
        print(f"  {ds[:38]:38} {req:5d} {nrows:7d} {cpu:7.2f} {wall:7.1f} {1000 * cpu / max(req, 1):10.1f} "
              f"{100 * cpu / max(wall, 1e-9):6.1f}")
    req = sum(x[1] for x in t.cpu)
    cpu = sum(x[3] for x in t.cpu)
    wall = sum(x[4] for x in t.cpu)
    print(f"  {'total':38} {req:5d} {sum(x[2] for x in t.cpu):7d} {cpu:7.2f} {wall:7.1f} "
          f"{1000 * cpu / max(req, 1):10.1f} {100 * cpu / max(wall, 1e-9):6.1f}")
    print(f"\nPASS ({t.requests} requests)")


if __name__ == "__main__":
    asyncio.run(main())
