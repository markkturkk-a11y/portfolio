"""Runnable test for moexdata.forts_archive (free MOEX FORTS archive -> Parquet). Plain script: exit code 0 = pass.

    .venv/Scripts/python.exe moex_data/tests/test_forts_archive.py [--root DIR] [--src DIR]

Local only (no network): reads the mirrored archive (default D:\\moex_data\\raw\\moex_ftp\\stats_history_F, read-only)
and converts 14 sample trading days x all kinds into a scratch root, then checks:
  * deterministic paths, canonical schemas, no empty files (the empty FT161130.zip writes nothing);
  * row counts against an independent count of the source (CSV lines / XLS sheet rows) and the research numbers
    (FT160601 1 474 253 futures trades, FT030708 3 346 + 99 trades without trade_id);
  * trade_id unique per day and section, trade times inside the trading-day window, trade_date = file day;
    an empty text cell is null in both readers (FT100312: contract empty for the whole day -> null, code kept);
    the short-code collision of TE100909 (SiU5 = Si-9.05 and Si-9.15, every trade written twice) is resolved to the
    live contract (4 rows dropped, recorded), the unresolvable one of ft060725 (7 ids, both strikes alive) is kept;
  * ft vs f (and te vs fe) trade count and volume per section == forts_summary (exact for 2016-06-01, 2015-01-05,
    2003-11-03 ...), recorded in _qa/daily.parquet;
  * the 3 261 trades of the 2006-10-31 evening present both in ft061031 (XLS) and ft061101 (CSV) -> _qa/overlaps;
  * te trades that no ft file holds -> _qa/te_only: the 2008-12-02 evening (61 058 + 405, and then ft + te_only of
    2008-12-03 == f exactly) and the 2016-11-29 evening (FT161130.zip is empty, TE161130 has 197 507 trades);
  * roles of multi-file days (subset / duplicate / alt), the doubled 'F' row of FE100609 removed;
  * a second run is a no-op (resume; the empty FT161130 is remembered in _qa/sources, not re-opened), the CLI works,
    a second run on the same root refuses to start while one holds the lock.
The data root defaults to %TEMP%/moexdata_tests/forts_archive (pass --root <scratch dir>) and is never allowed to be
the real collection root.
"""
from __future__ import annotations

import argparse
import datetime as dt
import io
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from moexdata import forts_archive as fa  # noqa: E402
from moexdata.config import paths as get_paths  # noqa: E402
from moexdata.store import read_meta  # noqa: E402

FAILS: list[str] = []
DATES = ["2003-07-08", "2003-11-03", "2004-10-20", "2006-07-25", "2006-10-31", "2006-11-01", "2008-12-03",
         "2010-03-12", "2010-06-09", "2010-09-09", "2012-06-05", "2015-01-05", "2016-06-01", "2016-11-30"]


