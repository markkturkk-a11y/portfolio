"""Live test of moexdata/datasets/money_fx.py (plain script: exit code 0 = pass).

Plans and runs a few real tasks of every dataset of the module on a scratch root and checks the written Parquet:
row counts against cursors and other ISS sources, types, key uniqueness, date ranges, the incremental refresh and
the compatibility with the daily job (daily.py passes start=<month start>, end=<D> and requeues by itself).
The review checks (test_review_*) take other dates and instruments: first days of each history, weekends, a series
that died mid-year, the month-level tail, the row-level tail guard, idempotent re-runs of closed periods.
The second review (test_review2_*): New-Year days and a working Saturday against the RUSFAR calendar, the third free
SPFI curve on holidays, the GC OHLC=1 break of 2021-02, the full-page blind spot of the candle pagination, CNY/RUB
indicatives, SRATE_USD_ON, COTF/CNY; the source gap SPFI 2022-05-16 lands in the file metadata.
The third review (test_review3_*): offline checks of its fixes (the plan's own refresh requeues with fresh params in
one transaction; `start` gives a never-planned series of a started dataset its whole history; today is no source gap),
then RUSFARUSD's last days and a weekday without a RUSFAR fixing (2022-12), RUONIA across the SPFI method break, the
term series SRATE_USD_1W, KZT/RUB across the mc time change, COTF/EUR re-run, GYRP (CNY GC, negative rates).
About 290 requests to iss.moex.com at <= 2 req/s (~5 minutes).

    MOEXDATA_TEST_ROOT=<scratch dir> python moex_data/tests/test_money_fx.py
    MONEYFX_TESTS=review_rusfar,review_candles python ...      only the named tests (names without the test_ prefix)
The root is wiped at start; the default is <tmp>/moexdata_test_money_fx. The real data root is refused, and so is
a directory whose lake/ holds datasets of other modules (a real root by mistake).
"""
from __future__ import annotations

import asyncio
import datetime as dt
import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from moexdata import daily
from moexdata.blocks import cursor, rows
from moexdata.config import paths as get_paths
from moexdata.datasets import REGISTRY, Ctx
from moexdata.datasets import money_fx as mf
from moexdata.http import Client
from moexdata.state import State, Task
from moexdata.store import read_meta

ROOT = Path(os.environ.get("MOEXDATA_TEST_ROOT") or Path(tempfile.gettempdir()) / "moexdata_test_money_fx")
if ROOT.resolve().as_posix().lower().startswith("d:/moex_data"):
    sys.exit("refusing to run on the real data root")

NAMES = ["rusfar_attributes", "sdfi_curves_list", "rusfar_stats", "sdfi_curves", "fixing_stats", "indicative_rates",
         "otcindices", "money_candles"]
CHECKS = {"n": 0}


def check(cond, msg: str) -> None:
    CHECKS["n"] += 1
    if not cond:
        raise AssertionError(msg)


def read(path: Path) -> pa.Table:
    check(path.exists(), f"missing file {path}")
    return pq.ParquetFile(path).read()


def unique(t: pa.Table, cols: list[str]) -> bool:
    return t.group_by(cols).aggregate([]).num_rows == t.num_rows


