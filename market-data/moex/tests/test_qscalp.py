"""Runnable test for moexdata.qscalp (QScalp mirror + QSH v4 decoder). Plain script: exit code 0 = pass.

    .venv/Scripts/python.exe moex_data/tests/test_qscalp.py --root <scratch dir> [--full]

1. synthetic QSH v4 file (3 streams, Growing escapes, negative deltas, a level switching sides in the book, aux
   doubles, message and "0 = unknown" limits, a feed replay, a file cut inside the header) encoded here per the
   spec and decoded;
2. real server: inventory of 5 days (+ files index Parquet), mirror of 15 files (<= 2 req/s), a re-run makes no
   request;
3. decode (process pool), a re-run is a no-op, half a gzip decodes to a flagged, shorter table;
4. deals vs ISS (anonymous): count = NUMTRADES (exact for GAZP 2026-09-25 and SBER 2017-03-15, <= 0.05 % for
   SBER 2023-05-15 -- SmartCOM feed losses), volume = VOLUME / lot, prices on the header tick grid (= ISS MINSTEP)
   and inside [LOW, HIGH]; FORTS trading session (evening of D-1 + day D before 2026-03-23, the calendar day since)
   vs NUMTRADES; SiZ6 2026-09-25 trade by trade vs the ISS tick history minus its off-market deals (number, price,
   qty, second; ~40 requests, cached under <root>/iss_ref) and, when <root>/iss_ref/apim_SiZ6_session_2026-09-25.parquet exists (AlgoPack
   trades of that session saved during development), side and OI too; last-trade OI = ISS OPENPOSITION;
5. order book: sorted, depth <= 20 (shares) / 50 (FORTS on TRANSAQ), adjacent levels ~1 tick apart, never crossed
   outside auctions, trade prices are levels of the prevailing book; aux: exchange totals >= the visible book,
   limits around every trade, OI / last price vs ISS;
6. the network lock (one process per root talks to the server) and `daily` with the network part skipped;
1b/3/8 (review): multi-member gzip whose first member ends exactly on the 1 MiB read chunk (the old inflate returned
   a third of the data flagged complete), cut / malformed listings raise, no tick size -> QshError, the book does not
   depend on the level-chunking, no dictionary encoding, up-to-date = the very raw file (a raw replaced under a newer
   output is re-decoded); edge days: the first archive day 2015-09-30 and the non-trading Saturday 2017-10-07 (a
   broker replay: SBER deals of 2017-09-18) -> receive lag per era, `checks.ts_other_day`, and the `qa` flag per
   symbol-day vs the ISS history written by the real `history` dataset for a few days (~60 requests, cached);
--full additionally compares every trade of 5 shares on 2026-09-20 with the ISS tick history
   (/iss/history/engines/stock/markets/shares/trades, ~50 requests, cached under <root>/iss_ref): price, lots x lot
   size = ISS shares, side; the trades QScalp lacks must all fall into a receive gap listed by the decoder (that day
   the recorder lost 16:56:35-16:57:26).
The data root defaults to %TEMP%/moexdata_tests/qscalp and is never allowed to be the real collection root.
"""
from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import gzip
import json
import os
import struct
import sys
import tempfile
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from moexdata import qscalp  # noqa: E402
from moexdata.blocks import block_table, concat  # noqa: E402
from moexdata.config import paths as get_paths  # noqa: E402
from moexdata.http import Client  # noqa: E402
from moexdata.store import read_meta  # noqa: E402

FAILS: list[str] = []