def check(cond: bool, msg: str) -> None:
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def D(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def read(p, kind: str, d: str) -> pa.Table | None:
    path = fa.out_path(p, kind, D(d))
    return pq.read_table(path) if path.exists() else None


def section(t: pa.Table, sec: str) -> pa.Table:
    return t.filter(pc.equal(t["section"], sec))


def source_counts(src: Path, rel: str) -> dict[str, int]:
    """Independent row count of a trades zip: CSV data lines or XLS sheet rows, per section."""
    import xlrd
    out: dict[str, int] = {}
    with zipfile.ZipFile(src / rel) as z:
        for m in z.infolist():
            data = z.read(m)
            name = m.filename.lower()
            if name.endswith(".csv"):
                lines = [ln for ln in data.splitlines() if ln.strip()]
                sec = "futures" if name[6:8] in ("ft", "fe") else "options"
                out[sec] = out.get(sec, 0) + len(lines) - 1
            elif name.endswith(".xls"):
                wb = xlrd.open_workbook(file_contents=data, logfile=io.StringIO())
                for sh in wb.sheets():
                    if sh.name.endswith("_trades"):
                        out[sh.name.split("_")[0]] = sh.nrows - 1
    return out


def summary_totals(t: pa.Table) -> dict[str, tuple[int, int]]:
    s = section(t, "summary")
    return {{"F": "futures", "O": "options"}[r["forts_id"]]: (r["trades_num"], r["volume"])
            for r in s.to_pylist() if r["forts_id"] in ("F", "O")}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(Path(tempfile.gettempdir()) / "moexdata_tests" / "forts_archive"))
    ap.add_argument("--src", default=fa.DEFAULT_SRC)
    ap.add_argument("--keep", action="store_true", help="do not wipe the scratch root first")
    a = ap.parse_args()
    root, src = Path(a.root), Path(a.src)
    root_resolved = root.resolve()
    moex_root = Path(r"D:\moex_data").resolve()
    # Never delete under D:\, only allow roots containing 'agent_tests' or 'moexdata_tests' in the path
    root_str = root_resolved.as_posix().lower()
    if (root_resolved == moex_root or root_resolved.is_relative_to(moex_root) or
        root_str.startswith("d:") or (root / "state" / "tasks.sqlite").exists() or
        ("agent_tests" not in root_str and "moexdata_tests" not in root_str)):
        sys.exit("refusing to run: root must be in temp dir with 'agent_tests' or 'moexdata_tests', not under D:\\moex_data")
    if not src.is_dir():
        sys.exit(f"source archive {src} not found")
    if root.exists() and not a.keep:
        shutil.rmtree(root)
    p = get_paths(root)
    dates = {D(x) for x in DATES}

    print(f"1. convert {len(DATES)} days x all kinds")
    res = fa.run(src, root, dates=dates, workers=2)
    check(not res["errors"], f"no conversion errors {res['errors'][:3]}")
    reps = {(r["kind"], r["date"]): r for r in res["reports"]}
    groups, _ = fa.scan(src)
    expected = {k for k in groups if k[1] in dates}
    check(len(reps) == len(expected), f"one report per (kind, day): {len(reps)} == {len(expected)}")

    print("2. files, schemas, no empty files")
    files = sorted((p.lake / fa.DATASET).glob("kind=*/year=*/*.parquet"))
    for f in files:
        t = pq.read_table(f)
        kind = f.parent.parent.name.split("=")[1].removesuffix("_alt")
        schema = fa.TRADES_SCHEMA if kind in fa.TRADE_KINDS else fa.SUMMARY_SCHEMA
        if not t.schema.remove_metadata().equals(schema) or t.num_rows == 0:
            check(False, f"{f.relative_to(p.lake)}: schema / rows {t.num_rows}")
            break
        meta = read_meta(f)
        if meta.get("parser") != fa.PARSER_VERSION or meta.get("rows") != t.num_rows:
            check(False, f"{f.relative_to(p.lake)}: metadata {meta.get('parser')} {meta.get('rows')}")
            break
    else:
        check(True, f"{len(files)} files: canonical schema, rows > 0, metadata parser={fa.PARSER_VERSION}")
    check(not fa.out_path(p, "ft", D("2016-11-30")).exists() and reps[("ft", "2016-11-30")]["status"] == "no_data",
          "FT161130.zip holds no trades -> no file, status no_data")
    check(fa.out_path(p, "ft", D("2016-06-01")) == p.lake / "forts_archive" / "kind=ft" / "year=2016" /
          "2016-06-01.parquet", "deterministic path lake/forts_archive/kind=ft/year=2016/2016-06-01.parquet")

    print("3. trades vs independent source counts, ids, times")
    for kind, d in [(k, x) for k, x in sorted(expected) if k in fa.TRADE_KINDS]:
        t = read(p, kind, d.isoformat())
        if t is None:
            continue
        prim = [s for s in reps[(kind, d.isoformat())]["sources"] if s["role"] == "primary"][0]
        cnt = source_counts(src, prim["rel"])
        cc = prim.get("code_collisions") or {}
        for sec, *_ in cc.get("dropped", []):
            cnt[sec] -= 1
        got = {sec: section(t, sec).num_rows for sec in ("futures", "options") if section(t, sec).num_rows}
        check(got == {k: v for k, v in cnt.items() if v},
              f"{kind} {d} ({prim['rel']}): rows {got} == source {cnt} (- {cc.get('dropped_rows', 0)} collision rows)")
        unresolved = {(u[0], u[1]) for u in cc.get("unresolved", [])}
        for sec in got:
            s = section(t, sec)
            ids = s["trade_id"]
            if ids.null_count < s.num_rows:
                n_unres = len([u for u in unresolved if u[0] == sec])
                check(pc.count_distinct(ids).as_py() == s.num_rows - ids.null_count - n_unres,
                      f"{kind} {d} {sec}: trade_id unique" + (f" except {n_unres} unresolved collisions"
                                                              if n_unres else ""))
        check(pc.all(pc.equal(t["trade_date"], pa.scalar(d, pa.date32()))).as_py(), f"{kind} {d}: trade_date = day")
        mm = pc.min_max(t["dat_time"]).as_py()
        if kind == "ft":
            ok = mm["max"].date() == d and d - dt.timedelta(days=15) <= mm["min"].date() <= d
        else:
            ok = mm["max"].date() < d and mm["min"].hour >= 18
        check(ok, f"{kind} {d}: time range {mm['min']} .. {mm['max']}")
        check(pc.min(t["amount"]).as_py() > 0 and pc.min(t["price"]).as_py() > 0, f"{kind} {d}: amount, price > 0")

    t = read(p, "ft", "2016-06-01")
    check(section(t, "futures").num_rows == 1_474_253, "FT160601 futures = 1 474 253 (research)")
    check(pc.min(t["dat_time"]).as_py() >= dt.datetime(2016, 5, 31, 19) and
          pc.max(t["dat_time"]).as_py() < dt.datetime(2016, 6, 1, 19), "FT160601: 2016-05-31 19:00 .. 06-01 18:45")
    check(t["nosystem"].null_count == 0 and set(pc.unique(t["nosystem"]).to_pylist()) <= {0, 1},
          "FT160601: nosystem is 0/1")
    t = read(p, "ft", "2003-07-08")
    check(section(t, "futures").num_rows == 3346 and section(t, "options").num_rows == 99,
          "FT030708 (XLS): 3 346 futures + 99 options trades")
    check(t["trade_id"].null_count == t.num_rows, "FT030708: no trade_id in 2003 (null)")
    check(pc.min(t["dat_time"]).as_py().date() == D("2003-07-08"), "FT030708: Excel serial times -> 2003-07-08")
    xls, csv = read(p, "ft", "2006-10-31"), read(p, "ft", "2006-11-01")
    ms = pc.cast(xls["dat_time"], pa.int64()).to_numpy() % 10
    check(set(ms.tolist()) <= {0, 3, 7}, "XLS Excel-serial times land on the SQL Server 1/300 s grid (.xx0/3/7 ms)")
    # the 2006-10-31 evening is in both the last XLS and the first CSV file: same trades, same times
    cols = ["section", "trade_id", "code", "contract", "price", "amount", "dat_time"]
    a = xls.select(cols).filter(pc.is_in(xls["trade_id"], csv["trade_id"])).sort_by([("section", "ascending"),
                                                                                       ("trade_id", "ascending")])
    b = csv.select(cols).filter(pc.is_in(csv["trade_id"], xls["trade_id"])).sort_by([("section", "ascending"),
                                                                                       ("trade_id", "ascending")])
    check(a.num_rows == 3261 and a.equals(b), f"XLS vs CSV copies of {a.num_rows} trades identical "
                                               "(code, contract, price, amount, time to the ms)")

    # an empty text cell is null in both readers, never '' (FT100312: the whole day has an empty contract column)
    empties = [f.name for f in files if f.parent.parent.name in ("kind=ft", "kind=te") and
               any(pc.sum(pc.equal(pq.read_table(f, columns=[c])[c], "")).as_py() for c in ("code", "contract"))]
    check(not empties, f"no '' code / contract in any trades file {empties}")
    t = read(p, "ft", "2010-03-12")
    check(t["contract"].null_count == t.num_rows == 325_001 and t["code"].null_count == 0,
          f"FT100312: contract empty in the source for all {t.num_rows} trades -> null, code kept")
    te = read(p, "te", "2010-03-12")
    check(te["contract"].null_count == 0 and pc.all(pc.is_in(te["trade_id"], t["trade_id"])).as_py(),
          "TE100312: same evening trades with contract names (te is the evening part of ft)")
    rep = reps[("ft", "2010-03-12")]
    check(rep["checks"]["futures"]["null_contract"] == 318_962, "checks: null_contract counted per section")

    rp = {s["rel"]: s for r_ in res["reports"] for s in r_["sources"]}
    cc = rp["2010/TE100909.zip"].get("code_collisions", {})
    check(cc.get("dropped_rows") == 4 and all(x[2] == "Si-9.05" and x[3] == "Si-9.15" for x in cc["dropped"]),
          f"TE100909: 4 SiU5 rows of the expired Si-9.05 dropped, Si-9.15 kept ({cc.get('dropped_rows')})")
    cc = rp["2006/ft060725.ZIP"].get("code_collisions", {})
    check(cc.get("dropped_rows") == 0 and cc.get("unresolved_ids") == 7,
          "ft060725: RI00000I6 strikes 100000/200000 both alive -> 7 ids left as the source has them")

    print("4. daily results")
    for kind, d in [(k, x) for k, x in sorted(expected) if k in ("f", "fe", "fm")]:
        t = read(p, kind, d.isoformat())
        if t is None:
            check(False, f"{kind} {d}: no file")
            continue
        m = pc.unique(pc.cast(t["moment"], pa.date32())).to_pylist()
        ok = m == [d] if kind in ("f", "fm") else (len(m) == 1 and m[0] < d)
        check(ok, f"{kind} {d}: moment dates {m}")
        for sec in ("futures", "options"):
            s = section(t, sec)
            if s.num_rows:
                check(pc.count_distinct(s["ticker"]).as_py() == s.num_rows - s["ticker"].null_count,
                      f"{kind} {d} {sec}: ticker unique ({s.num_rows} rows)")
    fe = read(p, "fe", "2010-06-09")
    check(pc.sum(pc.equal(fe["forts_id"], "F")).as_py() == 1, "FE100609: doubled 'F' totals row kept once")
    check(pc.sum(pc.equal(read(p, "fm", "2012-06-05")["section"], "summary")).as_py() >= 1,
          "fm 2012-06-05: MICEX section summary parsed")

    print("5. trades vs daily results (exact where the exchange files agree)")
    for d in ("2016-06-01", "2015-01-05", "2003-11-03", "2012-06-05"):
        t, f = read(p, "ft", d), read(p, "f", d)
        tot = summary_totals(f)
        for sec, (n, v) in tot.items():
            s = section(t, sec)
            check(s.num_rows == n and pc.sum(s["amount"]).as_py() == v,
                  f"ft {d} {sec}: {s.num_rows} trades / {pc.sum(s['amount']).as_py()} contracts == f {n} / {v}")
    for d in ("2016-06-01", "2010-06-09", "2012-06-05"):
        t, f = read(p, "te", d), read(p, "fe", d)
        for sec, (n, v) in summary_totals(f).items():
            s = section(t, sec)
            check(s.num_rows == n, f"te {d} {sec}: {s.num_rows} == fe {n}")
    qa = pq.read_table(p.lake / fa.DATASET / "_qa" / "daily.parquet")
    r = {(x["pair"], x["trade_date"].isoformat(), x["section"]): x for x in qa.to_pylist()}
    check(r[("ft~f", "2016-06-01", "futures")]["window"] == "file" and
          r[("ft~f", "2016-06-01", "futures")]["contracts_count_mismatch"] == 0,
          "_qa/daily: ft~f 2016-06-01 futures matches per contract")
    check(r[("te~fe", "2010-06-09", "futures")]["window"] == "file", "_qa/daily: te~fe 2010-06-09 matches")
    check(r[("ft~f", "2006-10-31", "futures")]["diff"] == -5, "_qa/daily: 2006-10-31 futures f has 5 more (source)")
    ov = pq.read_table(p.lake / fa.DATASET / "_qa" / "overlaps.parquet")
    o = ov.filter(pc.equal(ov["trade_date"], pa.scalar(D("2006-11-01"), pa.date32())))
    check(o.num_rows == 3261 and set(pc.unique(o["dup_of"]).to_pylist()) == {D("2006-10-31")},
          f"_qa/overlaps: 3 261 trades of the 2006-10-31 evening in ft061031 and ft061101 ({o.num_rows})")
    check(pc.min(o["dat_time"]).as_py() >= dt.datetime(2006, 10, 31, 18) and
          pc.max(o["dat_time"]).as_py() < dt.datetime(2006, 10, 31, 18, 45), "overlap = 18:00 .. 18:45 of 10-31")
    teo = pq.read_table(p.lake / fa.DATASET / "_qa" / "te_only.parquet")
    got = {(x["trade_date"].isoformat(), x["section"]): x["n"] for x in
           teo.group_by(["trade_date", "section"]).aggregate([("trade_id", "count")])
              .rename_columns(["trade_date", "section", "n"]).to_pylist()}
    want = {("2008-12-03", "futures"): 61058, ("2008-12-03", "options"): 405,
            ("2016-11-30", "futures"): 193843, ("2016-11-30", "options"): 3664}
    check(got == want, f"_qa/te_only: te trades absent from ft {got}")
    check(pc.count_distinct(teo["trade_id"]).as_py() == teo.num_rows, "_qa/te_only: trade ids unique")
    te = read(p, "te", "2016-11-30")
    check(teo.filter(pc.equal(teo["trade_date"], pa.scalar(D("2016-11-30"), pa.date32()))).num_rows == te.num_rows,
          "_qa/te_only: the whole TE161130 (FT161130.zip is empty)")
    x = r[("ft~f", "2008-12-03", "futures")]
    check(x["window"] == "file+te" and x["te_only_rows"] == 61058 and x["diff"] == -61058,
          f"_qa/daily: ft 2008-12-03 futures {x['trades_rows']} + te_only {x['te_only_rows']} == f {x['ref_trades_num']}")
    x = r[("ft~f", "2016-06-01", "futures")]
    check(x["nosystem_rows"] == pc.sum(section(read(p, "ft", "2016-06-01"), "futures")["nosystem"]).as_py(),
          f"_qa/daily: nosystem_rows counted ({x['nosystem_rows']})")

    print("6. multi-file days, manifest")
    man = pq.read_table(p.lake / fa.DATASET / "_qa" / "sources.parquet").to_pylist()
    role = {m["source"]: m["role"] for m in man}
    check(role.get("2004/FT041020_.ZIP") == "subset" and role.get("2004/ft041020.ZIP") == "primary",
          "ft 2004-10-20: FT041020_ is a subset of ft041020")
    check(role.get("2003/f110318.ZIP") == "primary" and role.get("2003/F110311.ZIP") == "alt"
          and fa.alt_path(p, "f", D("2003-11-03"), "F110311").exists(),
          "f 2003-11-03: 18h snapshot primary, 11h/12h kept as f_alt")
    check(sorted(v for k, v in role.items() if k.endswith("TE150105.zip")) == ["duplicate", "primary"],
          "te 2015-01-05: copy in the 2014 folder is a duplicate")
    check(len(man) == sum(len(groups[k]) for k in expected), f"manifest: one row per source zip ({len(man)})")
    check(all(m["checks"] for m in man if m["role"] == "primary"), "manifest: checks stored for every primary")

    print("7. resume + CLI")
    res2 = fa.run(src, root, dates=dates, workers=2, qa=False)
    check(res2["processed"] == 0 and res2["existing"] == len([k for k in expected if fa.out_path(p, *k).exists()])
          and res2["known_empty"] == 1,
          f"second run converts nothing ({res2['processed']} processed, {res2['existing']} existing, "
          f"{res2['known_empty']} known empty: FT161130)")
    man = pq.read_table(p.lake / fa.DATASET / "_qa" / "sources.parquet").to_pylist()
    check(len(man) == sum(len(groups[k]) for k in expected) and all(m["parser"] == fa.PARSER_VERSION for m in man),
          "manifest kept whole after the no-op run, parser version on every row")
    cli = [sys.executable, "-m", "moexdata.forts_archive", "--src", str(src), "--root", str(root),
           "--kinds", "fm", "--dates", "2012-06-05", "--force", "--no-qa", "--workers", "1"]
    cwd = Path(__file__).resolve().parents[1]
    with fa.RunLock(p):                    # a second run on the same root must refuse to start
        cp = subprocess.run(cli, cwd=cwd, capture_output=True, text=True, timeout=300)
    check(cp.returncode != 0 and "another run holds" in cp.stderr,
          f"a concurrent run on the same root exits at once (rc={cp.returncode})")
    cp = subprocess.run(cli, cwd=cwd, capture_output=True, text=True, timeout=300)
    check(cp.returncode == 0 and "converted 1 days" in cp.stderr, f"CLI --force rewrites one day (rc={cp.returncode})")

    print()
    print("FAILED:" if FAILS else "ALL OK", *FAILS, sep="\n  ")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