def d(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def raises_incomplete(fn) -> bool:
    try:
        fn()
    except mf.IncompleteData:
        return True
    return False


def _wipe_root() -> None:
    """rmtree only a scratch root: never a drive/home dir, never a lake with datasets of other modules."""
    r = ROOT.resolve()
    if len(r.parts) <= 2 or r == Path.home().resolve():
        sys.exit(f"refusing to wipe {r}")
    lake = r / "lake"
    other = sorted(p.name for p in lake.iterdir() if p.is_dir() and p.name not in set(NAMES) | {"candles"}) \
        if lake.is_dir() else []
    if other:
        sys.exit(f"refusing to wipe {r}: its lake holds other datasets {other[:5]} (not a test root)")
    shutil.rmtree(r)


class Env:
    def __init__(self):
        if ROOT.exists():
            _wipe_root()
        self.paths = get_paths(ROOT)
        self.state = State(self.paths.state / "tasks.sqlite")
        self.client = Client("iss", rate=2)
        self.extra_requests = 0

    def ctx(self) -> Ctx:
        return Ctx(self.paths, self.state, {"iss": self.client})

    async def plan(self, name: str, **opts):
        ctx = self.ctx()
        tasks = await REGISTRY[name].plan(ctx, **opts)
        self.state.add(tasks)
        return tasks, ctx.requests

    def status(self, name: str, key: str) -> tuple[str, dict]:
        r = self.state.db.execute("SELECT status, params FROM tasks WHERE dataset=? AND key=?", (name, key)).fetchone()
        check(r is not None, f"task {name} {key} not in the queue")
        return r[0], json.loads(r[1])

    async def run(self, name: str, key: str) -> tuple[int, int]:
        _, params = self.status(name, key)
        t = Task(name, key, "iss", 0, params)
        ctx = self.ctx()
        n = await REGISTRY[name].run(ctx, t)
        self.state.done(t, n, ctx.requests)
        return n, ctx.requests

    async def get(self, path: str, params: dict | None = None) -> dict:
        self.extra_requests += 1
        return await self.client.get(path, params)

    def set_params(self, name: str, key: str, **upd) -> None:
        _, params = self.status(name, key)
        self.state.db.execute("UPDATE tasks SET params=? WHERE dataset=? AND key=?",
                              (json.dumps({**params, **upd}), name, key))


# ── tests ──────────────────────────────────────────────────────────────────────────────────────────────────────────
def test_registry():
    """Names the daily job looks for; the CBR snapshot belongs to forward.py (fwd_cbr), not to this module."""
    check(all(n in REGISTRY for n in NAMES), f"registered: {[n for n in NAMES if n not in REGISTRY]} missing")
    check(all(REGISTRY[n].lane == "iss" for n in NAMES), "all on lane iss")
    check("cbr_rates" not in REGISTRY, "no duplicate of fwd_cbr")
    items = {it.id: it for it in daily.ITEMS}
    money = set(items["money"].datasets)
    check({"rusfar_stats", "sdfi_curves", "fixing_stats", "indicative_rates", "otcindices", "money_candles"} <= money,
          f"daily 'money' item covers the period datasets: {money}")
    check("sdfi_curves_list" in items["sdfi_list"].datasets, "weekly sdfi_list covers sdfi_curves_list")
    print("  registry / daily.py names: ok")


def test_snapshots_via_cli(env: Env):
    """plan + run through the real CLI / lane runner (lock file, claim, done)."""
    py = sys.executable
    base = [py, "-m", "moexdata", "--root", str(ROOT)]
    for ds in ("rusfar_attributes", "sdfi_curves_list"):
        subprocess.run(base + ["plan", ds], check=True, capture_output=True)
        subprocess.run(base + ["plan", ds], check=True, capture_output=True)       # same day: no second task
    r = subprocess.run(base + ["run", "--lane", "iss", "--dataset", "rusfar_attributes,sdfi_curves_list",
                               "--rate", "2", "--workers", "1"], capture_output=True, text=True)
    check(r.returncode == 0, f"lane run failed: {r.stderr[-2000:]}")
    st = {(ds, s): n for _, ds, s, n, *_ in env.state.summary()}
    check(st.get(("rusfar_attributes", "done")) == 1 and st.get(("sdfi_curves_list", "done")) == 1, f"status {st}")
    day = mf.today_msk()
    a = read(env.paths.lake / "rusfar_attributes" / f"year={day.year}" / f"{day.isoformat()}.parquet")
    check(a.num_rows >= 20 and unique(a, ["secid"]), "rusfar_attributes: >= 20 unique secids")
    check({"RF-MAIN", "RF-RT", "RF-N"} <= set(a.column("calcmode").to_pylist()), "calcmode values")
    check(a.schema.field("snapshot_date").type == pa.date32() and
          set(a.column("snapshot_date").to_pylist()) == {day}, "snapshot_date = plan date")
    c = read(env.paths.lake / "sdfi_curves_list" / f"year={day.year}" / f"{day.isoformat()}.parquet")
    check(c.num_rows >= 70 and unique(c, ["curveid"]), "sdfi_curves_list: >= 70 unique curves")
    check(set(mf.SDFI_ORDER) <= set(c.column("curveid").to_pylist()), "the free curves are listed")
    check(c.schema.field("date_from").type == pa.date32(), "date_from is date32")
    print("  snapshots via CLI: ok")


async def test_rusfar_stats(env: Env):
    # `start` selects periods, it never cuts one: the September task starts at the month start
    tasks, req = await env.plan("rusfar_stats", start="2026-09-03", end="2026-09-05")
    check([t.key for t in tasks] == ["2026-09"] and req == 1, f"rusfar_stats plan {[t.key for t in tasks]} {req}")
    check(tasks[0].p["lo"] == "2021-01-25" and tasks[0].p["hi"] == "2026-09-05", f"params {tasks[0].p}")
    check(1e9 <= tasks[0].priority < 2e9, "rusfar_stats is phase 1")
    n, req = await env.run("rusfar_stats", "2026-09")
    check(req == 6, f"one request per calendar day 1..5 + the RUSFAR trading calendar, got {req}")
    f = env.paths.lake / "rusfar_stats" / "year=2026" / "2026-09.parquet"
    t = read(f)
    check(t.num_rows == n and n >= 20, f"rows {t.num_rows} / {n}")
    check(unique(t, ["tradedate", "secid"]), "unique (tradedate, secid)")
    dates = sorted(set(t.column("tradedate").to_pylist()))
    check(dates == [dt.date(2026, 9, x) for x in (1, 2, 3, 4)], f"trading days {dates}")
    check(t.schema.field("numtrades").type == pa.int64() and t.schema.field("vol").type == pa.float64(), "types")
    # other source: RUSFAR daily history VALUE == Vol of the calculation (ISS_API §8.7 #75 / research money_fx §3.5)
    doc = await env.get("/history/engines/stock/markets/index/securities/RUSFAR",
                        {"from": "2026-09-01", "till": "2026-09-05"})
    hist = {r["TRADEDATE"]: r["VALUE"] for r in rows(doc, "history")}
    stat = {r["tradedate"].isoformat(): r["vol"] for r in t.to_pylist() if r["secid"] == "RUSFAR"}
    check(len(hist) == 4 and all(abs(hist[k] - stat[k]) < 1 for k in hist), f"RUSFAR VALUE {hist} vs Vol {stat}")
    meta = read_meta(f)
    check(meta.get("dataset") == "rusfar_stats" and meta.get("rows") == n, f"metadata {meta}")
    check(meta.get("missing_trading_days") == [], f"every RUSFAR trading day has stats: {meta}")
    # daily.py style plan (start=month start, end=D): no side effect on the queue (daily requeues by itself)
    await env.plan("rusfar_stats", start="2026-09-01", end="2026-09-05")
    check(env.status("rusfar_stats", "2026-09")[0] == "done", "plan with `end` does not requeue")
    # manual daily increment (plan without end): the open month is requeued and its params refreshed (hi -> None)
    await env.plan("rusfar_stats", start="2026-08-01")
    st, params = env.status("rusfar_stats", "2026-09")
    check(st == "pending" and params["hi"] is None, f"open month requeued with fresh params: {st} {params}")
    check(env.status("rusfar_stats", "2026-08")[0] == "pending", "new August task added by the plan")
    print(f"  rusfar_stats: ok ({n} rows)")


async def test_sdfi(env: Env):
    tasks, req = await env.plan("sdfi_curves", curves=["RUB-FWC-KEYRTE", "RUB-OIS-RUONIA"], start="2025-09-18",
                                end="2025-09-23")
    check([t.key for t in tasks] == ["RUB-FWC-KEYRTE/2025-09"], f"only the free curve planned: {tasks}")
    check(req == 3, f"list + 2 probes, got {req}")
    acc = env.state.kv_get(mf.KV_SDFI)
    check(acc["RUB-FWC-KEYRTE"]["free"] and not acc["RUB-OIS-RUONIA"]["free"], f"access cache {acc}")
    n, req = await env.run("sdfi_curves", "RUB-FWC-KEYRTE/2025-09")
    check(req == 24, f"one request per calendar day 1..23 + the RUSFAR trading calendar, got {req}")
    f = env.paths.lake / "sdfi_curves" / "curveid=RUB-FWC-KEYRTE" / "year=2025" / "2025-09.parquet"
    t = read(f)
    check(read_meta(f).get("missing_trading_days") == [], f"no trading day without a curve: {read_meta(f)}")
    check(t.num_rows == n and unique(t, ["tradedate", "calctime", "tenor"]), "unique (tradedate, calctime, tenor)")
    by_day: dict = {}
    for r in t.to_pylist():
        by_day.setdefault(r["tradedate"], []).append(r)
    weekdays = {dt.date(2025, 9, x) for x in range(1, 24) if dt.date(2025, 9, x).weekday() < 5}
    check(weekdays <= set(by_day) and min(by_day) >= dt.date(2025, 9, 1) and max(by_day) <= dt.date(2025, 9, 23),
          f"every weekday 1..23 present: {sorted(by_day)}")
    # the curve is sometimes calculated on weekends (2025-09-06/07, 13/14 -- not 20/21): why every calendar day
    check({dt.date(2025, 9, 6), dt.date(2025, 9, 13)} <= set(by_day), "weekend calculations are collected")
    for day, rs in by_day.items():
        times = {r["calctime"] for r in rs}
        vals = [r["value"] for r in rs if r["value"]]
        if day < dt.date(2025, 9, 22):     # method break 2025-09-22 (ISS_API §8.8 #86)
            check(times == {"23:59:00"} and max(vals) > 1, f"{day}: old method (percent, 23:59) {times}")
        else:
            check(times == {"16:00:00", "18:00:00"} and max(vals) < 1, f"{day}: new method (fraction) {times}")
    check(t.schema.field("tenordate").type == pa.date32() and t.schema.field("calctime").type == pa.string(), "types")
    # the access cache: a second plan probes nothing
    _, req = await env.plan("sdfi_curves", curves=["RUB-FWC-KEYRTE", "RUB-OIS-RUONIA"], start="2026-09-01",
                            end="2026-09-05")
    check(req == 1, f"cached access: only the list request, got {req}")
    print(f"  sdfi_curves: ok ({n} rows)")


async def test_fixing(env: Env):
    # discovery, narrowed to the last months (the full walk samples one date per month since 2013-03)
    today = mf.today_msk()
    y, m = (today.year, today.month - 2) if today.month > 2 else (today.year - 1, today.month + 10)
    env.state.kv_set(mf.KV_FIX_SAMPLED, f"{y:04d}-{m:02d}")
    ctx = env.ctx()
    seen = await mf.fixing_discover(ctx)
    check("SRATE_CNY_ON" in seen and 3 <= ctx.requests <= 12, f"discovery {seen} ({ctx.requests} requests)")
    check(env.state.kv_get(mf.KV_FIX_SAMPLED) >= f"{y:04d}-{m:02d}", "sampled month advanced")
    check(mf._sample_days(2013, 3, dt.date(2013, 3, 12), dt.date(2026, 1, 1))[0] == dt.date(2013, 3, 12),
          "sampling starts at the series start")

    tasks, req = await env.plan("fixing_stats", secids=["SRATE_CNY_ON", "USDFIXME"])
    keys = {t.key: t for t in tasks}
    check(req == 2, f"one dates request per series, got {req}")
    check({f"USDFIXME/{y}" for y in range(2013, 2025)} <= set(keys) and "USDFIXME/2025" not in keys, "USDFIXME years")
    check({f"SRATE_CNY_ON/{y}" for y in range(2014, today.year + 1)} <= set(keys), "SRATE_CNY_ON years")
    check(keys["SRATE_CNY_ON/2014"].priority < 2e9 <= 4e9 <= keys["USDFIXME/2024"].priority < 5e9,
          "SRATE phase 1, FIXME phase 4")
    n1, _ = await env.run("fixing_stats", "SRATE_CNY_ON/2014")
    n2, _ = await env.run("fixing_stats", "USDFIXME/2024")
    s = read(env.paths.lake / "fixing_stats" / "secid=SRATE_CNY_ON" / "2014.parquet")
    u = read(env.paths.lake / "fixing_stats" / "secid=USDFIXME" / "2024.parquet")
    for t, sec, lo, hi in ((s, "SRATE_CNY_ON", "2014-10-20", "2014-12-31"), (u, "USDFIXME", "2024-01-01",
                                                                                "2024-06-11")):
        doc = await env.get(f"{mf.FIX_PATH}/{sec}", {"from": lo, "till": hi})
        total = cursor(doc, "history")["TOTAL"]
        check(t.num_rows == total, f"{sec}: {t.num_rows} rows vs cursor TOTAL {total}")
        check(unique(t, ["tradedate"]) and set(t.column("secid").to_pylist()) == {sec}, f"{sec}: unique dates")
        dd = t.column("tradedate").to_pylist()
        check(min(dd) >= d(lo) and max(dd) <= d(hi), f"{sec}: dates {min(dd)}..{max(dd)}")
    check(n1 == s.num_rows and n2 == u.num_rows, "returned rows = file rows")
    check("rateprc" in s.column_names and s.column("rateprc").null_count == 0, "SRATE carries rateprc (% p.a.)")
    check(max(u.column("tradedate").to_pylist()) == dt.date(2024, 6, 11), "USDFIXME ends 2024-06-11")
    doc = await env.get(mf.FIX_PATH, {"date": "2024-06-10"})      # other source: the per-date answer
    per_date = {r["secid"]: r["rate"] for r in rows(doc, "history")}
    mine = {r["tradedate"]: r["rate"] for r in u.to_pylist()}
    check(per_date["USDFIXME"] == mine[dt.date(2024, 6, 10)], "per-series == per-date value")
    print(f"  fixing_stats: ok ({n1}+{n2} rows, discovery {len(seen)} series)")


async def test_indicative(env: Env):
    tasks, req = await env.plan("indicative_rates", pairs=["USD/RUB", "UAH/RUB"])
    keys = {t.key for t in tasks}
    today = mf.today_msk()
    check(req == 1 and {f"USD/RUB/{y}" for y in range(2013, today.year + 1)} <= keys, "USD/RUB years")
    check({f"UAH/RUB/{y}" for y in range(2013, 2023)} == {k for k in keys if k.startswith("UAH")}, "UAH/RUB years")
    y = today.year
    n, req1 = await env.run("indicative_rates", f"USD/RUB/{y}")
    await env.run("indicative_rates", "UAH/RUB/2022")
    f = env.paths.lake / "indicative_rates" / "pair=USD_RUB" / f"{y}.parquet"
    t = read(f)
    doc = await env.get(f"{mf.IND_PATH}/USD/RUB", {"from": f"{y}-01-01", "till": today.isoformat()})
    total = cursor(doc, "securities")["TOTAL"]
    check(t.num_rows == n == total, f"USD/RUB {y}: {t.num_rows} rows vs TOTAL {total}")
    check(unique(t, ["tradedate", "tradetime", "clearing"]), "unique (tradedate, tradetime, clearing)")
    check(set(t.column("clearing").to_pylist()) <= {"tc", "mc"}, "clearing tc/mc")
    check(t.schema.field("tradetime").type == pa.string() and t.schema.field("rate").type == pa.float64(), "types")
    ua = read(env.paths.lake / "indicative_rates" / "pair=UAH_RUB" / "2022.parquet")
    check(max(ua.column("tradedate").to_pylist()) == dt.date(2022, 3, 14), "UAH/RUB closed 2022-03-14")
    # other source: since 2024-06-13 FIXI USDFIXME == indicative USD/RUB mc (ISS_API §12)
    doc = await env.get("/history/engines/currency/markets/index/securities/USDFIXME",
                        {"from": f"{y}-09-15", "till": f"{y}-09-25"})
    fixi = {r["TRADEDATE"]: r["CLOSE"] for r in rows(doc, "history")}
    mc = {r["tradedate"].isoformat(): r["rate"] for r in t.to_pylist() if r["clearing"] == "mc"}
    common = [k for k in fixi if k in mc]
    check(len(common) >= 5 and all(abs(fixi[k] - mc[k]) < 1e-9 for k in common), f"FIXI {fixi} vs mc {mc}")
    # incremental refresh of the open year: only the tail is fetched, the file content is unchanged
    before = t.sort_by([("tradedate", "ascending"), ("clearing", "ascending")])
    n2, req2 = await env.run("indicative_rates", f"USD/RUB/{y}")
    after = read(f).sort_by([("tradedate", "ascending"), ("clearing", "ascending")])
    check(req2 == 1 and req1 > 1, f"tail refresh: {req1} requests first, {req2} on refresh")
    check(after.num_rows == before.num_rows and after.column("rate").equals(before.column("rate")),
          "refresh keeps the same rows")
    # the guard: a refreshed tail that lost a stored day -- or one clearing of a day -- is rejected (offline)
    stored = read(f).replace_schema_metadata(None)
    tail = mf._Tail(f, "tradedate", dt.date(y, 1, 1), today, today, today, keys=("clearing",))
    days = {g[0] for g in tail.guard}
    check(bool(days) and tail.start <= min(days) and tail.old is not None, "tail window has stored days")
    newest = max(days)
    sc = stored.column("tradedate")
    win = stored.filter(pc.greater_equal(sc, pa.scalar(tail.start, pa.date32())))
    part = stored.filter(pc.and_(pc.greater_equal(sc, pa.scalar(tail.start, pa.date32())),
                                 pc.less(sc, pa.scalar(newest, pa.date32()))))
    check(raises_incomplete(lambda: tail.merge(part, "guard test")), "a tail without the newest stored day is rejected")
    wc = win.column("clearing")
    no_mc = win.filter(pc.invert(pc.and_(pc.equal(win.column("tradedate"), pa.scalar(min(days), pa.date32())),
                                         pc.equal(wc, "mc"))))
    check(no_mc.num_rows == win.num_rows - 1 and raises_incomplete(lambda: tail.merge(no_mc, "guard test")),
          "a tail that lost the mc row of a stored day is rejected")
    full = tail.merge(win, "guard ok")
    check(full.num_rows == stored.num_rows, "tail merge with the complete tail keeps every row")
    # a window that ends before the newest stored day (daily.py hi=D): rows after hi are kept, not guarded
    hi = newest - dt.timedelta(days=3)
    tail = mf._Tail(f, "tradedate", dt.date(y, 1, 1), hi, today, today, keys=("clearing",))
    check(max(g[0] for g in tail.guard) <= hi and tail.start <= hi, f"guard inside [start, hi]: {tail.start}..{hi}")
    new = stored.filter(pc.and_(pc.greater_equal(sc, pa.scalar(tail.start, pa.date32())),
                                pc.less_equal(sc, pa.scalar(hi, pa.date32()))))
    merged = tail.merge(new, "window")
    check(merged.num_rows == stored.num_rows and
          merged.column("tradedate").to_pylist() == sorted(merged.column("tradedate").to_pylist()),
          "rows after hi kept, result sorted")
    print(f"  indicative_rates: ok ({n} rows; refresh {req2} request)")


async def test_daily_compat(env: Env):
    """What daily.py does for the 'money' item: plan(start=<month start of lo>, end=D), period of each task from
    task_period(), requeue/replace params. A year task first run from such params must still cover the whole year."""
    today = mf.today_msk()
    D = today - dt.timedelta(days=1)
    lo = D - dt.timedelta(days=3)
    opts = {"start": lo.replace(day=1).isoformat(), "end": D.isoformat()}
    before = env.state.db.execute("SELECT dataset, key, status, params FROM tasks ORDER BY 1, 2").fetchall()
    for name in ("fixing_stats", "indicative_rates", "otcindices"):
        ctx = env.ctx()
        tasks = await daily._call_plan(REGISTRY[name], ctx, dict(opts, **({"secids": ["SRATE_CNY_ON"]}
                                                                           if name == "fixing_stats" else {})))
        per = {t.key: daily.task_period(t.key, t.p) for t in tasks}
        inwin = [k for k, p in per.items() if p and p[0] <= D and p[1] >= lo]
        if name == "otcindices":
            check(not inwin and all(p for p in per.values()), f"otcindices: archive never in the window {per}")
            continue
        check(inwin and all(k.endswith(f"/{today.year}") or k.endswith(f"/{today.year - 1}") for k in inwin),
              f"{name}: only the current year in the window: {inwin}")
        for t in tasks:
            if t.key in inwin:
                check(t.p["hi"] == D.isoformat() and d(t.p["lo"]) < dt.date(today.year, 1, 1),
                      f"{name} {t.key}: hi = D, lo = series start (not the window start): {t.p}")
    after = env.state.db.execute("SELECT dataset, key, status, params FROM tasks ORDER BY 1, 2").fetchall()
    check(before == after, "plans called like daily.py leave the queue untouched")
    print("  daily.py compatibility: ok")


async def test_otc(env: Env):
    tasks, req = await env.plan("otcindices")
    keys = {t.key for t in tasks}
    check(req == 1 and keys == {f"{b}/{s}" for b in ("COTF", "COTR")
                                for s in ("USDRUBTOMOTC", "EURRUBTOMOTC", "CNYRUBTOMOTC")}, f"otc tasks {keys}")
    n, _ = await env.run("otcindices", "COTF/USDRUBTOMOTC")
    t = read(env.paths.lake / "otcindices" / "board=COTF" / "USDRUBTOMOTC.parquet")
    doc = await env.get(mf.OTC_LISTING, {"limit": 1000})
    lst = {(r["BOARDID"], r["SECID"]): r for r in rows(doc, "securities")}["COTF", "USDRUBTOMOTC"]
    dd = t.column("tradedate").to_pylist()
    check(t.num_rows == n and unique(t, ["tradedate"]), "unique tradedate")
    check(min(dd).isoformat() == lst["history_from"] and max(dd).isoformat() == lst["history_till"],
          f"range {min(dd)}..{max(dd)} vs listing {lst['history_from']}..{lst['history_till']}")
    check(pc.min(t.column("low")).as_py() > 50 and pc.max(t.column("high")).as_py() < 150, "USD/RUB level sane")
    print(f"  otcindices: ok ({n} rows)")


async def test_candles(env: Env):
    tasks, req = await env.plan("money_candles", groups=["gcc"], only=["GCRP:RU000A0JW4Z1"], start="2016-01-01",
                                end="2016-12-31")
    keys = sorted(t.key for t in tasks)
    check(req == 1 and keys == [f"stock/gcc/GCRP/RU000A0JW4Z1/{iv}/2016" for iv in (1, 24, 60)], f"gcc {keys}")
    pr = {int(t.key.split("/")[-2]): t.priority for t in tasks}
    check(1e9 <= pr[1] < 2e9 <= pr[60] < pr[24] < 3e9, f"GC O/N 1 min phase 1 (M1), 60/24 phase 2 (like S4/B8): {pr}")
    tasks, req = await env.plan("money_candles", groups=["rusfar"], only=["RUSFARN", "RUSFARRT", "RUSFAR"])
    keys = {t.key for t in tasks}
    today = mf.today_msk()
    check(req == 4, f"index listing + 3 candleborders, got {req}")
    check({f"stock/index/ALL/RUSFARRT/1/{y}" for y in range(2020, today.year + 1)} <= keys, "RUSFARRT years")
    check({f"stock/index/ALL/RUSFARN/1/{y}" for y in range(2025, today.year + 1)} <= keys, "RUSFARN years")
    check(not any("/RUSFAR/" in k for k in keys), "RUSFAR itself has no 1-min candles")
    pr = {t.key: t.priority for t in tasks}
    check(pr["stock/index/ALL/RUSFARRT/1/2025"] < pr["stock/index/ALL/RUSFARN/1/2025"], "T1 RT before N")

    n60, _ = await env.run("money_candles", "stock/gcc/GCRP/RU000A0JW4Z1/60/2016")
    n24, _ = await env.run("money_candles", "stock/gcc/GCRP/RU000A0JW4Z1/24/2016")
    base = env.paths.lake / "candles"
    c60 = read(base / "interval=60" / "engine=stock" / "market=gcc" / "board=GCRP" / "secid=RU000A0JW4Z1" / "2016.parquet")
    c24 = read(base / "interval=24" / "engine=stock" / "market=gcc" / "board=GCRP" / "secid=RU000A0JW4Z1" / "2016.parquet")
    check(c60.num_rows == n60 and unique(c60, ["begin"]) and c60.schema.field("begin").type == pa.timestamp("ms"),
          "60-min unique begin, timestamp[ms]")
    yrs = {b.year for b in c60.column("begin").to_pylist()}
    check(yrs == {2016} and min(c60.column("begin").to_pylist()) >= dt.datetime(2016, 2, 29), f"years {yrs}")
    check(read_meta(base / "interval=60" / "engine=stock" / "market=gcc" / "board=GCRP" / "secid=RU000A0JW4Z1" /
                    "2016.parquet").get("dataset") == "money_candles", "file metadata names the dataset")
    # other source: Σ 60-min value per day == daily candle value == history VALUE (GC: value == volume, RUB)
    doc = await env.get("/history/engines/stock/markets/gcc/boards/GCRP/securities/RU000A0JW4Z1",
                        {"from": "2016-03-01", "till": "2016-03-04"})
    hist = {d(r["TRADEDATE"]): r["VALUE"] for r in rows(doc, "history")}
    s60: dict = {}
    for r in c60.to_pylist():
        s60[r["begin"].date()] = s60.get(r["begin"].date(), 0) + (r["value"] or 0)
    day = {r["begin"].date(): r["value"] for r in c24.to_pylist()}
    check(len(hist) >= 3, f"history rows {hist}")
    for k, v in hist.items():
        check(abs(s60[k] - v) <= 1e-6 * v and abs(day[k] - v) <= 1e-6 * v, f"{k}: 60m {s60[k]} day {day[k]} hist {v}")
    n1, req = await env.run("money_candles", "stock/index/ALL/RUSFARN/1/2025")
    c1 = read(base / "interval=1" / "engine=stock" / "market=index" / "board=ALL" / "secid=RUSFARN" / "2025.parquet")
    b = c1.column("begin").to_pylist()
    check(c1.num_rows == n1 and unique(c1, ["begin"]) and min(b) >= dt.datetime(2025, 6, 23), "RUSFARN 1-min")
    check(req == n1 // mf.CANDLE_PAGE + 1, f"pages {req} for {n1} bars")
    print(f"  money_candles: ok (60m {n60}, day {n24}, RUSFARN 1m {n1})")


# ── review checks: other dates / instruments, edge cases ────────────────────────────────────────────────────────────
def no_meta(t: pa.Table) -> pa.Table:
    return t.replace_schema_metadata(None)


async def test_review_rusfar(env: Env):
    """First month of the series (from 2021-01-25): weekend days are empty, RUSFARUSD was still calculated, days
    equal the RUSFAR daily history; a closed month re-runs in full into an identical table; the tail guard works on
    (tradedate, secid), so a day that comes back without one of its secids is rejected."""
    tasks, req = await env.plan("rusfar_stats", start="2021-01-01", end="2021-01-31")
    check([t.key for t in tasks] == ["2021-01"] and req == 1, f"first month only: {[t.key for t in tasks]}")
    check(tasks[0].p["lo"] == "2021-01-25" and tasks[0].p["hi"] == "2021-01-31", f"params {tasks[0].p}")
    n, req = await env.run("rusfar_stats", "2021-01")
    check(req == 8, f"one request per calendar day 25..31 + the trading calendar, got {req}")
    f = env.paths.lake / "rusfar_stats" / "year=2021" / "2021-01.parquet"
    t = read(f)
    dates = sorted(set(t.column("tradedate").to_pylist()))
    check(dates == [dt.date(2021, 1, x) for x in range(25, 30)], f"Mon-Fri only, weekend 30/31 empty: {dates}")
    check("RUSFARUSD" in set(t.column("secid").to_pylist()), "RUSFARUSD calculated in 2021")
    check(unique(t, ["tradedate", "secid"]) and t.num_rows == n, "unique (tradedate, secid)")
    doc = await env.get("/history/engines/stock/markets/index/securities/RUSFAR",
                        {"from": "2021-01-25", "till": "2021-01-31"})
    hist = {d(r["TRADEDATE"]): r["VALUE"] for r in rows(doc, "history")}
    stat = {r["tradedate"]: r["vol"] for r in t.to_pylist() if r["secid"] == "RUSFAR"}
    check(set(hist) == set(dates) == set(stat), f"days == RUSFAR history days {sorted(hist)}")
    check(all(v is None or abs(v - stat[k]) < 1 for k, v in hist.items()), f"VALUE {hist} vs vol {stat}")
    # idempotent: a closed period is fetched in full again and rewrites the same table
    n2, req2 = await env.run("rusfar_stats", "2021-01")
    check(req2 == 8 and n2 == n and no_meta(read(f)).equals(no_meta(t)), "closed month re-run -> identical table")
    # tail guard on (tradedate, secid): offline, the stored file as the "refetch"
    today = mf.today_msk()
    tail = mf._Tail(f, "tradedate", dt.date(2021, 1, 25), dt.date(2021, 1, 31), today, today, keys=("secid",))
    stored = no_meta(read(f))
    check(tail.start == dt.date(2021, 1, 25) and len(tail.guard) == n, f"guard = every stored row {len(tail.guard)}")
    minus = stored.filter(pc.not_equal(stored.column("secid"), "RUSFARUSD"))
    check(raises_incomplete(lambda: tail.merge(minus, "guard")), "a day that lost a secid is rejected")
    check(tail.merge(stored, "ok").num_rows == n, "complete refetch accepted")
    print(f"  review rusfar_stats 2021-01: ok ({n} rows)")


async def test_review_sdfi(env: Env):
    """RUB-DSC-CSARUB (not covered above), first month 2022-05 (from 05-12): old method (23:59, percent); then the
    month-level tail: the same task made 'open' refetches only its last 6 days and rewrites an identical table."""
    tasks, req = await env.plan("sdfi_curves", curves=["RUB-DSC-CSARUB"], start="2022-05-01", end="2022-05-31")
    check([t.key for t in tasks] == ["RUB-DSC-CSARUB/2022-05"], f"first month: {[t.key for t in tasks]}")
    check(tasks[0].p["lo"] == "2022-05-12" and req <= 2, f"params {tasks[0].p}, {req} requests")
    n, req = await env.run("sdfi_curves", "RUB-DSC-CSARUB/2022-05")
    # 20 calendar days + the RUSFAR calendar + one more ask of 2022-05-16 (a trading day without a curve at the source)
    check(req == 22, f"one request per calendar day 12..31 + calendar + 1 re-ask, got {req}")
    f = env.paths.lake / "sdfi_curves" / "curveid=RUB-DSC-CSARUB" / "year=2022" / "2022-05.parquet"
    t = read(f)
    dates = set(t.column("tradedate").to_pylist())
    wd = {dt.date(2022, 5, x) for x in range(12, 32) if dt.date(2022, 5, x).weekday() < 5}
    check(min(dates) >= dt.date(2022, 5, 12) and max(dates) <= dt.date(2022, 5, 31), f"range {sorted(dates)}")
    check(wd - dates == {dt.date(2022, 5, 16)}, f"weekdays missing: {sorted(wd - dates)}")
    check(read_meta(f).get("missing_trading_days") == ["2022-05-16"], f"source gap noted: {read_meta(f)}")
    check(unique(t, ["tradedate", "calctime", "tenor"]) and set(t.column("curveid").to_pylist()) == {"RUB-DSC-CSARUB"},
          "unique (tradedate, calctime, tenor), one curve")
    check(set(t.column("calctime").to_pylist()) == {"23:59:00"} and pc.max(t.column("value")).as_py() > 1,
          "before the 2025-09-22 break: one calculation 23:59, value in percent")
    today = mf.today_msk()
    env.set_params("sdfi_curves", "RUB-DSC-CSARUB/2022-05", period_end=today.isoformat())     # pretend open
    n2, req2 = await env.run("sdfi_curves", "RUB-DSC-CSARUB/2022-05")
    newest = max(dates)
    check(req2 == (dt.date(2022, 5, 31) - (newest - dt.timedelta(days=mf.OVERLAP_DAYS))).days + 2,
          f"month tail: {req2} requests from {newest} - {mf.OVERLAP_DAYS} days (+ calendar)")
    check(n2 == n and no_meta(read(f)).equals(no_meta(t)), "month tail merge -> identical table")
    check(read_meta(f).get("missing_trading_days") == ["2022-05-16"], "the gap note outside the tail is kept")
    print(f"  review sdfi_curves CSARUB 2022-05: ok ({n} rows, tail {req2} requests)")


async def test_review_fixing(env: Env):
    """USDFIXME first year (from 2013-03-12) against the cursor and the per-date answer, idempotent re-run;
    CNYFIXME died mid-year (2025-04-07); a dead series cached > recheck_days ago gets its dates re-read."""
    tasks, req = await env.plan("fixing_stats", secids=["USDFIXME", "CNYFIXME"])
    keys = {t.key: t for t in tasks}
    check(req <= 2 and "USDFIXME/2013" in keys and "CNYFIXME/2025" in keys and "CNYFIXME/2026" not in keys,
          f"years {sorted(keys)}")
    check(keys["CNYFIXME/2025"].p["period_end"] == "2025-04-07", f"dead series ends at its till {keys['CNYFIXME/2025'].p}")
    n1, r1 = await env.run("fixing_stats", "USDFIXME/2013")
    u = read(env.paths.lake / "fixing_stats" / "secid=USDFIXME" / "2013.parquet")
    doc = await env.get(f"{mf.FIX_PATH}/USDFIXME", {"from": "2013-03-01", "till": "2013-12-31"})
    check(u.num_rows == n1 == cursor(doc, "history")["TOTAL"] and r1 == -(-n1 // 100),
          f"USDFIXME 2013: {n1} rows / TOTAL {cursor(doc, 'history')['TOTAL']}, {r1} pages")
    check(min(u.column("tradedate").to_pylist()) == dt.date(2013, 3, 12) and unique(u, ["tradedate"]), "first day")
    doc = await env.get(mf.FIX_PATH, {"date": "2013-03-12"})
    per_date = {r["secid"]: r["rate"] for r in rows(doc, "history")}
    check(per_date.get("USDFIXME") == u.to_pylist()[0]["rate"], f"per-date {per_date.get('USDFIXME')}")
    n2, _ = await env.run("fixing_stats", "USDFIXME/2013")
    check(n2 == n1 and no_meta(read(env.paths.lake / "fixing_stats" / "secid=USDFIXME" / "2013.parquet")).equals(
        no_meta(u)), "closed year re-run -> identical table")
    n3, _ = await env.run("fixing_stats", "CNYFIXME/2025")
    c = read(env.paths.lake / "fixing_stats" / "secid=CNYFIXME" / "2025.parquet")
    doc = await env.get(f"{mf.FIX_PATH}/CNYFIXME", {"from": "2025-01-01", "till": "2025-12-31"})
    check(c.num_rows == n3 == cursor(doc, "history")["TOTAL"] and
          max(c.column("tradedate").to_pylist()) == dt.date(2025, 4, 7), f"CNYFIXME 2025: {n3} rows, ends 04-07")
    # dead series: re-read every recheck_days (a revived series gets its new years), not on every plan
    cache = env.state.kv_get(mf.KV_FIX_SERIES)
    cache["USDFIXME"]["checked"] = (mf.today_msk() - dt.timedelta(days=40)).isoformat()
    env.state.kv_set(mf.KV_FIX_SERIES, cache)
    _, req = await env.plan("fixing_stats", secids=["USDFIXME"])
    check(req == 1 and env.state.kv_get(mf.KV_FIX_SERIES)["USDFIXME"]["checked"] == mf.today_msk().isoformat(),
          f"stale dead series re-checked ({req} requests)")
    _, req = await env.plan("fixing_stats", secids=["USDFIXME"])
    check(req == 0, f"fresh dead series: no request ({req})")
    print(f"  review fixing_stats: ok (USDFIXME 2013 {n1}, CNYFIXME 2025 {n3})")


async def test_review_indicative(env: Env):
    """EUR/RUB first year (from 2013-09-10, list `from`) against an independent cursor."""
    tasks, _ = await env.plan("indicative_rates", pairs=["EUR/RUB"])
    k = {t.key: t for t in tasks}
    check("EUR/RUB/2013" in k and k["EUR/RUB/2013"].p["lo"] == "2013-09-10", f"EUR/RUB years {sorted(k)[:3]}")
    n, req = await env.run("indicative_rates", "EUR/RUB/2013")
    t = read(env.paths.lake / "indicative_rates" / "pair=EUR_RUB" / "2013.parquet")
    doc = await env.get(f"{mf.IND_PATH}/EUR/RUB", {"from": "2013-01-01", "till": "2013-12-31"})
    total = cursor(doc, "securities")["TOTAL"]
    dd = t.column("tradedate").to_pylist()
    check(t.num_rows == n == total and req == -(-n // 100), f"EUR/RUB 2013: {n} rows vs TOTAL {total}, {req} pages")
    check(min(dd) == dt.date(2013, 9, 10) and max(dd) <= dt.date(2013, 12, 31), f"range {min(dd)}..{max(dd)}")
    check(unique(t, ["tradedate", "tradetime", "clearing"]) and set(t.column("clearing").to_pylist()) <= {"tc", "mc"},
          "unique key, clearing tc/mc")
    print(f"  review indicative EUR/RUB 2013: ok ({n} rows)")


async def test_review_otc(env: Env):
    """COTR (quotes; the main test covers COTF) of EUR: range = listing, one row per day, OHLC consistent."""
    tasks, _ = await env.plan("otcindices")
    p = {t.key: t for t in tasks}["COTR/EURRUBTOMOTC"].p
    n, _ = await env.run("otcindices", "COTR/EURRUBTOMOTC")
    t = read(env.paths.lake / "otcindices" / "board=COTR" / "EURRUBTOMOTC.parquet")
    dd = t.column("tradedate").to_pylist()
    check(t.num_rows == n and unique(t, ["tradedate"]), "unique tradedate")
    check(min(dd).isoformat() == p["from"] and max(dd).isoformat() == p["till"], f"range {min(dd)}..{max(dd)} vs {p}")
    bad = [r["tradedate"] for r in t.to_pylist() if None not in (r["open"], r["high"], r["low"], r["close"]) and
           not (r["low"] <= min(r["open"], r["close"]) and r["high"] >= max(r["open"], r["close"]))]
    check(not bad, f"OHLC inconsistent on {bad[:3]}")
    print(f"  review otcindices COTR/EUR: ok ({n} rows)")


async def test_review_candles(env: Env):
    """RUSFARRT 1 min, first year (borders from 2020-04-01 10:15): a point every 15 minutes, 60-min close == last
    point of the hour; the tail guard works on the exact bar (a day that lost one bar is rejected)."""
    tasks, _ = await env.plan("money_candles", groups=["rusfar"], only=["RUSFARRT"], start="2020-01-01",
                              end="2020-12-31")
    check([t.key for t in tasks] == ["stock/index/ALL/RUSFARRT/1/2020"], f"one task {[t.key for t in tasks]}")
    n, req = await env.run("money_candles", "stock/index/ALL/RUSFARRT/1/2020")
    f = (env.paths.lake / "candles" / "interval=1" / "engine=stock" / "market=index" / "board=ALL" /
         "secid=RUSFARRT" / "2020.parquet")
    t = read(f)
    b = t.column("begin").to_pylist()
    per_day: dict = {}
    for x in b:
        per_day[x.date()] = per_day.get(x.date(), 0) + 1
    check(t.num_rows == n and unique(t, ["begin"]) and req == n // mf.CANDLE_PAGE + 1, f"{n} bars, {req} pages")
    check(min(b) == dt.datetime(2020, 4, 1, 10, 15) and max(b).year == 2020, f"range {min(b)}..{max(b)}")
    check({x.minute for x in b} <= {0, 15, 30, 45} and max(per_day.values()) <= 40, "a point every 15 minutes")
    check(t.column("value").null_count == 0, "value filled")
    doc = await env.get("/engines/stock/markets/index/securities/RUSFARRT/candles",
                        {"interval": 60, "from": "2020-04-06", "till": "2020-04-07"})
    last: dict = {}
    for r in t.to_pylist():
        if r["begin"].date() in (dt.date(2020, 4, 6), dt.date(2020, 4, 7)):
            last[r["begin"].replace(minute=0)] = r["close"]
    h = {dt.datetime.fromisoformat(r["begin"]): r["close"] for r in rows(doc, "candles")}
    check(h and all(abs(last[k] - v) < 1e-9 for k, v in h.items()), f"60m {h} vs last 1m point {last}")
    # bar-level guard: offline, the stored file as the "refetch" of its last days
    today = mf.today_msk()
    tail = mf._Tail(f, "begin", dt.date(2020, 1, 1), dt.date(2020, 12, 31), today, today, keys=("begin",))
    stored = no_meta(read(f))
    win = stored.filter(pc.greater_equal(stored.column("begin"),
                                         pa.scalar(dt.datetime.combine(tail.start, dt.time()), pa.timestamp("ms"))))
    check(len(tail.guard) == win.num_rows > 0, f"guard = every stored bar of the window from {tail.start}")
    minus_one = win.slice(0, win.num_rows - 1)
    check(raises_incomplete(lambda: tail.merge(minus_one, "guard")), "a tail that lost one bar is rejected")
    check(tail.merge(win, "ok").equals(stored), "complete tail -> the stored table")
    print(f"  review money_candles RUSFARRT 2020: ok ({n} bars)")


# ── second review: more dates / instruments, the completeness checks added by it ──────────────────────────────────────
async def test_review2_rusfar_saturday(env: Env):
    """2024-12-26..31: the working Saturday 2024-12-28 of the production calendar (ISS_API §7) and the New-Year
    days off. RUSFAR was NOT fixed on 12-28 (nor on the working Saturday 2024-04-27, probed): the per-calendar-day
    loop still asks every day, the file days == RUSFAR history days, and the completeness check flags nothing."""
    tasks, _ = await env.plan("rusfar_stats", start="2024-12-01", end="2024-12-31")
    check([t.key for t in tasks] == ["2024-12"] and tasks[0].p["hi"] == "2024-12-31", f"{[t.key for t in tasks]}")
    env.set_params("rusfar_stats", "2024-12", lo="2024-12-26")          # keep it cheap: 26..31 only
    n, req = await env.run("rusfar_stats", "2024-12")
    check(req == 7, f"6 calendar days + the trading calendar, got {req}")
    f = env.paths.lake / "rusfar_stats" / "year=2024" / "2024-12.parquet"
    t = read(f)
    got = set(t.column("tradedate").to_pylist())
    doc = await env.get(mf.RUSFAR_HIST, {"from": "2024-12-26", "till": "2024-12-31"})
    hist = {d(r["TRADEDATE"]) for r in rows(doc, "history")}
    check(got == hist and dt.date(2024, 12, 28) not in got, f"stats days {sorted(got)} vs RUSFAR days {sorted(hist)}")
    check(t.num_rows == n and unique(t, ["tradedate", "secid"]), "unique (tradedate, secid)")
    check(read_meta(f).get("missing_trading_days") == [], f"no gap: {read_meta(f)}")
    print(f"  review2 rusfar_stats 2024-12-26..31 (working Saturday, New Year): ok ({n} rows)")


async def test_review2_sdfi_ruonia(env: Env):
    """RUB-FWC-RUONIA (the third free curve, not run elsewhere), New-Year holidays 2024-01-01..08, old method (all
    tenordate null -- the type still comes from the ISS metadata), closed month re-run -> identical file."""
    tasks, req = await env.plan("sdfi_curves", curves=["RUB-FWC-RUONIA"], start="2024-01-01", end="2024-01-12")
    keys = [t.key for t in tasks]
    # third review: in a started dataset a curve without any task gets its whole history (2022-05 ... 2024-01)
    check("RUB-FWC-RUONIA/2024-01" in keys and all("RUB-FWC-RUONIA/2022-05" <= k <= "RUB-FWC-RUONIA/2024-01"
                                                   for k in keys) and req <= 2, f"{keys} ({req})")
    n, req = await env.run("sdfi_curves", "RUB-FWC-RUONIA/2024-01")
    f = env.paths.lake / "sdfi_curves" / "curveid=RUB-FWC-RUONIA" / "year=2024" / "2024-01.parquet"
    t = read(f)
    got = set(t.column("tradedate").to_pylist())
    meta = read_meta(f)
    check(req == 12 + 1 + len(meta.get("missing_trading_days", [])), f"12 days + calendar + re-asks, got {req}")
    miss = meta.get("missing_trading_days")
    check(isinstance(miss, list) and all(x < "2024-01-09" for x in miss) and
          {dt.date(2024, 1, x) for x in (9, 10, 11, 12)} <= got,
          f"every trading day 9..12 present, gaps only in the New-Year days: {sorted(got)} {miss}")
    check(t.schema.field("tenordate").type == pa.date32() and t.column("tenordate").null_count == t.num_rows,
          "old method: tenordate all null, typed date32")
    check(set(t.column("calctime").to_pylist()) == {"23:59:00"} and pc.max(t.column("value")).as_py() > 1,
          "old method: one calculation 23:59, percent")
    check(unique(t, ["tradedate", "calctime", "tenor"]), "unique key")
    n2, req2 = await env.run("sdfi_curves", "RUB-FWC-RUONIA/2024-01")
    check(n2 == n and req2 == req and no_meta(read(f)).equals(no_meta(t)), "closed month re-run -> identical table")
    print(f"  review2 sdfi RUB-FWC-RUONIA 2024-01: ok ({n} rows, days {sorted(x.day for x in got)})")


async def test_review2_candles_gc(env: Env):
    """GCRP O/N 60 min 2021: OHLC = 1 up to 2021-02-12, real rates from 02-15 (ISS_API §8.8 #88); daily Σ value =
    history VALUE; closed year re-run identical; the full-page blind spot of pages_short: a lost third page (the answer
    ends on 1 000 bars) is caught by the confirmation request, a true end on a full page passes."""
    tasks, req = await env.plan("money_candles", groups=["gcc"], only=["GCRP:RU000A0JW4Z1"], gc_1min=[],
                                gc_intervals=[60], start="2021-01-01", end="2021-12-31")
    key = "stock/gcc/GCRP/RU000A0JW4Z1/60/2021"
    check([t.key for t in tasks] == [key] and req == 1, f"{[t.key for t in tasks]} ({req})")
    n, req = await env.run("money_candles", key)
    f = (env.paths.lake / "candles" / "interval=60" / "engine=stock" / "market=gcc" / "board=GCRP" /
         "secid=RU000A0JW4Z1" / "2021.parquet")
    t = read(f)
    check(req == n // mf.CANDLE_PAGE + 1 + (n % mf.CANDLE_PAGE == 0), f"{req} pages for {n} bars")
    rs = t.to_pylist()
    before = [r for r in rs if r["begin"] < dt.datetime(2021, 2, 13)]
    after = [r for r in rs if r["begin"] >= dt.datetime(2021, 2, 15)]
    check(before and all(r[k] == 1 for r in before for k in ("open", "high", "low", "close")),
          "OHLC == 1 before 2021-02-13")
    check(after and sum(r["close"] == 1 for r in after) == 0 and all(1 < r["close"] < 30 for r in after),
          "real rates (% p.a.) from 2021-02-15")
    check(unique(t, ["begin"]) and {r["begin"].year for r in rs} == {2021}, "unique begin inside 2021")
    doc = await env.get("/history/engines/stock/markets/gcc/boards/GCRP/securities/RU000A0JW4Z1",
                        {"from": "2021-03-01", "till": "2021-03-05"})
    hist = {d(r["TRADEDATE"]): r["VALUE"] for r in rows(doc, "history")}
    s60: dict = {}
    for r in rs:
        s60[r["begin"].date()] = s60.get(r["begin"].date(), 0) + (r["value"] or 0)
    check(len(hist) >= 4 and all(abs(s60[k] - v) <= 1e-6 * v for k, v in hist.items()), f"Σ value {hist}")
    n2, req2 = await env.run("money_candles", key)
    check(n2 == n and req2 == req and no_meta(read(f)).equals(no_meta(t)), "closed year re-run -> identical table")
    # blind spot of pages_short, offline pages + one real confirmation request each
    stored = no_meta(read(f))
    check(n > 2 * mf.CANDLE_PAGE, "enough bars for the page test")
    first2 = stored.slice(0, 2 * mf.CANDLE_PAGE)
    orig = mf.pages_short

    async def fake(ctx, host, path, params, block, page):
        return first2

    mf.pages_short = fake
    try:
        ctx = env.ctx()
        path = "/engines/stock/markets/gcc/boards/GCRP/securities/RU000A0JW4Z1/candles"
        try:
            await mf._candle_pages(ctx, path, {"interval": 60, "from": "2021-01-01", "till": "2021-12-31"})
            lost_caught = False
        except mf.IncompleteData:
            lost_caught = True
        last = pc.max(first2.column("begin")).as_py()       # hourly bars: nothing in the next 30 minutes
        till = (last + dt.timedelta(minutes=30)).strftime("%Y-%m-%d %H:%M:%S")
        ok = await mf._candle_pages(ctx, path, {"interval": 60, "from": "2021-01-01", "till": till})
    finally:
        mf.pages_short = orig
    check(lost_caught, "a lost page after two full pages is detected (IncompleteData)")
    check(ok.num_rows == 2 * mf.CANDLE_PAGE and ctx.requests == 2, "a true end on a full page passes (1 request)")
    print(f"  review2 money_candles GCRP 60m 2021: ok ({n} bars; OHLC=1 {len(before)} bars before the break)")


async def test_review2_indicative_cny(env: Env):
    """CNY/RUB first year (from 2015-03-30, list `from`): rows = cursor TOTAL, closed year re-run identical."""
    tasks, _ = await env.plan("indicative_rates", pairs=["CNY/RUB"])
    k = {t.key: t for t in tasks}
    check("CNY/RUB/2015" in k and "CNY/RUB/2014" not in k and k["CNY/RUB/2015"].p["lo"] == "2015-03-30",
          f"CNY/RUB years {sorted(k)[:3]}")
    check(4e9 <= k["CNY/RUB/2015"].priority < 5e9, "FX: phase 4")
    n, req = await env.run("indicative_rates", "CNY/RUB/2015")
    f = env.paths.lake / "indicative_rates" / "pair=CNY_RUB" / "2015.parquet"
    t = read(f)
    doc = await env.get(f"{mf.IND_PATH}/CNY/RUB", {"from": "2015-01-01", "till": "2015-12-31"})
    total = cursor(doc, "securities")["TOTAL"]
    dd = t.column("tradedate").to_pylist()
    check(t.num_rows == n == total and req == -(-n // 100), f"CNY/RUB 2015: {n} rows vs TOTAL {total}, {req} pages")
    check(min(dd) == dt.date(2015, 3, 30) and max(dd) <= dt.date(2015, 12, 31), f"range {min(dd)}..{max(dd)}")
    check(unique(t, ["tradedate", "tradetime", "clearing"]) and set(t.column("clearing").to_pylist()) == {"tc", "mc"},
          "unique key, both clearings")
    check(set(t.column("secid").to_pylist()) == {"CNY/RUB"}, "secid")
    n2, req2 = await env.run("indicative_rates", "CNY/RUB/2015")
    check(n2 == n and req2 == req and no_meta(read(f)).equals(no_meta(t)), "closed year re-run -> identical table")
    print(f"  review2 indicative CNY/RUB 2015: ok ({n} rows)")


async def test_review2_fixing_srate_usd(env: Env):
    """SRATE_USD_ON (dead since 2024-06-11) full year 2015: 3 pages, rows = TOTAL, rateprc filled; phase 1."""
    tasks, req = await env.plan("fixing_stats", secids=["SRATE_USD_ON"])
    k = {t.key: t for t in tasks}
    check(req == 1 and "SRATE_USD_ON/2015" in k and "SRATE_USD_ON/2024" in k and "SRATE_USD_ON/2025" not in k,
          f"years {sorted(k)} ({req})")
    check(1e9 <= k["SRATE_USD_ON/2015"].priority < 2e9, "SRATE: phase 1")
    n, req = await env.run("fixing_stats", "SRATE_USD_ON/2015")
    t = read(env.paths.lake / "fixing_stats" / "secid=SRATE_USD_ON" / "2015.parquet")
    doc = await env.get(f"{mf.FIX_PATH}/SRATE_USD_ON", {"from": "2015-01-01", "till": "2015-12-31"})
    total = cursor(doc, "history")["TOTAL"]
    dd = t.column("tradedate").to_pylist()
    check(t.num_rows == n == total and req == -(-n // 100) and req >= 3, f"{n} rows / TOTAL {total}, {req} pages")
    check(min(dd) >= dt.date(2015, 1, 1) and max(dd) <= dt.date(2015, 12, 31) and unique(t, ["tradedate"]), "dates")
    check(t.column("rateprc").null_count == 0 and t.schema.field("rateprc").type == pa.float64(), "rateprc filled")
    print(f"  review2 fixing SRATE_USD_ON 2015: ok ({n} rows)")


async def test_review2_otc_cny(env: Env):
    """COTF/CNYRUBTOMOTC (starts 2024-06-13, the other ones 06-11 / 06-20): range = listing, one row per day."""
    tasks, _ = await env.plan("otcindices")
    p = {t.key: t for t in tasks}["COTF/CNYRUBTOMOTC"].p
    n, req = await env.run("otcindices", "COTF/CNYRUBTOMOTC")
    t = read(env.paths.lake / "otcindices" / "board=COTF" / "CNYRUBTOMOTC.parquet")
    dd = t.column("tradedate").to_pylist()
    check(t.num_rows == n and unique(t, ["tradedate"]) and req == -(-n // 100), f"{n} rows, {req} pages")
    check(min(dd).isoformat() == p["from"] == "2024-06-13" and max(dd).isoformat() == p["till"],
          f"range {min(dd)}..{max(dd)} vs {p}")
    check(t.schema.field("decimals").type == pa.int64() and 8 < pc.min(t.column("close")).as_py() < 20,
          "types, CNY/RUB level")
    print(f"  review2 otcindices COTF/CNY: ok ({n} rows)")


# ── third review: the fixes of the third review (offline) + other dates / instruments ───────────────────────────────
async def test_review3_offline(env: Env):
    """No requests. (1) the plan's own refresh (no `end`) puts done tasks back to pending WITH the fresh params in one
    transaction (State.requeue_with) -- never State.requeue + a later params update a lane could run in between;
    pending tasks get fresh params, closed periods and new tasks are left alone. (2) `start` per series: honoured
    for planned series and while the dataset has no task; a series without any task of a started dataset gets its
    whole history. (3) per-date completeness: today is not final -- no second ask, no source-gap note."""
    today = mf.today_msk()
    ctx = env.ctx()
    ds = "review3_dummy"
    old = {"hi": "2000-01-01", "period_end": today.isoformat()}
    env.state.add([Task(ds, "open", "iss", 7, old), Task(ds, "closed", "iss", 7, {**old, "period_end": "2001-01-01"}),
                   Task(ds, "waiting", "iss", 7, old)])
    for k in ("open", "closed"):
        env.state.done(Task(ds, k, "iss"), 1, 1)
    fresh = [Task(ds, "open", "iss", 3, {"hi": None, "period_end": today.isoformat()}),
             Task(ds, "closed", "iss", 3, {"hi": None, "period_end": "2001-01-01"}),
             Task(ds, "waiting", "iss", 3, {"hi": None, "period_end": today.isoformat()}),
             Task(ds, "new", "iss", 3, {"hi": None, "period_end": today.isoformat()})]
    def no_two_step(*a, **k):
        raise AssertionError("State.requeue used: status and params would change in two steps")

    env.state.requeue = no_two_step                     # instance attribute shadows the method for this block
    try:
        n = mf._requeue_open(ctx, ds, fresh, None, None)
        n_end = mf._requeue_open(ctx, ds, fresh, None, "2026-01-01")        # daily.py style: no side effect
    finally:
        del env.state.requeue
    got = {k: (s, json.loads(p), pr) for k, s, p, pr in env.state.db.execute(
        "SELECT key, status, params, priority FROM tasks WHERE dataset=?", (ds,))}
    check(n == 1 and n_end == 0, f"one open done task requeued ({n}, {n_end})")
    check(got["open"][0] == "pending" and got["open"][1]["hi"] is None and got["open"][2] == 3,
          f"open period: pending with the plan's params and priority {got['open']}")
    check(got["closed"][0] == "done" and got["closed"][1]["hi"] == "2000-01-01", f"closed period untouched {got}")
    check(got["waiting"][0] == "pending" and got["waiting"][1]["hi"] is None, "a pending task gets fresh params")
    check("new" not in got, "new tasks are left to the caller")
    # (2) start per series
    st = mf._Start(ctx, "review3_dummy2", "2026-09-01")
    check(st("A") == "2026-09-01" and not st.fresh, "dataset without tasks: start honoured (first windowed plan)")
    env.state.add([Task("review3_dummy2", "A/2025", "iss", 0, {}), Task("review3_dummy2", "USD/RUB/2025", "iss", 0, {})])
    st = mf._Start(ctx, "review3_dummy2", "2026-09-01")
    check(st("A") == "2026-09-01" and st("USD/RUB") == "2026-09-01" and st("B") is None and st.fresh == ["B"],
          f"planned series keep start, a new one gets its whole history ({st.fresh})")
    check(mf._Start(ctx, "review3_dummy2", None)("B") is None, "no start: nothing changes")
    env.state.db.execute("DELETE FROM tasks WHERE dataset IN (?, ?)", (ds, "review3_dummy2"))
    # (3) today is not final for the per-date completeness check (offline: fake answers and calendar)
    yday = today - dt.timedelta(days=1)
    calls: list[dict] = []

    async def fake_get(ctx_, host, path, params, block, *a, **k):
        calls.append(dict(params))
        return {block: {"columns": ["tradedate", "secid"], "data": [],
                        "metadata": {"tradedate": {"type": "date"}, "secid": {"type": "string"}}}}

    async def fake_days(ctx_, lo, hi):
        return {yday, today}

    saved = (mf.get_retry_empty, mf._trading_days)
    mf.get_retry_empty, mf._trading_days = fake_get, fake_days
    try:
        t, missing = await mf._fetch_days(env.ctx(), "/x", "analytics", yday, today)
    finally:
        mf.get_retry_empty, mf._trading_days = saved
    asked_twice = [c["date"] for c in calls if "iss.only" in c]
    check(missing == [yday.isoformat()] and asked_twice == [yday.isoformat()] and len(calls) == 3,
          f"yesterday re-asked and noted, today neither: missing {missing}, calls {calls}")
    print("  review3 offline (atomic refresh, start per series, today not final): ok")


async def test_review3_rusfar_usd_end(env: Env):
    """2022-12-26..31: the last days of RUSFARUSD (not calculated on 12-26, last value 12-29) and Friday 2022-12-30, a
    weekday without a RUSFAR fixing. Days per index == its daily history; 12-30 is neither data nor a source gap.
    RUSFAR vol == history VALUE (RUB); RUSFARUSD vol is in RUB while its history VALUE is in USD (ratio = USD/RUB)."""
    tasks, _ = await env.plan("rusfar_stats", start="2022-12-01", end="2022-12-31")
    check([t.key for t in tasks] == ["2022-12"], f"{[t.key for t in tasks]}")
    env.set_params("rusfar_stats", "2022-12", lo="2022-12-26")          # keep it cheap: 26..31 only
    n, req = await env.run("rusfar_stats", "2022-12")
    check(req == 7, f"6 calendar days + the trading calendar, no second ask, got {req}")
    f = env.paths.lake / "rusfar_stats" / "year=2022" / "2022-12.parquet"
    t = read(f)
    by: dict = {}
    for r in t.to_pylist():
        by.setdefault(r["secid"], {})[r["tradedate"]] = r["vol"]
    hist: dict = {}
    for sec in ("RUSFAR", "RUSFARUSD"):
        doc = await env.get(f"/history/engines/stock/markets/index/securities/{sec}",
                            {"from": "2022-12-26", "till": "2022-12-31"})
        hist[sec] = {d(r["TRADEDATE"]): r["VALUE"] for r in rows(doc, "history")}
        check(set(hist[sec]) == set(by.get(sec, {})), f"{sec}: stats days {sorted(by.get(sec, {}))} vs history "
                                                       f"{sorted(hist[sec])}")
    check(all(abs(v - by["RUSFAR"][k]) < 1 for k, v in hist["RUSFAR"].items()), f"RUSFAR vol {by['RUSFAR']}")
    check(all(50 < by["RUSFARUSD"][k] / v < 90 for k, v in hist["RUSFARUSD"].items()),
          f"RUSFARUSD vol (RUB) / VALUE (USD) = USD/RUB: {by['RUSFARUSD']} {hist['RUSFARUSD']}")
    check(dt.date(2022, 12, 26) not in by["RUSFARUSD"] and max(by["RUSFARUSD"]) == dt.date(2022, 12, 29),
          f"RUSFARUSD days {sorted(by['RUSFARUSD'])}")
    check(dt.date(2022, 12, 30) not in set(t.column("tradedate").to_pylist()) and
          read_meta(f).get("missing_trading_days") == [], f"12-30: no data and no gap note {read_meta(f)}")
    check(t.num_rows == n and unique(t, ["tradedate", "secid"]), "unique (tradedate, secid)")
    print(f"  review3 rusfar_stats 2022-12-26..31 (RUSFARUSD end, weekday without fixing): ok ({n} rows)")


async def test_review3_sdfi_ruonia_break(env: Env):
    """RUB-FWC-RUONIA across the method break (the break was checked on KEYRTE only): 2025-09-19 old method (23:59,
    percent, tenordate empty), 20/21 no calculation, 22..24 new method (16:00 + 18:00, fraction, tenordate set)."""
    tasks, req = await env.plan("sdfi_curves", curves=["RUB-FWC-RUONIA"], start="2025-09-01", end="2025-09-24")
    key = "RUB-FWC-RUONIA/2025-09"
    check(key in {t.key for t in tasks} and req <= 2, f"{[t.key for t in tasks][:3]} ({req})")
    env.set_params("sdfi_curves", key, lo="2025-09-19")
    n, req = await env.run("sdfi_curves", key)
    check(req == 7, f"6 calendar days + the trading calendar, got {req}")
    f = env.paths.lake / "sdfi_curves" / "curveid=RUB-FWC-RUONIA" / "year=2025" / "2025-09.parquet"
    t = read(f)
    by: dict = {}
    for r in t.to_pylist():
        by.setdefault(r["tradedate"], []).append(r)
    check(sorted(by) == [dt.date(2025, 9, x) for x in (19, 22, 23, 24)], f"days {sorted(by)}")
    old, new = by[dt.date(2025, 9, 19)], [r for x in (22, 23, 24) for r in by[dt.date(2025, 9, x)]]
    check({r["calctime"] for r in old} == {"23:59:00"} and max(r["value"] for r in old if r["value"]) > 1 and
          all(r["tenordate"] is None for r in old), "2025-09-19: old method (23:59, percent, no tenordate)")
    check({r["calctime"] for r in new} == {"16:00:00", "18:00:00"} and max(r["value"] for r in new if r["value"]) < 1
          and all(r["tenordate"] is not None for r in new), "from 2025-09-22: 16:00 + 18:00, fraction, tenordate")
    check(unique(t, ["tradedate", "calctime", "tenor"]) and read_meta(f).get("missing_trading_days") == [],
          f"unique key, no gap {read_meta(f)}")
    print(f"  review3 sdfi RUB-FWC-RUONIA 2025-09-19..24 (method break): ok ({n} rows)")


async def test_review3_fixing_term_series(env: Env):
    """SRATE_USD_1W (a term series outside FIX_ORDER, 2013 ... 2022) and the `start` rule in a daily-style plan: the
    planned SRATE_CNY_ON gets only the window's year, the never-planned SRATE_USD_1W its whole history. First year
    2013: rows = cursor TOTAL, only `rate` (no rateprc), phase 1."""
    await env.plan("fixing_stats", secids=["SRATE_CNY_ON"])
    today = mf.today_msk()
    D = today - dt.timedelta(days=1)
    ctx = env.ctx()
    tasks = await daily._call_plan(REGISTRY["fixing_stats"], ctx, {"secids": ["SRATE_CNY_ON", "SRATE_USD_1W"],
                                                                   "start": D.replace(day=1).isoformat(),
                                                                   "end": D.isoformat()})
    cny = sorted(t.key for t in tasks if t.key.startswith("SRATE_CNY_ON/"))
    usd = sorted(t.key for t in tasks if t.key.startswith("SRATE_USD_1W/"))
    check(cny == [f"SRATE_CNY_ON/{D.year}"], f"planned series: the window's year only {cny}")
    check(usd and usd[0] == "SRATE_USD_1W/2013" and len(usd) >= 9, f"new series: whole history {usd}")
    env.state.add(tasks)
    t13 = {t.key: t for t in tasks}["SRATE_USD_1W/2013"]
    check(1e9 <= t13.priority < 2e9, "SRATE term series: phase 1")
    n, req = await env.run("fixing_stats", "SRATE_USD_1W/2013")
    f = env.paths.lake / "fixing_stats" / "secid=SRATE_USD_1W" / "2013.parquet"
    t = read(f)
    doc = await env.get(f"{mf.FIX_PATH}/SRATE_USD_1W", {"from": "2013-01-01", "till": "2013-12-31"})
    total = cursor(doc, "history")["TOTAL"]
    dd = t.column("tradedate").to_pylist()
    check(t.num_rows == n == total and req == -(-n // 100), f"{n} rows / TOTAL {total}, {req} pages")
    check(min(dd) >= dt.date(2013, 1, 1) and max(dd) <= dt.date(2013, 12, 31) and unique(t, ["tradedate"]), "dates")
    check("rateprc" not in t.column_names and set(t.column("secid").to_pylist()) == {"SRATE_USD_1W"} and
          t.column("rate").null_count < t.num_rows, f"columns {t.column_names}")
    print(f"  review3 fixing SRATE_USD_1W 2013 + start rule: ok ({n} rows, {len(usd)} years planned)")


async def test_review3_indicative_kzt(env: Env):
    """KZT/RUB (the youngest live pair, from 2024-01-29): the year 2026 across the main-clearing time change
    (mc 18:49 up to 2026-03-20, 19:00 from 2026-03-23); rows = cursor TOTAL."""
    tasks, req = await env.plan("indicative_rates", pairs=["KZT/RUB"])
    k = {t.key: t for t in tasks}
    today = mf.today_msk()
    check(req == 1 and min(k) == "KZT/RUB/2024" and k["KZT/RUB/2024"].p["lo"] == "2024-01-29" and
          f"KZT/RUB/{today.year}" in k, f"KZT/RUB years {sorted(k)}")
    n, req = await env.run("indicative_rates", "KZT/RUB/2026")
    t = read(env.paths.lake / "indicative_rates" / "pair=KZT_RUB" / "2026.parquet")
    doc = await env.get(f"{mf.IND_PATH}/KZT/RUB", {"from": "2026-01-01", "till": min(today, dt.date(2026, 12, 31))
                                                   .isoformat()})
    total = cursor(doc, "securities")["TOTAL"]
    check(t.num_rows == n == total and req == -(-n // 100), f"{n} rows / TOTAL {total}, {req} pages")
    mc = [r for r in t.to_pylist() if r["clearing"] == "mc"]
    before = {r["tradetime"] for r in mc if r["tradedate"] <= dt.date(2026, 3, 20)}
    after = {r["tradetime"] for r in mc if r["tradedate"] >= dt.date(2026, 3, 23)}
    check(before == {"18:49:00"} and after == {"19:00:00"}, f"mc time {before} -> {after}")
    check(unique(t, ["tradedate", "tradetime", "clearing"]) and set(t.column("secid").to_pylist()) == {"KZT/RUB"},
          "unique key, secid")
    print(f"  review3 indicative KZT/RUB 2026 (mc 18:49 -> 19:00): ok ({n} rows)")


async def test_review3_otc_eur_cotf(env: Env):
    """COTF/EURRUBTOMOTC (starts 2024-06-20, later than USD and CNY): range = listing; the whole-history task re-run
    rewrites an identical table (otcindices has no tail: always the full series)."""
    tasks, _ = await env.plan("otcindices")
    p = {t.key: t for t in tasks}["COTF/EURRUBTOMOTC"].p
    n, req = await env.run("otcindices", "COTF/EURRUBTOMOTC")
    f = env.paths.lake / "otcindices" / "board=COTF" / "EURRUBTOMOTC.parquet"
    t = read(f)
    dd = t.column("tradedate").to_pylist()
    check(min(dd).isoformat() == p["from"] == "2024-06-20" and max(dd).isoformat() == p["till"],
          f"range {min(dd)}..{max(dd)} vs {p}")
    check(t.num_rows == n and unique(t, ["tradedate"]) and 70 < pc.min(t.column("close")).as_py() and
          pc.max(t.column("close")).as_py() < 130, "unique dates, EUR/RUB level")
    n2, req2 = await env.run("otcindices", "COTF/EURRUBTOMOTC")
    check(n2 == n and req2 == req and no_meta(read(f)).equals(no_meta(t)), "re-run -> identical table")
    print(f"  review3 otcindices COTF/EUR: ok ({n} rows, re-run identical)")


async def test_review3_candles_gyrp(env: Env):
    """GYRP (CNY GC O/N, from 2022-09-26, negative rates): Σ 60-min value per day == daily candle value == history
    VALUE; rates below zero kept. And the `start` rule for candles: a daily-style plan keeps the planned GYRP pair to
    the window's year and plans the whole history of the never-planned GCOW pair."""
    tasks, req = await env.plan("money_candles", groups=["gcc"], only=["GYRP:RU000A0JW4Z1"], gc_1min=[])
    years = sorted({int(t.key.rsplit("/", 1)[1]) for t in tasks})
    check(req == 1 and years[0] == 2022 and years == list(range(2022, years[-1] + 1)) and
          {t.key.split("/")[4] for t in tasks} == {"60", "24"}, f"GYRP years {years}")
    today = mf.today_msk()
    D = today - dt.timedelta(days=1)
    t2 = await daily._call_plan(REGISTRY["money_candles"], env.ctx(),
                                {"groups": ["gcc"], "only": ["GYRP:RU000A0JW4Z1", "GCOW:RU000A0JW4Z1"], "gc_1min": [],
                                 "start": D.replace(day=1).isoformat(), "end": D.isoformat()})
    gyrp = [x.key for x in t2 if "/GYRP/" in x.key]
    gcow = sorted({int(x.key.rsplit("/", 1)[1]) for x in t2 if "/GCOW/" in x.key})
    check(all(k.endswith(f"/{D.year}") for k in gyrp), f"planned pair: the window's year only {gyrp}")
    check(gcow and gcow[0] < D.year, f"never-planned pair: whole history {gcow}")
    base = env.paths.lake / "candles"
    n60, _ = await env.run("money_candles", "stock/gcc/GYRP/RU000A0JW4Z1/60/2022")
    n24, _ = await env.run("money_candles", "stock/gcc/GYRP/RU000A0JW4Z1/24/2022")
    c60 = read(base / "interval=60" / "engine=stock" / "market=gcc" / "board=GYRP" / "secid=RU000A0JW4Z1" / "2022.parquet")
    c24 = read(base / "interval=24" / "engine=stock" / "market=gcc" / "board=GYRP" / "secid=RU000A0JW4Z1" / "2022.parquet")
    b60 = c60.column("begin").to_pylist()
    check(c60.num_rows == n60 and unique(c60, ["begin"]) and min(b60) >= dt.datetime(2022, 9, 26), f"{min(b60)}")
    doc = await env.get("/history/engines/stock/markets/gcc/boards/GYRP/securities/RU000A0JW4Z1",
                        {"from": "2022-09-26", "till": "2022-09-30"})
    hist = {d(r["TRADEDATE"]): r["VALUE"] for r in rows(doc, "history")}
    s60: dict = {}
    for r in c60.to_pylist():
        s60[r["begin"].date()] = s60.get(r["begin"].date(), 0) + (r["value"] or 0)
    day = {r["begin"].date(): r["value"] for r in c24.to_pylist()}
    check(len(hist) == 5 and all(abs(s60[k] - v) <= 1e-6 * v and abs(day[k] - v) <= 1e-6 * v for k, v in hist.items()),
          f"Σ 60m / day / history VALUE {hist}")
    check(pc.min(c60.column("low")).as_py() < 0 and pc.min(c24.column("close")).as_py() < 0 and
          c24.num_rows == n24, "negative CNY repo rates are kept")
    print(f"  review3 money_candles GYRP 2022 + start rule: ok (60m {n60}, day {n24}; GCOW years {gcow[0]}..)")


TESTS = [("registry", test_registry), ("snapshots_via_cli", test_snapshots_via_cli),
         ("rusfar_stats", test_rusfar_stats), ("sdfi", test_sdfi), ("fixing", test_fixing),
         ("indicative", test_indicative), ("daily_compat", test_daily_compat), ("otc", test_otc),
         ("candles", test_candles), ("review_rusfar", test_review_rusfar), ("review_sdfi", test_review_sdfi),
         ("review_fixing", test_review_fixing), ("review_indicative", test_review_indicative),
         ("review_otc", test_review_otc), ("review_candles", test_review_candles),
         ("review2_rusfar_saturday", test_review2_rusfar_saturday), ("review2_sdfi_ruonia", test_review2_sdfi_ruonia),
         ("review2_candles_gc", test_review2_candles_gc), ("review2_indicative_cny", test_review2_indicative_cny),
         ("review2_fixing_srate_usd", test_review2_fixing_srate_usd), ("review2_otc_cny", test_review2_otc_cny),
         ("review3_offline", test_review3_offline), ("review3_rusfar_usd_end", test_review3_rusfar_usd_end),
         ("review3_sdfi_ruonia_break", test_review3_sdfi_ruonia_break),
         ("review3_fixing_term_series", test_review3_fixing_term_series),
         ("review3_indicative_kzt", test_review3_indicative_kzt), ("review3_otc_eur_cotf", test_review3_otc_eur_cotf),
         ("review3_candles_gyrp", test_review3_candles_gyrp)]


async def main() -> int:
    only = {x.strip() for x in os.environ.get("MONEYFX_TESTS", "").split(",") if x.strip()}
    unknown = only - {n for n, _ in TESTS}
    if unknown:
        sys.exit(f"unknown tests {sorted(unknown)}; known: {[n for n, _ in TESTS]}")
    env = Env()
    print(f"root {ROOT}")
    try:
        for name, fn in TESTS:
            if only and name not in only:
                continue
            args = [env] if inspect.signature(fn).parameters else []
            r = fn(*args)
            if inspect.isawaitable(r):
                await r
    finally:
        print(f"requests: {env.client.stats.as_dict()} (+2 by the CLI lane)")
        await env.client.aclose()
        env.state.close()
    print(f"PASS: {CHECKS['n']} checks")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