def check(cond: bool, msg: str) -> None:
    print(("  ok   " if cond else "  FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


# ── 1. synthetic file ───────────────────────────────────────────────────────────────────────────────────────────────
def e_uleb(v: int) -> bytes:
    out = bytearray()
    while True:
        x, v = v & 0x7F, v >> 7
        if v:
            out.append(x | 0x80)
        else:
            out.append(x)
            return bytes(out)


def e_leb(v: int) -> bytes:
    out = bytearray()
    while True:
        x, v = v & 0x7F, v >> 7
        if (v == 0 and not x & 0x40) or (v == -1 and x & 0x40):
            out.append(x)
            return bytes(out)
        out.append(x | 0x80)


def e_grow(cur: int, last: int) -> bytes:
    d = cur - last
    return e_uleb(d) if 0 <= d <= 268435454 else e_uleb(268435455) + e_leb(d)


def e_str(s: str) -> bytes:
    b = s.encode()
    return e_uleb(len(b)) + b


def synthetic() -> tuple[bytes, dict]:
    ms0 = (dt.datetime(2026, 9, 25, 4, 0) - dt.datetime(1, 1, 1)) // dt.timedelta(milliseconds=1)   # UTC
    ex0 = ms0 + 3 * 3600_000                                                                     # MSK
    entry = "TEST:AAA:TQBR:1:0.5"
    h = qscalp.SIGNATURE + bytes([4]) + e_str("unit") + e_str("synthetic") + struct.pack("<q", ms0 * 10000 |
                                                                                          (1 << 62))
    h += bytes([3]) + bytes([0x10]) + e_str(entry) + bytes([0x20]) + e_str(entry) + bytes([0x60]) + e_str(entry)
    body = bytearray()
    last = ms0
    st = {"qp": 0, "dt": 0, "dn": 0, "dp": 0, "at": 0, "aa": 0, "ab": 0, "ap": 0}

    def frame(t, si, payload):
        nonlocal last
        body.extend(e_grow(t, last) + bytes([si]) + payload)
        last = t

    def quotes(levels):
        out = e_leb(len(levels))
        for p, v in levels:
            out += e_leb(p - st["qp"]) + e_leb(v)
            st["qp"] = p
        return out

    def deal(side, t=None, no=None, px=None, vol=None):
        f = side
        out = b""
        if t is not None:
            f |= 0x04
            out += e_grow(t, st["dt"])
            st["dt"] = t
        if no is not None:
            f |= 0x08
            out += e_grow(no, st["dn"])
            st["dn"] = no
        if px is not None:
            f |= 0x20
            out += e_leb(px - st["dp"])
            st["dp"] = px
        if vol is not None:
            f |= 0x40
            out += e_leb(vol)
        return bytes([f]) + out

    # book: bids 100.0x5, 99.5x3 ; asks 101.0x2
    frame(ms0 - 1000, 0, quotes([(200, -5), (199, -3), (202, 2)]))
    frame(ms0 + 10, 1, deal(1, t=ex0 + 5, no=12345678901234, px=202, vol=2))
    # ask 101.0 removed, ask 101.5x7 added, 100.5 appears as a bid x4, then flips to an ask x1 in the next frame
    frame(ms0 + 20, 0, quotes([(203, 7), (202, 0), (201, -4)]))
    frame(ms0 + 30, 0, quotes([(201, 1)]))
    frame(ms0 + 40, 1, deal(2, no=12345678901235, px=200, vol=1))          # same time, sell 100.0x1
    aux = bytes([0x01 | 0x02 | 0x04 | 0x10 | 0x20 | 0x40 | 0x80]) + e_grow(ex0 + 50, 0) + e_leb(10) + e_leb(8) + \
        e_leb(201) + e_leb(250) + e_leb(150) + struct.pack("<d", 1234.5) + struct.pack("<d", 1.0) + e_str("hello")
    frame(ms0 + 50, 2, aux)
    frame(ms0 + 60, 2, bytes([0x02]) + e_leb(-3))                              # ask total 10 -> 7
    frame(ms0 + 55, 1, deal(1, t=ex0 + 60, no=12345678901235 + 400_000_000, px=203, vol=3))   # time back, id escape
    frame(ms0 + 70, 1, deal(1, px=203, vol=3))                                 # replay of the previous deal
    frame(ms0 + 80, 2, bytes([0x20]) + e_leb(0) + e_leb(0) + struct.pack("<d", 0.0))   # limits "unknown"
    raw = gzip.compress(bytes(h + body))
    return raw, {"ex0": ex0, "ms0": ms0}


def test_synthetic() -> None:
    print("1. synthetic QSH v4")
    raw, info = synthetic()
    r = qscalp.QshReader(raw, dt.date(2026, 9, 25))
    q, d, a = r.read_all()
    check(r.header.app == "unit" and r.header.comment == "synthetic" and len(r.header.streams) == 3, "header")
    check(r.frames == 10 and not r.truncated and r.recv_backwards == 1, f"10 frames, 1 backwards ({r.frames}, "
                                                                          f"{r.recv_backwards}, {r.truncated})")
    qs = q.to_pylist()
    check(qs[0]["bid_price"] == [100.0, 99.5] and qs[0]["bid_size"] == [5, 3] and qs[0]["ask_price"] == [101.0],
          f"first book {qs[0]}")
    check(qs[0]["recv_ts"] == dt.datetime(2026, 9, 25, 6, 59, 59), f"recv_ts UTC->MSK {qs[0]['recv_ts']}")
    check(qs[1]["bid_price"] == [100.5, 100.0, 99.5] and qs[1]["ask_price"] == [101.5] and qs[1]["ask_size"] == [7],
          f"book after changes {qs[1]}")
    check(qs[2]["bid_price"] == [100.0, 99.5] and qs[2]["ask_price"] == [100.5, 101.5] and qs[2]["ask_size"] == [1, 7],
          f"level switched side {qs[2]}")
    ds = d.to_pylist()
    check(len(ds) == 3, f"replay dropped -> 3 deals ({len(ds)})")
    t0 = dt.datetime(2026, 9, 25, 7, 0) + dt.timedelta(milliseconds=5)
    check(ds[0]["ts"] == t0 and ds[0]["tradeno"] == 12345678901234 and ds[0]["price"] == 101.0
          and ds[0]["qty"] == 2 and ds[0]["buysell"] == "B", f"deal 1 {ds[0]}")
    check(ds[1]["ts"] == t0 and ds[1]["buysell"] == "S" and ds[1]["price"] == 100.0 and ds[1]["qty"] == 1,
          f"deal 2 inherits time {ds[1]}")
    check(ds[2]["tradeno"] == 12345678901235 + 400_000_000 and ds[2]["price"] == 101.5, f"deal 3 escape {ds[2]}")
    check(all(x["oi"] is None and x["order_id"] is None for x in ds), "OI / order id never sent -> null")
    check(r.streams[1].extra["replays_dropped"] == 1, "replay counted")
    ax = a.to_pylist()
    check(ax[0]["hi_limit"] == 125.0 and ax[0]["lo_limit"] == 75.0 and ax[0]["deposit"] == 1234.5
          and ax[0]["rate"] == 1.0 and ax[0]["message"] == "hello" and ax[0]["last_price"] == 100.5
          and ax[0]["oi"] is None and ax[0]["ask_total"] == 10, f"aux 1 {ax[0]}")
    check(ax[1]["ask_total"] == 7 and ax[1]["bid_total"] == 8 and ax[1]["message"] is None
          and ax[1]["hi_limit"] == 125.0, f"aux 2 keeps state {ax[1]}")
    check(ax[2]["hi_limit"] is None and ax[2]["lo_limit"] is None and ax[2]["deposit"] is None
          and ax[2]["rate"] == 1.0 and ax[2]["ask_total"] == 7 and ax[2]["fields"] == 0x20,
          f"aux 3: limits / deposit sent as 0 -> null {ax[2]}")
    try:
        qscalp.QshReader(raw[:12], dt.date(2026, 9, 25))
        check(False, "a file cut inside the header raises QshError")
    except qscalp.QshError:
        check(True, "a file cut inside the header raises QshError")
    # review: an instrument entry without a tick size must fail loudly, not decode every price as null
    plain = gzip.decompress(raw)
    bad = plain.replace(b"TEST:AAA:TQBR:1:0.5", b"TEST:AAA:TQBR:1:0.0")
    try:
        qscalp.QshReader(bad, dt.date(2026, 9, 25))
        check(False, "no valid tick size in the header raises QshError")
    except qscalp.QshError:
        check(True, "no valid tick size in the header raises QshError (prices would all be null)")


# ── 1b. offline checks of the review fixes ──────────────────────────────────────────────────────────────────────────
def test_review_fixes() -> None:
    print("1b. multi-member gzip, listing parsers")
    import random
    rnd = random.Random(7)
    data = rnd.randbytes(3_300_000)
    step = 1 << 20
    # a first member that ends exactly on the decoder's 1 MiB read-chunk boundary (the old inflate() returned
    # only that member, flagged complete) and one that ends inside a chunk
    k = next(k for k in range(step - 400, step) if len(gzip.compress(data[:k], 0, mtime=0)) == step)
    m1 = gzip.compress(data[:k], 0, mtime=0)
    check(len(m1) == step, f"test member 1 is exactly {step} bytes")
    for parts in ([k, 1_500_000], [k], [1_234_567, 2_000_000]):
        cuts = [0, *parts, len(data)]
        blob = b"".join(gzip.compress(data[a:b], 0, mtime=0) for a, b in zip(cuts, cuts[1:]))
        out, trunc = qscalp.inflate(blob)
        check(out == data and not trunc, f"multi-member gzip, members end at {parts}: all {len(data)} bytes back")
    out, trunc = qscalp.inflate(gzip.compress(data[:500_000], 6)[:-100])
    check(trunc and 0 < len(out) < 500_000, "cut gzip -> truncated=True, the complete prefix kept")

    day = "2015-09-30"
    head = f'<html><head><title>erinrv.qscalp.ru - /{day}/</title></head><body><H1>erinrv.qscalp.ru - /{day}/</H1>' \
           f'<hr>\r\n\r\n<pre><A HREF="/">[To Parent Directory]</A><br><br>'
    rows = f'        7617 <A HREF="/{day}/BR-12.15_FT.{day}.AuxInfo.qsh">BR-12.15_FT.{day}.AuxInfo.qsh</A><br>' \
           f'       35347 <A HREF="/{day}/VTBR.{day}.Deals.qsh">VTBR.{day}.Deals.qsh</A><br>'
    tail = "</pre><hr></body></html>"
    good = head + rows + tail
    check(qscalp.parse_day(good, day) == [(f"BR-12.15_FT.{day}.AuxInfo.qsh", 7617), (f"VTBR.{day}.Deals.qsh", 35347)],
          "day listing parsed: names and sizes")

    def raises(text, what):
        try:
            qscalp.parse_day(text, day)
            check(False, f"day listing {what} -> error")
        except RuntimeError as e:
            check(True, f"day listing {what} -> error ({e})")
    raises(good[: len(good) - 40], "cut before its end")
    raises(head + rows + f'   &lt;dir&gt; <A HREF="/{day}/sub/">sub</A><br>' + tail, "with a link not parsed as a file")
    raises(head + rows.replace(f">VTBR.{day}.Deals.qsh<", f">VTBR.{day}.Deals.qs<") + tail, "link text != target")
    rhead = '<html><head><title>erinrv.qscalp.ru - /</title></head><body><H1>erinrv.qscalp.ru - /</H1><hr>\r\n\r\n<pre>'
    rrows = ''.join(f' 9/26/2026  1:02 AM        &lt;dir&gt; <A HREF="/{d}/">{d}</A><br>' for d in
                    ("2015-09-30", "2015-10-01"))
    check(qscalp.parse_root(rhead + rrows + tail) == ["2015-09-30", "2015-10-01"], "root listing parsed")
    for text, what in ((rhead + rrows, "cut"), (rhead + rrows + ' <A HREF="/2015-10-02/">2015-10-02</A>' + tail,
                                                 "with a day link not recognised")):
        try:
            qscalp.parse_root(text)
            check(False, f"root listing {what} -> error")
        except RuntimeError:
            check(True, f"root listing {what} -> error")


# ── 2-3. real files ─────────────────────────────────────────────────────────────────────────────────────────────────
PLAN = {   # day -> [(symbols, streams)]
    "2026-09-25": [({"GAZP", "SiZ6"}, {"Deals", "Quotes", "AuxInfo"})],             # TRANSAQ: shares + FORTS
    "2017-03-15": [({"SBER"}, {"Deals", "Quotes", "AuxInfo"})],                    # SmartCOM, 2015-2018 era
    "2023-05-15": [({"SBER", "Si-6.23_FT"}, {"Deals", "AuxInfo"})],                # SmartCOM, 2022+ era
    "2023-05-16": [({"Si-6.23_FT"}, {"Deals"})],                                   # FORTS session = evening + day
    "2015-11-05": [({"VTBR"}, {"Deals"})],                                         # first era: no trade numbers
}
N_FILES = 15
FORTS_CALENDAR_DAY_FROM = dt.date(2026, 3, 23)       # research/futures.md: TRADEDATE = calendar day since then


async def check_mirror_decode(root: Path):
    p = get_paths(root)
    days = sorted(PLAN)
    print("2. inventory + mirror")
    s = await qscalp.inventory_async(p, days=days)
    check(s["listed_days"] >= len(days) and s["days"] > 1700, f"inventory: {s['days']} days on server, "
                                                               f"{s['listed_days']} listed, {s['gb']} GB")
    for d in days:
        rec = json.loads((qscalp.inv_dir(p) / "days" / f"{d}.json").read_text())
        check(len(rec["files"]) > 50 and all(qscalp.parse_name(n) for n, _ in rec["files"]),
              f"listing {d}: {len(rec['files'])} files, all names parse")
    idx = pq.read_table(qscalp.files_index_path(p))
    check(idx.num_rows == s["files"] and pc.sum(idx["size"]).as_py() == s["bytes"]
          and idx["stream"].null_count == 0,
          f"files index: {idx.num_rows} rows = listed files, sizes add up to {s['bytes']}")
    si = idx.filter(pc.equal(idx["symbol"], "Si-6.23_FT"))
    check(si.num_rows > 0 and set(si["iss_shortname"].to_pylist()) == {"Si-6.23"}, "files index: Si-6.23_FT -> "
                                                                                   "ISS SHORTNAME Si-6.23")
    got = 0
    for d in days:
        for syms, streams in PLAN[d]:
            m = await qscalp.mirror_async(p, days=[d], symbols=syms, streams=streams, workers=2)
            check(m["failed"] == 0 and m["bad_payload"] == 0, f"mirror {d} {sorted(syms)} {sorted(streams)}: "
                                                              f"{m['downloaded']} new, {m['present']} present, "
                                                              f"{m['mb_per_s']} MB/s")
            got += m["listed_files"]
    check(got == N_FILES, f"{N_FILES} files selected ({got})")
    again = [await qscalp.mirror_async(p, days=[d], symbols=syms, streams=streams)
             for d in days for syms, streams in PLAN[d]]
    check(sum(m["downloaded"] for m in again) == 0 and sum(m["requests"] for m in again) == 0,
          "second mirror run: nothing downloaded, no request")
    for d in days:
        rec = json.loads((qscalp.inv_dir(p) / "days" / f"{d}.json").read_text())
        for n, size in rec["files"]:
            f = qscalp.raw_file(p, d, n)
            if f.exists():
                check(f.stat().st_size == size, f"raw {n}: size {size} as listed")

    print("3. decode")
    r = qscalp.decode(p, days=set(days), workers=2, force=True)
    check(r["failed"] == 0 and r["decoded"] == N_FILES and r["truncated"] == 0, f"decode: {r}")
    r2 = qscalp.decode(p, days=set(days), workers=1)
    check(r2["up_to_date"] == N_FILES and r2["decoded"] == 0, "second decode run: all up to date")
    outs = sorted(f for f in (p.lake / "qscalp").rglob("*.parquet") if f.stem in PLAN)
    check(len(outs) == N_FILES and all(pq.ParquetFile(f).metadata.num_rows > 0 for f in outs),
          f"{len(outs)} non-empty Parquet files")
    check(all(read_meta(f)["decoder"] == qscalp.DECODER_VERSION for f in outs), "decoder version in metadata")
    check(not list((p.lake / "qscalp").rglob("*.tmp*")), "no temp files left")
    full = qscalp.raw_file(p, "2026-09-25", "GAZP.2026-09-25.Quotes.qsh").read_bytes()
    rd = qscalp.QshReader(full[: len(full) // 2], dt.date(2026, 9, 25))
    part = rd.read_all()[0]
    n_full = pq.ParquetFile(qscalp.lake_path(p, "quotes", "GAZP", "2026-09-25")).metadata.num_rows
    check(rd.truncated and 0 < part.num_rows < n_full, f"half a gzip -> truncated, {part.num_rows} of {n_full} "
                                                       "frames kept")

    # review: the book is flushed in chunks of buffered levels (memory); the result must not depend on the chunking
    zq = qscalp.raw_file(p, "2026-09-25", "SiZ6.2026-09-25.Quotes.qsh").read_bytes()
    old_chunk = qscalp._Quotes.chunk
    try:
        qscalp._Quotes.chunk = 1 << 40
        whole = qscalp.QshReader(zq, dt.date(2026, 9, 25)).read_all()[0]
        qscalp._Quotes.chunk = 150_000
        rd = qscalp.QshReader(zq, dt.date(2026, 9, 25))
        n_batches = sum(1 for _ in rd.batches())
        small = qscalp.QshReader(zq, dt.date(2026, 9, 25)).read_all()[0]
    finally:
        qscalp._Quotes.chunk = old_chunk
    lake = pq.read_table(qscalp.lake_path(p, "quotes", "SiZ6", "2026-09-25"))
    check(n_batches > 10 and small.equals(whole) and lake.equals(whole),
          f"SiZ6 quotes: {n_batches} level-chunks == one chunk == the lake file ({whole.num_rows} frames)")
    md = pq.ParquetFile(qscalp.lake_path(p, "quotes", "SiZ6", "2026-09-25")).metadata
    encs = {e for i in range(md.num_row_groups) for c in range(md.num_columns)
            for e in md.row_group(i).column(c).encodings}
    check("RLE_DICTIONARY" not in encs and "PLAIN_DICTIONARY" not in encs,
          f"quotes written without dictionary encoding ({sorted(encs)}; 25-45 % smaller)")

    # review: an output is up to date only for the very raw file it was decoded from (size + mtime in metadata),
    # also when the output is newer than a replaced raw file (decode reading while mirror replaces the file)
    f = qscalp.raw_file(p, "2017-03-15", "SBER.2017-03-15.Deals.qsh")
    out = qscalp.lake_path(p, "deals", "SBER", "2017-03-15")
    orig, before = f.read_bytes(), pq.read_table(out)
    other = qscalp.raw_file(p, "2023-05-15", "SBER.2023-05-15.Deals.qsh").read_bytes()
    t_out = out.stat().st_mtime_ns
    try:
        f.write_bytes(other)
        os.utime(f, ns=(t_out - 10**10, t_out - 10**10))            # the new raw file looks older than the output
        r1 = qscalp.decode_file(str(p.root), str(f))
        n_other = pq.ParquetFile(out).metadata.num_rows
    finally:
        f.write_bytes(orig)
    r2 = qscalp.decode_file(str(p.root), str(f))
    r3 = qscalp.decode_file(str(p.root), str(f))
    check(r1["status"] == "decoded" and n_other != before.num_rows, f"raw replaced under a newer output -> "
                                                                   f"re-decoded ({r1['status']})")
    check(r2["status"] == "decoded" and pq.read_table(out).equals(before) and r3["status"] == "up_to_date",
          "original raw back -> re-decoded to the same table, then up to date")
    return p


# ── 4. deals vs ISS ─────────────────────────────────────────────────────────────────────────────────────────────────
async def iss_history(cli: Client, engine: str, market: str, board: str | None, secid: str, day: str) -> dict:
    path = f"/history/engines/{engine}/markets/{market}/" + (f"boards/{board}/" if board else "") + \
        f"securities/{secid}"
    doc = await cli.get(path, {"from": day, "till": day})
    rows = [r for r in block_table(doc, "history").to_pylist() if str(r.get("tradedate")) == day]
    if board is None:   # FORTS: one board
        rows = rows[:1]
    return rows[0] if rows else {}


async def check_minstep(cli: Client, p, engine, market, board, sym, day) -> None:
    path = f"/engines/{engine}/markets/{market}/" + (f"boards/{board}/" if board else "") + f"securities/{sym}"
    rows = block_table(await cli.get(path, {"iss.only": "securities"}), "securities").to_pylist()
    step = read_meta(qscalp.lake_path(p, "deals", sym, day))["instrument"]["step"]
    if not rows:   # ISS empties the current securities list in its night/weekend maintenance window
        print(f"  note {sym}: ISS securities list empty right now, MINSTEP comparison skipped")
        return
    check(abs(step - rows[0]["minstep"]) < 1e-12, f"{sym} header step {step} == ISS MINSTEP {rows[0]['minstep']}")


def deals(p, sym, day) -> pa.Table:
    return pq.read_table(qscalp.lake_path(p, "deals", sym, day))


def is_auction(t: dt.datetime) -> bool:
    hm = t.hour * 60 + t.minute
    return (9 * 60 + 45 <= hm < 10 * 60) or (18 * 60 + 40 <= hm < 18 * 60 + 50) or (19 * 60 <= hm < 19 * 60 + 5) \
        or (6 * 60 + 50 <= hm < 7 * 60) or hm >= 23 * 60 + 50


def check_deals_basic(p, sym, day) -> pa.Table:
    t = deals(p, sym, day)
    m = read_meta(qscalp.lake_path(p, "deals", sym, day))
    c = m["checks"]
    step = m["instrument"]["step"]
    ts = t.column("ts").cast(pa.int64()).to_numpy()
    no = t.column("tradeno").to_numpy()
    check(t.num_rows > 1000, f"{sym} {day}: {t.num_rows} deals")
    check(t.column("ts").null_count == 0 and (np.diff(ts) >= 0).all(), f"{sym} {day}: deal time monotone")
    check((np.diff(no) > 0).all() and len(np.unique(no)) == len(no), f"{sym} {day}: trade numbers increasing/unique")
    check(c["ts_backwards"] == 0 and c["tradeno_not_increasing"] == 0 and c["tradeno_conflicts"] == 0,
          f"{sym} {day}: metadata checks {({k: v for k, v in c.items() if k != 'recv_gaps'})}")
    ticks = t.column("price_ticks").to_numpy()
    px = t.column("price").to_numpy()
    check(np.allclose(px, ticks * step, rtol=0, atol=step * 1e-6) and (ticks > 0).all(),
          f"{sym} {day}: price = ticks x step {step} (on grid)")
    gaps = np.diff(np.unique(ticks))
    check(len(gaps) > 0 and gaps.min() == 1, f"{sym} {day}: smallest gap between trade prices = 1 tick "
                                             f"(the header step {step} is the real price grid)")
    check(t.column("buysell").null_count == 0, f"{sym} {day}: every deal has a side")
    d0 = dt.date.fromisoformat(day)
    first, last = t.column("ts")[0].as_py(), t.column("ts")[t.num_rows - 1].as_py()
    check(first.date() == d0 and last.date() == d0, f"{sym} {day}: deals within the calendar day {first}..{last}")
    return t


async def iss_forts_ticks(cli: Client, root: Path, secid: str, day: str, first_no: int, last_no: int) -> pa.Table:
    """Every trade of one contract from the anonymous ISS tick history (FORTS numbers are grouped by instrument,
    so the walk starts right before the contract's first number and stops after its last one)."""
    ref = root / "iss_ref" / f"iss_forts_{secid}_{day}.parquet"
    if ref.exists():
        return pq.read_table(ref)
    parts, cur = [], first_no - 1
    for _ in range(200):
        t = block_table(await cli.get("/history/engines/futures/markets/forts/trades",
                                      {"date": day, "tradeno": cur}), "trades")
        if t.num_rows == 0:
            break
        parts.append(t.filter(pc.equal(t["secid"], secid)))
        cur = t["tradeno"][t.num_rows - 1].as_py()
        if cur >= last_no or t.num_rows < 5000:
            break
    out = concat(parts)
    ref.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(out, ref)
    return out


async def check_vs_iss(p, root: Path) -> dict:
    print("4. deals vs ISS")
    hist = {}
    cli = Client("iss", rate=2)
    try:
        for sym, day, exact in (("GAZP", "2026-09-25", True), ("SBER", "2017-03-15", True),
                                ("SBER", "2023-05-15", False)):
            t = check_deals_basic(p, sym, day)
            h = hist[(sym, day)] = await iss_history(cli, "stock", "shares", "TQBR", sym, day)
            n, nt = t.num_rows, h.get("numtrades")
            if exact:
                check(n == nt, f"{sym} {day}: {n} deals == ISS NUMTRADES {nt}")
            else:
                check(nt and abs(n - nt) / nt <= 0.0005, f"{sym} {day}: {n} deals vs ISS NUMTRADES {nt} "
                                                         f"({(n - nt) / nt:+.4%}, SmartCOM feed losses <= 0.05 %)")
            q = int(pc.sum(t.column("qty")).as_py())
            lot = h["volume"] / q
            lot10 = 10 ** round(np.log10(lot))
            check(abs(lot - lot10) / lot10 <= 0.0005, f"{sym} {day}: ISS VOLUME / sum(qty) = {lot:.5f} ~ lot {lot10}")
            px = t.column("price").to_numpy()
            check(px.min() >= h["low"] - 1e-9 and px.max() <= h["high"] + 1e-9,
                  f"{sym} {day}: prices {px.min()}..{px.max()} within ISS LOW..HIGH {h['low']}..{h['high']}")
            check(t.column("oi").null_count == t.num_rows and t.column("order_id").null_count == t.num_rows,
                  f"{sym} {day}: no OI / order id in a share feed -> null")
        await check_minstep(cli, p, "stock", "shares", "TQBR", "GAZP", "2026-09-25")
        # 2015-2016 files (QshWriter 5630): no trade numbers -> null; time monotone; count vs ISS
        v = deals(p, "VTBR", "2015-11-05")
        vm = read_meta(qscalp.lake_path(p, "deals", "VTBR", "2015-11-05"))
        vts = v["ts"].cast(pa.int64()).to_numpy()
        check(v["tradeno"].null_count == v.num_rows and vm["checks"]["tradeno_missing"] == v.num_rows
              and vm["checks"]["ts_backwards"] == 0 and (np.diff(vts) >= 0).all() and v["buysell"].null_count == 0,
              f"VTBR 2015-11-05: {v.num_rows} deals, no trade numbers (null), time monotone, sides present")
        h = await iss_history(cli, "stock", "shares", "TQBR", "VTBR", "2015-11-05")
        n, nt = v.num_rows, h.get("numtrades")
        check(nt and abs(n - nt) / nt <= 0.005, f"VTBR 2015-11-05: {n} deals vs ISS NUMTRADES {nt} ({(n - nt) / nt:+.3%})")

        # FORTS session: before 2026-03-23 = evening of the previous file (>= 19:00) + this file before 19:00;
        # since then the trading day is the calendar day (one file)
        for sym, secid, prev, day in (("Si-6.23_FT", "SiM3", "2023-05-15", "2023-05-16"),
                                      ("SiZ6", "SiZ6", None, "2026-09-25")):
            b = check_deals_basic(p, sym, day)
            if prev:
                a = check_deals_basic(p, sym, prev)
                ma = pc.greater_equal(a["ts"], pa.scalar(dt.datetime.fromisoformat(prev + " 19:00"), pa.timestamp("ms")))
                mb = pc.less(b["ts"], pa.scalar(dt.datetime.fromisoformat(day + " 19:00"), pa.timestamp("ms")))
                sess = pa.concat_tables([a.filter(ma), b.filter(mb)])
            else:
                check(dt.date.fromisoformat(day) >= FORTS_CALENDAR_DAY_FROM, "calendar-day FORTS convention")
                sess = b
            h = hist[(secid, day)] = await iss_history(cli, "futures", "forts", None, secid, day)
            n, nt = sess.num_rows, h.get("numtrades")
            check(nt and abs(n - nt) / nt <= 0.005, f"{sym} session {day}: {n} deals vs ISS NUMTRADES {nt} "
                                                    f"({(n - nt) / nt:+.3%})")
            v, vt = int(pc.sum(sess["qty"]).as_py()), h.get("volume")
            check(vt and abs(v - vt) / vt <= 0.01, f"{sym} session {day}: volume {v} vs ISS {vt} ({(v - vt) / vt:+.3%}; "
                                                   "ISS VOLUME includes off-market deals)")
        await check_minstep(cli, p, "futures", "forts", None, "SiZ6", "2026-09-25")
        # OI per trade (TRANSAQ): last trade of the session = ISS OPENPOSITION; SmartCOM sends no OI with deals
        z = deals(p, "SiZ6", "2026-09-25")
        check(z["oi"].null_count == 0 and z["oi"][z.num_rows - 1].as_py() == hist[("SiZ6", "2026-09-25")]["openposition"],
              f"SiZ6 2026-09-25: last trade OI {z['oi'][z.num_rows - 1]} == ISS OPENPOSITION "
              f"{hist[('SiZ6', '2026-09-25')]['openposition']}")
        check(deals(p, "Si-6.23_FT", "2023-05-15")["oi"].null_count > 0, "Si-6.23 2023 (SmartCOM): deal OI null")

        # trade by trade: SiZ6 2026-09-25 vs the anonymous ISS tick history
        no = z["tradeno"].to_numpy()
        it = await iss_forts_ticks(cli, root, "SiZ6", "2026-09-25", int(no[0]), int(no[-1]))
    finally:
        await cli.aclose()
    a = {r["tradeno"]: r for r in z.select(["tradeno", "ts", "price", "qty", "buysell", "oi"]).to_pylist()}
    off = pc.equal(it["offmarketdeal"], 1)
    n_off = pc.sum(off.cast(pa.int64())).as_py() or 0
    check(n_off > 0 and not (set(it.filter(off)["tradeno"].to_pylist()) & set(a)),
          f"SiZ6 2026-09-25: the {n_off} off-market deals of the ISS tick history (OFFMARKETDEAL=1) are not in "
          "the QScalp feed")
    it = it.filter(pc.invert(off))
    b = {r["tradeno"]: r for r in it.select(["tradeno", "tradedate", "tradetime", "price", "quantity"]).to_pylist()}
    miss, extra = sorted(set(b) - set(a)), sorted(set(a) - set(b))
    common = set(a) & set(b)
    bad_px = sum(1 for k in common if abs(a[k]["price"] - b[k]["price"]) > 1e-9 or a[k]["qty"] != b[k]["quantity"])
    bad_t = sum(1 for k in common if a[k]["ts"].replace(microsecond=0) !=
                dt.datetime.combine(b[k]["tradedate"], dt.time.fromisoformat(b[k]["tradetime"][:8])))
    check(not miss and not extra and bad_px == 0 and bad_t == 0,
          f"SiZ6 2026-09-25 vs ISS tick history (on-market): QScalp {len(a)} / ISS {len(b)} trades; missing {len(miss)}, "
          f"extra {len(extra)}, price/qty mismatches {bad_px}, second mismatches {bad_t}")
    ap = root / "iss_ref" / "apim_SiZ6_session_2026-09-25.parquet"
    if ap.exists():
        r = {x["tradeno"]: x for x in pq.read_table(ap).select(["tradeno", "buysell", "openposition"]).to_pylist()}
        common = set(a) & set(r)
        bad = sum(1 for k in common if a[k]["buysell"] != r[k]["buysell"] or a[k]["oi"] != r[k]["openposition"])
        check(len(common) == len(a) == len(r) and bad == 0,
              f"SiZ6 2026-09-25 vs AlgoPack trades (cached): {len(common)} common, side/OI mismatches {bad}")
    else:
        print("  note: no cached AlgoPack reference for SiZ6 2026-09-25; side / OI comparison skipped")
    return hist


# ── 5. order book + aux ─────────────────────────────────────────────────────────────────────────────────────────────
def best(lists) -> np.ndarray:
    return np.array([x[0] if x else np.nan for x in lists])


def check_book(p, sym, day, max_depth) -> None:
    path = qscalp.lake_path(p, "quotes", sym, day)
    q = pq.read_table(path)
    m = read_meta(path)
    step = m["instrument"]["step"]
    check(q.num_rows > 10000, f"{sym} {day}: {q.num_rows} book snapshots")
    bp, bs, ap, as_ = (q.column(c).to_pylist() for c in ("bid_price", "bid_size", "ask_price", "ask_size"))
    rts = q.column("recv_ts").to_pylist()
    bad_sort = bad_grid = crossed_cont = crossed_auc = 0
    gaps = []
    for i in range(q.num_rows):
        b, a = bp[i], ap[i]
        if any(x <= y for x, y in zip(b, b[1:])) or any(x >= y for x, y in zip(a, a[1:])) \
                or min(bs[i] + as_[i] + [1]) <= 0:
            bad_sort += 1
        if any(abs(x / step - round(x / step)) > 1e-6 for x in b[:1] + a[:1]):
            bad_grid += 1
        if b and a and b[0] >= a[0]:
            if is_auction(rts[i]):
                crossed_auc += 1
            else:
                crossed_cont += 1
        if len(b) >= 5 and i % 10 == 0:
            gaps.append((b[0] - b[-1]) / step / (len(b) - 1))
    check(bad_sort == 0, f"{sym} {day}: bids strictly descending, asks ascending, sizes > 0 ({bad_sort} bad)")
    check(bad_grid == 0, f"{sym} {day}: best prices on the {step} grid")
    c = m["checks"]
    check(c["max_bid_depth"] <= max_depth and c["max_ask_depth"] <= max_depth,
          f"{sym} {day}: depth <= {max_depth} ({c['max_bid_depth']}/{c['max_ask_depth']})")
    g = float(np.median(gaps))
    check(0.999 <= g <= 1.5, f"{sym} {day}: adjacent book levels {g:.2f} ticks apart (median) -- deltas accumulate "
                             "correctly")
    check(crossed_cont == 0, f"{sym} {day}: never crossed outside auctions ({crossed_cont}; {crossed_auc} in auctions)")
    # trades vs the conflated book (both on the receive clock)
    d = deals(p, sym, day)
    qt = q.column("recv_ts").cast(pa.int64()).to_numpy()
    dtm = d.column("recv_ts").cast(pa.int64()).to_numpy()
    dpx = d.column("price").to_numpy()
    dts = d.column("ts").to_pylist()
    bb, ba = best(bp), best(ap)
    idx = np.searchsorted(qt, dtm, side="right") - 1
    lo, hi = np.searchsorted(qt, dtm - 1000, side="left"), np.searchsorted(qt, dtm + 1000, side="right")
    lvl = win = total = 0
    for k in range(d.num_rows):
        j = idx[k]
        if j < 1 or is_auction(dts[k]):
            continue
        total += 1
        levels = {round(x, 6) for x in bp[j] + ap[j] + bp[j - 1] + ap[j - 1]}
        lvl += round(dpx[k], 6) in levels
        a0, b0 = max(lo[k] - 1, 0), max(hi[k], lo[k])
        win += np.nanmin(bb[a0:b0]) - 1e-9 <= dpx[k] <= np.nanmax(ba[a0:b0]) + 1e-9
    check(total > 1000 and lvl / total >= 0.9, f"{sym} {day}: {lvl / max(total, 1):.2%} of {total} continuous-session "
                                               "trades are at a price level of the prevailing book")
    # conflated broker book (a frame every ~200 ms): in fast FORTS markets ~8 % of trades print a few ticks
    # outside the range the book showed within +-1 s (SiZ6 2026-09-25: 92.1 %; GAZP 96.0 %, SBER 2017 96.7 %)
    check(win / max(total, 1) >= 0.9, f"{sym} {day}: {win / max(total, 1):.2%} inside [min bid, max ask] of the "
                                      "book within +-1 s")


def check_totals(p, sym, day) -> None:
    q = pq.read_table(qscalp.lake_path(p, "quotes", sym, day))
    a = pq.read_table(qscalp.lake_path(p, "aux", sym, day))
    qt = q.column("recv_ts").cast(pa.int64()).to_numpy()
    sb = np.array([sum(x) for x in q.column("bid_size").to_pylist()])
    sa = np.array([sum(x) for x in q.column("ask_size").to_pylist()])
    at = a.column("recv_ts").cast(pa.int64()).to_numpy()
    bt = a.column("bid_total").to_numpy(zero_copy_only=False)
    tt = a.column("ask_total").to_numpy(zero_copy_only=False)
    j = np.searchsorted(qt, at, side="right") - 1
    ok = (j >= 0) & ~np.isnan(bt) & ~np.isnan(tt)
    share = float(np.mean((bt[ok] >= sb[j[ok]]) & (tt[ok] >= sa[j[ok]])))
    check(ok.sum() > 1000 and share >= 0.99, f"{sym} {day}: exchange bid/ask totals (aux) >= visible book volume "
                                             f"in {share:.2%} of {ok.sum()} aux rows")


def prevailing(a: pa.Table, col: str, t: np.ndarray) -> np.ndarray:
    at = a.column("recv_ts").cast(pa.int64()).to_numpy()
    v = a.column(col).to_numpy(zero_copy_only=False)
    j = np.searchsorted(at, t, side="right") - 1
    out = np.full(len(t), np.nan)
    out[j >= 0] = v[j[j >= 0]]
    return out


def check_book_aux(p, hist) -> None:
    print("5. order book + aux")
    check_book(p, "GAZP", "2026-09-25", 20)
    check_book(p, "SBER", "2017-03-15", 20)
    check_book(p, "SiZ6", "2026-09-25", 50)
    check_totals(p, "GAZP", "2026-09-25")
    check_totals(p, "SiZ6", "2026-09-25")
    check_totals(p, "SBER", "2017-03-15")
    # TRANSAQ share aux: totals only
    g = pq.read_table(qscalp.lake_path(p, "aux", "GAZP", "2026-09-25"))
    check(g["hi_limit"].null_count == g.num_rows and g["last_price"].null_count == g.num_rows,
          "GAZP 2026 aux (TRANSAQ, shares): no limits / last price in the feed -> null")
    # FORTS aux: every trade inside the prevailing price limits; TRANSAQ margin 0 -> null
    for sym, day in (("SiZ6", "2026-09-25"), ("Si-6.23_FT", "2023-05-15")):
        a = pq.read_table(qscalp.lake_path(p, "aux", sym, day))
        d = deals(p, sym, day)
        t = d.column("recv_ts").cast(pa.int64()).to_numpy()
        hi, lo = prevailing(a, "hi_limit", t), prevailing(a, "lo_limit", t)
        px = d.column("price").to_numpy()
        ok = ~np.isnan(hi) & ~np.isnan(lo)
        check(ok.mean() > 0.99 and ((px[ok] >= lo[ok]) & (px[ok] <= hi[ok])).all() and (hi[ok] > lo[ok]).all(),
              f"{sym} {day}: all {ok.sum()} trades inside the prevailing aux price limits")
    z = pq.read_table(qscalp.lake_path(p, "aux", "SiZ6", "2026-09-25"))
    check(z["deposit"].null_count == z.num_rows, "SiZ6 2026 aux: TRANSAQ margin 0.0 -> null")
    s = pq.read_table(qscalp.lake_path(p, "aux", "Si-6.23_FT", "2023-05-15")).to_pandas()
    h = hist[("SiM3", "2023-05-15")] if ("SiM3", "2023-05-15") in hist else None
    before = s[s.recv_ts < dt.datetime(2023, 5, 15, 18, 50)]
    check(before.deposit.notna().all() and (before.deposit > 1000).all(), "Si-6.23 2023 aux: margin (deposit) set")
    if h:
        oi, last = before.oi.iloc[-1], before.last_price.iloc[-1]
        check(abs(oi - h["openposition"]) / h["openposition"] < 1e-4 and abs(last - h["close"]) < 1e-9,
              f"Si-6.23 2023-05-15 aux at 18:50: OI {oi} ~ ISS OPENPOSITION {h['openposition']}, last price {last} == "
              f"ISS CLOSE {h['close']}")
    sb = pq.read_table(qscalp.lake_path(p, "aux", "SBER", "2017-03-15")).to_pandas()
    ld = deals(p, "SBER", "2017-03-15")
    check(abs(sb.last_price.iloc[-1] - ld["price"][ld.num_rows - 1].as_py()) < 1e-9,
          f"SBER 2017 aux: last price {sb.last_price.iloc[-1]} == last deal {ld['price'][ld.num_rows - 1]}")


async def check_real(root: Path) -> None:
    p = await check_mirror_decode(root)
    hist = await check_vs_iss(p, root)
    # the FORTS history row of SiM3 2023-05-15 for the aux OI check (the loop above only fetched 2023-05-16)
    cli = Client("iss", rate=2)
    try:
        hist[("SiM3", "2023-05-15")] = await iss_history(cli, "futures", "forts", None, "SiM3", "2023-05-15")
    finally:
        await cli.aclose()
    check_book_aux(p, hist)
    await check_edges_qa(p)


# ── 8. edge days + the qa flag (review) ─────────────────────────────────────────────────────────────────────────────
EDGE = {"2015-09-30": {"SBER"},                       # the first day of the archive (QshWriter 5630, no numbers)
        "2017-10-07": {"SBER", "Si-12.17_FT"}}        # a non-trading Saturday: broker replay / test feed recorded
# ISS daily history for the qa reference, written by the real `history` / `history_weekend` datasets (a few days
# of each month only; cached: a month file that exists is not fetched again)
HIST_JOBS = [("history", "stock", "shares", lo, hi) for lo, hi in (
    ("2015-09-30", "2015-09-30"), ("2015-11-05", "2015-11-05"), ("2017-03-15", "2017-03-15"),
    ("2017-10-06", "2017-10-07"), ("2023-05-15", "2023-05-16"), ("2026-09-25", "2026-09-25"))] + \
    [("history", "futures", "forts", lo, hi) for lo, hi in (
        ("2017-10-06", "2017-10-07"), ("2023-05-15", "2023-05-16"), ("2026-09-25", "2026-09-25"))]
QA_EXPECT = {("2026-09-25", "GAZP"): "ok", ("2017-03-15", "SBER"): "ok", ("2023-05-15", "SBER"): "ok",
             ("2026-09-25", "SiZ6"): "ok", ("2015-11-05", "VTBR"): "loss", ("2015-09-30", "SBER"): "loss",
             ("2023-05-15", "Si-6.23_FT"): "day_ok", ("2017-10-07", "SBER"): "replay",
             ("2017-10-07", "Si-12.17_FT"): "not_trading_day"}


async def history_reference(p) -> int:
    from moexdata.datasets import REGISTRY
    from moexdata.datasets.base import Ctx
    from moexdata.state import Task
    cli = Client("iss", rate=2)
    try:
        for ds, eng, mkt, lo, hi in HIST_JOBS:
            y, m = int(lo[:4]), int(lo[5:7])
            out = p.lake / ds / f"engine={eng}" / f"market={mkt}" / f"year={y}" / f"{y:04d}-{m:02d}.parquet"
            if out.exists():
                continue
            t = Task(ds, f"{eng}/{mkt}/{lo}", "iss", 0, {"engine": eng, "market": mkt, "year": y, "month": m,
                                                         "lo": lo, "hi": hi, "extra": {}})
            await REGISTRY[ds].run(Ctx(p, None, {"iss": cli}), t)
    finally:
        await cli.aclose()
    return cli.stats.requests


async def check_edges_qa(p) -> None:
    print("8. edge days (first day of the archive, a non-trading Saturday) + qa flag vs ISS history")
    s = await qscalp.inventory_async(p, days=sorted(EDGE), refresh_days=0)
    check(not s["failed_days"], f"inventory {sorted(EDGE)}")
    for d, syms in EDGE.items():
        m = await qscalp.mirror_async(p, days=[d], symbols=syms, streams={"Deals"}, workers=2)
        check(m["failed"] == 0 and m["listed_files"] == len(syms), f"mirror {d} {sorted(syms)} deals")
    r = qscalp.decode(p, days=set(EDGE), streams={"Deals"}, workers=1)
    check(r["failed"] == 0, f"decode edge days: {r['decoded']} decoded, {r['up_to_date']} up to date")
    # receive clock vs exchange clock: UTC->MSK conversion right in every era (median lag ~0.2-1.5 s)
    for day, sym in (("2015-09-30", "SBER"), ("2017-03-15", "SBER"), ("2023-05-15", "SBER"), ("2026-09-25", "GAZP"),
                     ("2026-09-25", "SiZ6"), ("2017-10-07", "Si-12.17_FT")):
        c = read_meta(qscalp.lake_path(p, "deals", sym, day))["checks"]
        check(-3 <= c["recv_lag_median_s"] <= 10 and c["ts_other_day"] == 0,
              f"{sym} {day}: median receive lag {c['recv_lag_median_s']:+.3f} s, 0 deals dated another day")
    rp = qscalp.lake_path(p, "deals", "SBER", "2017-10-07")
    c, n = read_meta(rp)["checks"], pq.ParquetFile(rp).metadata.num_rows
    check(c["ts_other_day"] == n and c["ts_other_dates"] == ["2017-09-18"] and c["recv_lag_median_s"] > 86400,
          f"SBER 2017-10-07 (Saturday): all {n} deals are trades of {c['ts_other_dates']} replayed "
          f"(lag {c['recv_lag_median_s'] / 86400:.1f} days) -> flagged in checks")
    req = await history_reference(p)
    res = qscalp.qa(p)
    t = pq.read_table(qscalp.qa_path(p))
    got = {(str(r["date"]), r["symbol"]): r for r in t.to_pylist()}
    for k, exp in QA_EXPECT.items():
        r = got.get(k) or {}
        check(r.get("flag") == exp, f"qa {k[1]} {k[0]}: {r.get('flag')} (expected {exp}); deals {r.get('deals')} vs "
                                    f"ISS {r.get('iss_numtrades')} ({r.get('diff_pct')} %)")
    check(t.num_rows == res["symbol_days"] and len({(r["date"], r["symbol"]) for r in t.to_pylist()}) == t.num_rows,
          f"qa: one row per symbol-day ({t.num_rows}), {res['flags']}; {req} ISS history requests")
    before = t.num_rows
    qscalp.qa(p, lo="2026-09-25", hi="2026-09-25")
    check(pq.read_table(qscalp.qa_path(p)).num_rows == before, "incremental qa keeps the rows of other dates")


# ── --full: every trade vs ISS tick history ─────────────────────────────────────────────────────────────────────────
async def check_ticks(root: Path) -> None:
    print("7. trade-by-trade vs ISS tick history (shares, 2026-09-20)")
    p = get_paths(root)
    day, syms = "2026-09-20", {"GAZP", "SBER", "LKOH", "VTBR", "ROSN"}
    await qscalp.inventory_async(p, days=[day], refresh_days=0)
    m = await qscalp.mirror_async(p, days=[day], symbols=syms, streams={"Deals"}, workers=2)
    check(m["failed"] == 0, f"mirror {day}: {m['listed_files']} deals files")
    qscalp.decode(p, days={day}, streams={"Deals"}, workers=1, force=True)
    ref = root / "iss_ref" / f"shares_trades_{day}.parquet"
    if not ref.exists():
        cli = Client("iss", rate=2)
        tables, last = [], None
        try:
            while True:
                q = {"date": day, **({"tradeno": last} if last is not None else {})}
                doc = await cli.get("/history/engines/stock/markets/shares/trades", q)
                t = block_table(doc, "trades")
                if t.num_rows == 0:
                    break
                tables.append(t)
                last = t.column("tradeno")[t.num_rows - 1].as_py()
                if t.num_rows < 5000:
                    break
        finally:
            await cli.aclose()
        ref.parent.mkdir(parents=True, exist_ok=True)
        pq.write_table(concat(tables), ref)
    iss = pq.read_table(ref)
    for sym in sorted(syms):
        f = qscalp.lake_path(p, "deals", sym, day)
        if not f.exists():
            check(False, f"{sym} {day}: no QScalp deals")
            continue
        qd = pq.read_table(f)
        it = iss.filter(pc.and_(pc.equal(iss.column("secid"), sym),
                                        pc.equal(iss.column("boardid"), "TQBR")))
        a = {r["tradeno"]: r for r in qd.select(["tradeno", "price", "qty", "buysell"]).to_pylist()}
        b = {r["tradeno"]: r for r in it.select(["tradeno", "tradetime", "price", "quantity", "buysell"]).to_pylist()}
        common = set(a) & set(b)
        # ISS QUANTITY is in shares, QScalp in lots (lot 10 for GAZP, 1 for SBER in 2026)
        lot = float(np.median([b[k]["quantity"] / a[k]["qty"] for k in common])) if common else 0.0
        diff = sum(1 for k in common if abs(a[k]["price"] - b[k]["price"]) > 1e-9
                   or a[k]["qty"] * lot != b[k]["quantity"] or a[k]["buysell"] != b[k]["buysell"])
        miss, extra = sorted(set(b) - set(a)), sorted(set(a) - set(b))
        # every missing trade must sit inside a receive gap the decoder listed (recorder outage), +-5 s
        gaps = [(dt.datetime.fromisoformat(g0) - dt.timedelta(seconds=5), dt.datetime.fromisoformat(g1) +
                 dt.timedelta(seconds=5)) for g0, g1, _ in read_meta(f)["checks"]["recv_gaps"]]
        unexplained = [k for k in miss if not any(
            g0 <= dt.datetime.combine(dt.date.fromisoformat(day), dt.time.fromisoformat(b[k]["tradetime"][:8])) <= g1
            for g0, g1 in gaps)]
        check(not extra and diff == 0 and not unexplained and lot in (1.0, 10.0, 100.0, 1000.0),
              f"{sym} {day}: QScalp {len(a)} / ISS {len(b)} trades; extra {len(extra)}, price/qty(lot {lot:g})/side "
              f"mismatches {diff}; missing {len(miss)}, all inside listed receive gaps ({len(unexplained)} not)")


def test_lock_and_daily(root: Path) -> None:
    print("6. network lock + daily (network part skipped while the lock is held)")
    p = get_paths(root)
    lock = qscalp.NetLock(p)
    lock.acquire("test")
    try:
        try:
            asyncio.run(qscalp.mirror_async(p, days=["2017-03-15"], symbols={"SBER"}))
            busy = False
        except qscalp.Busy:
            busy = True
        check(busy, "a second mirror/inventory of the same root refuses to start (<= 2 req/s across processes)")
        r = qscalp.daily(p, days_back=3, workers=1)
    finally:
        lock.release()
    check("network" in r and "inventory" not in r and r["decode"]["failed"] == 0,
          f"daily with the lock held: network skipped, decode of the last 3 days ran ({r['decode']['files']} files)")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=str(Path(tempfile.gettempdir()) / "moexdata_tests" / "qscalp"))
    ap.add_argument("--full", action="store_true")
    a = ap.parse_args()
    root = Path(a.root).resolve()
    if root.drive.upper() == "D:" and root.parts[1:2] == ("moex_data",):
        print("refusing to run on the real collection root")
        return 2
    os.environ.pop("MOEX_DATA_ROOT", None)
    test_synthetic()
    test_review_fixes()
    asyncio.run(check_real(root))
    test_lock_and_daily(root)
    if a.full:
        asyncio.run(check_ticks(root))
    print(f"\n{'PASS' if not FAILS else 'FAIL'}: {len(FAILS)} failed checks")
    for f in FAILS:
        print("  -", f)
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
