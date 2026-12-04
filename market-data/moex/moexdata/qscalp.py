"""QScalp history archive (erinrv.qscalp.ru): polite raw mirror + QSH v4 decoder -> Parquet.

The only free *historical order book* for MOEX that we found (docs/research/free_historical_ticks.md §9): a third
party records a broker feed (SmartCOM until mid-2023, TRANSAQ since) for ~30-170 liquid instruments a day -- L2 book
(20 levels for shares, up to 50 for futures; conflated snapshots), every on-book trade with exchange number and
aggressor side (no numbers in 2015-2016 files), and aux info (exchange bid/ask totals; limits, margin, OI, last
price where the connector sends them). Coverage 2015-09-30 .. 2018-06-09 and 2022-07-01 .. today, with holes.
Details, numbers and decisions: docs/datasets/qscalp.md.

    python -m moexdata.qscalp [--root R] inventory [--refresh-days 10] [--refresh] [--sample-every N] [--days D,..]
    python -m moexdata.qscalp [--root R] mirror  [--from D] [--to D] [--days D,..] [--symbols S,..]
                                                 [--streams Deals,Quotes,AuxInfo] [--rate 2] [--workers 3]
                                                 [--max-files N] [--oldest-first] [--by-day]
    python -m moexdata.qscalp [--root R] decode  [--from D] [--to D] [--days ..] [--symbols ..] [--streams ..]
                                                 [--workers N] [--force]
    python -m moexdata.qscalp [--root R] daily   [--days-back 14] [--workers N]
    python -m moexdata.qscalp [--root R] qa      [--from D] [--to D]
    python -m moexdata.qscalp [--root R] status

Layout under the data root:
    raw/qscalp/{YYYY-MM-DD}/{SYMBOL}.{YYYY-MM-DD}.{Quotes|Deals|AuxInfo}.qsh   byte-exact copies (gzip + QSH v4)
    raw/qscalp/_inventory/root.json | days/{YYYY-MM-DD}.json | summary.json     server listings (name, size)
    raw/qscalp/_inventory/network.lock                                          one network process per root
    lake/qscalp/stream={quotes|deals|aux}/symbol={SYMBOL}/{YYYY-MM-DD}.parquet  decoded, one file per raw file
    lake/qscalp_inventory/files.parquet                                         one row per file on the server
    lake/qscalp_qa/days.parquet                           quality flag per symbol-day (vs ISS history in the lake)

Trap (review): on some non-trading days the recorder captured a broker replay / test feed (2017-10-07, Saturday:
SBER deals of 2017-09-18 with their real trade numbers; Si-12.17 deals re-dated to the Saturday). Such files are
decoded as they are and flagged (`checks.ts_other_day`, `checks.recv_lag_median_s`, qa flag replay /
not_trading_day) -- consumers must filter on the qa flag, or they double-count trades.

QSH v4 (spec: https://www.qscalp.ru/store/qsh.pdf, "QScalp History Data, format specification, version 4"):
    gzip -> "QScalp History Data" | byte version=4 | String app | String comment | int64 DateTime (UTC, .NET ticks)
    | byte n_streams | n x (byte type, String "CONNECTOR:TICKER:AUXCODE:NUMCODE:STEP" [not for Messages])
    then frames: GrowDateTime frame time (UTC ms since 0001-01-01, the first one relative to the header time)
    | [byte stream index if n_streams > 1] | stream record.
    ULeb128/Leb128 = (un)signed LEB128; Relative = Leb128 delta to the previous value (first vs 0);
    Growing = ULeb128 delta, or 268435455 followed by a Leb128 delta when the delta is < 0 or > 268435454;
    GrowDateTime = Growing milliseconds. Stream records: see the _Quotes/_Deals/_Aux/... classes below.

Time: frame (receive) times are UTC in the file and are stored as naive Moscow time (`recv_ts`); exchange times
(deal time, aux update time) are already Moscow time and are stored as they are (`ts`), like ISS.
The mirror never exceeds 2 requests/s (third-party server, owner's politeness rule), and only one process per data
root talks to the server at a time (NetLock). Decoding is pure CPU (~2-2.5 CPU-s per MB of .qsh, ~90 CPU-h for the
archive, ~0.26 GB peak per worker) and runs below normal priority so the live collectors are never starved.
"""
from __future__ import annotations

import argparse
import asyncio
import bisect
import datetime as dt
import html
import json
import logging
import os
import re
import struct
import sys
import time
import zlib
from array import array
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from urllib.parse import quote, unquote
from zoneinfo import ZoneInfo

import httpx
import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from . import __version__, aio
from .config import Paths, paths as get_paths, ssl_context
from .http import RateLimiter
from .store import COMPRESSION, COMPRESSION_LEVEL, lake_file, read_meta, safe, write_parquet

log = logging.getLogger("moexdata.qscalp")

BASE_URL = "https://erinrv.qscalp.ru"
SOURCE = "qscalp"                   # raw/qscalp, lake/qscalp
MAX_RATE = 2.0                      # requests/second, hard cap (third-party server)
DECODER_VERSION = 5                 # 3: never sent / 0 ("unknown") -> null; 4: checks.recv_gaps;
#                                     5 (review): multi-member gzip fix, raw_mtime_ns in the metadata, no-step guard
USER_AGENT = f"moexdata/{__version__} (research data collector; polite mirror <= 2 req/s)"

# file-name stream -> lake stream
FILE_STREAMS = {"Quotes": "quotes", "Deals": "deals", "AuxInfo": "aux", "OrdLog": "ordlog",
                "Messages": "messages", "OwnOrders": "own_orders", "OwnTrades": "own_trades"}
STREAM_ORDER = {"Quotes": 0, "Deals": 1, "AuxInfo": 2}     # mirror priority (see mirror_async)
FORTS_CALENDAR_DAY_FROM = dt.date(2026, 3, 23)   # research/futures.md: FORTS trading day = calendar day since then
NAME_RE = re.compile(r"^(?P<symbol>.+)\.(?P<date>\d{4}-\d{2}-\d{2})\.(?P<stream>[A-Za-z]+)\.qsh$")
_DAY_RE = re.compile(r"&lt;dir&gt;\s*<A HREF=\"/(\d{4}-\d{2}-\d{2})/\">", re.I)
_FILE_RE = re.compile(r"(\d+)\s+<A HREF=\"(/[^\"]+)\">([^<]+)</A>", re.I)


# ══ QSH v4 decoder ═══════════════════════════════════════════════════════════════════════════════════════════════════
SIGNATURE = b"QScalp History Data"
MAX4B = 268435455                   # Growing escape (max 4-byte ULeb128)
EPOCH_MS = 62135596800000           # ms from 0001-01-01 to 1970-01-01
TICKS_MASK = 0x3FFFFFFFFFFFFFFF     # strip .NET DateTime.ToBinary kind bits
S_QUOTES, S_DEALS, S_OWN_ORDERS, S_OWN_TRADES, S_MESSAGES, S_AUX, S_ORDLOG = 0x10, 0x20, 0x30, 0x40, 0x50, 0x60, 0x70
MSK = ZoneInfo("Europe/Moscow")
_D = struct.Struct("<d")


class QshError(Exception):
    """Not a QSH v4 file, or an inconsistent one (bad stream index, unknown stream type)."""


def _uleb(b, i: int):
    r = s = 0
    while True:
        x = b[i]
        i += 1
        r |= (x & 0x7F) << s
        if x < 0x80:
            return r, i
        s += 7


def _leb(b, i: int):
    r = s = 0
    while True:
        x = b[i]
        i += 1
        r |= (x & 0x7F) << s
        s += 7
        if x < 0x80:
            if x & 0x40:
                r -= 1 << s
            return r, i


def _growing(b, i: int, last: int):
    x = b[i]
    if x < 0x80:
        return last + x, i + 1
    off, i = _uleb(b, i)
    if off == MAX4B:
        d, i = _leb(b, i)
        return last + d, i
    return last + off, i


def _string(b, i: int):
    n, i = _uleb(b, i)
    j = i + n
    if j > len(b):
        raise IndexError("string past the end")
    return b[i:j].decode("utf-8", "replace"), j


def _double(b, i: int):
    return _D.unpack_from(b, i)[0], i + 8


@dataclass
class Instrument:
    """Parsed 'CONNECTOR:TICKER:AUXCODE:NUMCODE:STEP' (spec §2.8)."""
    entry: str
    connector: str = ""
    ticker: str = ""
    aux_code: str = ""
    num_code: str = ""
    step: float | None = None
    decimals: int = 0

    @classmethod
    def parse(cls, entry: str | None) -> "Instrument":
        entry = entry or ""
        parts = entry.split(":")
        inst = cls(entry, parts[0] if parts else "", parts[1] if len(parts) > 1 else "",
                   parts[2] if len(parts) > 2 else "", parts[3] if len(parts) > 3 else "")
        if len(parts) >= 5:
            try:
                d = Decimal(parts[-1].replace(",", ".").strip())
                if d > 0:
                    inst.step = float(d)
                    inst.decimals = max(0, -d.normalize().as_tuple().exponent)
            except InvalidOperation:
                pass
        return inst

    def as_dict(self) -> dict:
        return {"entry": self.entry, "connector": self.connector, "ticker": self.ticker, "aux_code": self.aux_code,
                "num_code": self.num_code, "step": self.step}


@dataclass
class QshHeader:
    version: int
    app: str
    comment: str
    rec_ms: int                         # recording start, UTC ms since 0001-01-01
    streams: list                       # [(type byte, entry string | None)]

    @property
    def rec_start_utc(self) -> dt.datetime:
        return dt.datetime(1, 1, 1) + dt.timedelta(milliseconds=self.rec_ms)


def read_header(b: bytes) -> tuple[QshHeader, int]:
    if not b.startswith(SIGNATURE):
        raise QshError(f"no QSH signature: {bytes(b[:24])!r}")
    i = len(SIGNATURE)
    ver = b[i]
    i += 1
    if ver != 4:
        raise QshError(f"QSH version {ver} is not supported (4 only)")
    app, i = _string(b, i)
    comment, i = _string(b, i)
    ticks = int.from_bytes(b[i:i + 8], "little", signed=True) & TICKS_MASK
    i += 8
    n = b[i]
    i += 1
    streams = []
    for _ in range(n):
        t = b[i]
        i += 1
        entry = None
        if t != S_MESSAGES:
            entry, i = _string(b, i)
        streams.append((t, entry))
    return QshHeader(ver, app, comment, ticks // 10000, streams), i


def inflate(raw: bytes) -> tuple[bytes, bool]:
    """gunzip (all members); returns (data, truncated). A cut/corrupt gzip keeps what could be inflated."""
    if raw[:2] != b"\x1f\x8b":
        return raw, False
    out: list[bytes] = []
    step = 1 << 20
    pos, n = 0, len(raw)
    while pos < n:
        d = zlib.decompressobj(31)
        try:
            while pos < n and not d.eof:
                chunk = raw[pos:pos + step]
                pos += len(chunk)
                out.append(d.decompress(chunk))
            out.append(d.flush())
        except zlib.error:
            return b"".join(out), True
        if not d.eof:
            return b"".join(out), True
        # the next member starts right after this one: step back over the unused tail of the last chunk (review
        # fix: the old loop continued from that tail only and silently dropped every later chunk of the file)
        pos -= len(d.unused_data)
        if not raw[pos:].strip(b"\0"):
            break
    return b"".join(out), False


def _ms_np(a: array) -> np.ndarray:
    return np.frombuffer(a, dtype=np.int64) if len(a) else np.zeros(0, dtype=np.int64)


def _ts_arr(ms: np.ndarray, offset_ms: int, null_zero: bool = False) -> pa.Array:
    """ms since 0001-01-01 -> timestamp[ms] (naive); 0 (never set) -> null when null_zero."""
    v = ms - EPOCH_MS + offset_ms
    mask = (ms == 0) if null_zero else None
    return pa.array(v, type=pa.timestamp("ms"), mask=mask)


def _price_arr(ticks: np.ndarray, inst: Instrument, mask: np.ndarray | None = None) -> pa.Array:
    if inst.step is None:
        return pa.nulls(len(ticks), pa.float64())
    return pa.array(np.round(ticks * inst.step, inst.decimals), type=pa.float64(), mask=mask)


class _Stream:
    """One information stream: frame(b, i, ms) parses a record at i (frame time ms = UTC ms since 0001) and returns
    the next position; rows are appended only after a record is fully read (a cut last frame leaves no half row).
    Buffered rows are flushed as a RecordBatch when weight() reaches `chunk` (bounded memory per worker)."""
    kind = ""
    chunk = 1_000_000
    has_price = True                         # needs the tick size from the header

    def __init__(self, inst: Instrument, recv_off_ms: int):
        self.inst = inst
        self.recv_off = recv_off_ms          # UTC -> Moscow, ms
        self.recv = array("q")
        self.total = 0
        self.extra: dict = {}                # stream-specific counters for the file metadata

    def pending(self) -> int:
        """Buffered rows (frames); the final flush uses this."""
        return len(self.recv)

    def weight(self) -> int:
        """Buffered size measure compared with `chunk`: rows by default."""
        return len(self.recv)

    def frame(self, b, i: int, ms: int) -> int:
        raise NotImplementedError

    def take(self) -> pa.RecordBatch:
        raise NotImplementedError

    def _recv_arr(self) -> pa.Array:
        return _ts_arr(_ms_np(self.recv), self.recv_off)


class _Quotes(_Stream):
    """Spec §4.1: Leb128 n; n x (Relative price in ticks, Leb128 volume: >0 ask, <0 bid, 0 = level removed).
    The first frame carries the whole book, the next ones only changes; the price delta runs across frames.
    Output: one row per frame with the whole book after the frame, best level first.
    Chunking is by buffered book levels, not frames (review fix): 200 000 frames of a 50x50 FORTS book are 20 M
    levels and took ~1.2 GB per worker (SiZ6 2026-09-25, 3.9 MB file); 2 M levels keep a worker at ~0.2 GB."""
    kind = "quotes"
    chunk = 2_000_000                    # buffered levels (bid + ask) per RecordBatch / Parquet row group

    def weight(self) -> int:
        return len(self.bp) + len(self.ap) + len(self.recv)

    def __init__(self, inst, recv_off_ms):
        super().__init__(inst, recv_off_ms)
        self.p = 0
        self.bids: list[int] = []        # -price ascending == best bid first
        self.asks: list[int] = []        # price ascending == best ask first
        self.bvol: dict[int, int] = {}   # -price -> volume (<0 as in the file)
        self.avol: dict[int, int] = {}   # price -> volume (>0)
        self._reset()

    def _reset(self):
        self.nchg = array("i")
        self.bo = array("q", [0])
        self.ao = array("q", [0])
        self.bp = array("q")
        self.bs = array("q")
        self.ap = array("q")
        self.as_ = array("q")

    def frame(self, b, i, ms):
        x = b[i]
        if x < 0x40:
            cnt = x
            i += 1
        elif x < 0x80:
            cnt = x - 0x80
            i += 1
        else:
            cnt, i = _leb(b, i)
        p = self.p
        bids, asks, bvol, avol = self.bids, self.asks, self.bvol, self.avol
        for _ in range(cnt):
            x = b[i]
            if x < 0x40:
                p += x
                i += 1
            elif x < 0x80:
                p += x - 0x80
                i += 1
            else:
                d, i = _leb(b, i)
                p += d
            x = b[i]
            if x < 0x40:
                v = x
                i += 1
            elif x < 0x80:
                v = x - 0x80
                i += 1
            else:
                v, i = _leb(b, i)
            if v > 0:
                if -p in bvol:
                    del bvol[-p]
                    del bids[bisect.bisect_left(bids, -p)]
                if p not in avol:
                    bisect.insort(asks, p)
                avol[p] = v
            elif v < 0:
                if p in avol:
                    del avol[p]
                    del asks[bisect.bisect_left(asks, p)]
                if -p not in bvol:
                    bisect.insort(bids, -p)
                bvol[-p] = v
            else:
                if p in avol:
                    del avol[p]
                    del asks[bisect.bisect_left(asks, p)]
                if -p in bvol:
                    del bvol[-p]
                    del bids[bisect.bisect_left(bids, -p)]
        self.p = p
        self.recv.append(ms)
        self.nchg.append(cnt)
        self.bp.extend(bids)
        self.bs.extend(map(bvol.__getitem__, bids))
        self.ap.extend(asks)
        self.as_.extend(map(avol.__getitem__, asks))
        self.bo.append(len(self.bp))
        self.ao.append(len(self.ap))
        return i

    def take(self):
        inst = self.inst

        def lists(off, vals, sign, price):
            v = _ms_np(vals) * sign
            values = _price_arr(v, inst) if price else pa.array(v, type=pa.int64())
            return pa.ListArray.from_arrays(pa.array(_ms_np(off).astype(np.int32)), values)

        batch = pa.record_batch({
            "recv_ts": self._recv_arr(),
            "bid_price": lists(self.bo, self.bp, -1, True),
            "bid_size": lists(self.bo, self.bs, -1, False),
            "ask_price": lists(self.ao, self.ap, 1, True),
            "ask_size": lists(self.ao, self.as_, 1, False),
            "n_changes": pa.array(np.frombuffer(self.nchg, dtype=np.int32) if len(self.nchg) else
                                  np.zeros(0, np.int32), type=pa.int32()),
        })
        self.total += batch.num_rows
        self.recv = array("q")
        self._reset()
        return batch


class _Deals(_Stream):
    """Spec §4.2: byte flags (bits 0-1 side 0/1 buy/2 sell; 2 time, 3 id, 4 order id, 5 price, 6 volume, 7 OI),
    then present fields: GrowDateTime exchange time, Growing trade number, Relative order id, Relative price
    (ticks), Leb128 volume, Relative OI. Absent fields repeat the previous deal; a field never sent in the file is
    null (the 2015-2016 files carry no trade numbers, SmartCOM files no OI, public feeds no order id).
    Feed replays (after a reconnect the broker re-sends trades already received: same trade number, time, price,
    volume and side, later recv_ts) are dropped and counted in `extra['replays_dropped']`; two *different* trades
    under one number would be kept and counted as `tradeno_conflicts`. Deals are never split into chunks (a
    symbol-day is at most a few million rows), so the replay check sees the whole file."""
    kind = "deals"
    chunk = 1 << 62

    def __init__(self, inst, recv_off_ms):
        super().__init__(inst, recv_off_ms)
        self.t = self.no = self.oid = self.px = self.vol = self.oi = 0
        self.seen = 0                    # OR of all flag bytes so far: a field never sent is null, not 0
        self.extra = {"replays_dropped": 0, "tradeno_conflicts": 0}
        self._reset()

    def _reset(self):
        self.ts, self.nos, self.oids = array("q"), array("q"), array("q")
        self.pxs, self.vols, self.ois, self.side = array("q"), array("q"), array("q"), array("b")
        self.seens = array("B")

    def frame(self, b, i, ms):
        f = b[i]
        i += 1
        t, no, oid, px, vol, oi = self.t, self.no, self.oid, self.px, self.vol, self.oi
        if f & 0x04:
            t, i = _growing(b, i, t)
        if f & 0x08:
            no, i = _growing(b, i, no)
        if f & 0x10:
            d, i = _leb(b, i)
            oid += d
        if f & 0x20:
            d, i = _leb(b, i)
            px += d
        if f & 0x40:
            vol, i = _leb(b, i)
        if f & 0x80:
            d, i = _leb(b, i)
            oi += d
        self.t, self.no, self.oid, self.px, self.vol, self.oi = t, no, oid, px, vol, oi
        self.seen |= f
        self.seens.append(self.seen)
        self.recv.append(ms)
        self.ts.append(t)
        self.nos.append(no)
        self.oids.append(oid)
        self.pxs.append(px)
        self.vols.append(vol)
        self.ois.append(oi)
        self.side.append(f & 3)
        return i

    def take(self):
        cols = {"ts": _ms_np(self.ts), "no": _ms_np(self.nos), "px": _ms_np(self.pxs), "vol": _ms_np(self.vols),
                "oi": _ms_np(self.ois), "oid": _ms_np(self.oids), "recv": _ms_np(self.recv),
                "side": np.frombuffer(self.side, dtype=np.int8) if len(self.side) else np.zeros(0, np.int8),
                "seen": np.frombuffer(self.seens, dtype=np.uint8) if len(self.seens) else np.zeros(0, np.uint8)}
        no = cols["no"]
        if len(no) > 1:
            u, first, inv = np.unique(no, return_index=True, return_inverse=True)
            if len(u) < len(no):
                keep_idx = first[inv]                     # row -> first row with the same number
                dup = (np.arange(len(no)) != keep_idx) & (no > 0)
                same = np.ones(len(no), dtype=bool)
                for k in ("ts", "px", "vol", "side"):
                    same &= cols[k] == cols[k][keep_idx]
                self.extra["tradeno_conflicts"] += int((dup & ~same).sum())
                drop = dup & same
                if drop.any():
                    self.extra["replays_dropped"] += int(drop.sum())
                    cols = {k: v[~drop] for k, v in cols.items()}
        px, side = cols["px"], cols["side"]
        buysell = pa.array(np.array([None, "B", "S", None], dtype=object)[side], type=pa.string())
        batch = pa.record_batch({
            "ts": _ts_arr(cols["ts"], 0, null_zero=True),
            "tradeno": pa.array(cols["no"], type=pa.int64(), mask=(cols["seen"] & 0x08) == 0),
            "price": _price_arr(px, self.inst),
            "qty": pa.array(cols["vol"], type=pa.int64()),
            "buysell": buysell,
            "oi": pa.array(cols["oi"], type=pa.int64(), mask=(cols["seen"] & 0x80) == 0),
            "order_id": pa.array(cols["oid"], type=pa.int64(), mask=(cols["seen"] & 0x10) == 0),
            "price_ticks": pa.array(px, type=pa.int64()),
            "recv_ts": _ts_arr(cols["recv"], self.recv_off),
        })
        self.total += batch.num_rows
        self.recv = array("q")
        self._reset()
        return batch


class _Aux(_Stream):
    """Spec §4.6: byte flags; bit 0 GrowDateTime exchange update time, 1 Relative ask total, 2 Relative bid total,
    3 Relative OI, 4 Relative last price (ticks), 5 session info = Leb128 high limit, Leb128 low limit (ticks),
    double margin (deposit), 6 double points->money rate, 7 String exchange message. Absent fields keep the
    previous value; a field never sent so far is null here (the spec's initial 0 means 'unknown'), and so are
    limits / deposit / rate sent as 0. `fields` = the flag byte of the frame (which fields it carried)."""
    kind = "aux"

    def __init__(self, inst, recv_off_ms):
        super().__init__(inst, recv_off_ms)
        self.t = self.ask = self.bid = self.oi = self.px = self.hi = self.lo = 0
        self.dep = self.rate = 0.0
        self.seen = 0
        self._reset()

    def _reset(self):
        self.ts, self.asks, self.bids, self.ois, self.pxs = array("q"), array("q"), array("q"), array("q"), array("q")
        self.his, self.los, self.deps, self.rates = array("q"), array("q"), array("d"), array("d")
        self.flags, self.seens = array("B"), array("B")
        self.msgs: list = []

    def frame(self, b, i, ms):
        f = b[i]
        i += 1
        msg = None
        if f & 0x01:
            self.t, i = _growing(b, i, self.t)
        if f & 0x02:
            d, i = _leb(b, i)
            self.ask += d
        if f & 0x04:
            d, i = _leb(b, i)
            self.bid += d
        if f & 0x08:
            d, i = _leb(b, i)
            self.oi += d
        if f & 0x10:
            d, i = _leb(b, i)
            self.px += d
        if f & 0x20:
            hi, i = _leb(b, i)
            lo, i = _leb(b, i)
            dep, i = _double(b, i)
            self.hi, self.lo, self.dep = hi, lo, dep
        if f & 0x40:
            self.rate, i = _double(b, i)
        if f & 0x80:
            msg, i = _string(b, i)
        self.seen |= f
        self.recv.append(ms)
        self.ts.append(self.t)
        self.asks.append(self.ask)
        self.bids.append(self.bid)
        self.ois.append(self.oi)
        self.pxs.append(self.px)
        self.his.append(self.hi)
        self.los.append(self.lo)
        self.deps.append(self.dep)
        self.rates.append(self.rate)
        self.flags.append(f)
        self.seens.append(self.seen)
        self.msgs.append(msg)
        return i

    def take(self):
        seen = np.frombuffer(self.seens, dtype=np.uint8) if len(self.seens) else np.zeros(0, np.uint8)

        def unset(bit):
            return (seen & bit) == 0

        def f64(a):
            return np.frombuffer(a, dtype=np.float64) if len(a) else np.zeros(0, np.float64)

        # spec: 0 = "unknown" for the session fields. Seen in real files: TRANSAQ always sends deposit 0.0; SmartCOM
        # sends limits 0/0 for a few frames at the session start. A real limit, margin or rate is never 0.
        his, los, deps, rates = _ms_np(self.his), _ms_np(self.los), f64(self.deps), f64(self.rates)
        batch = pa.record_batch({
            "recv_ts": self._recv_arr(),
            "ts": pa.array(_ms_np(self.ts) - EPOCH_MS, type=pa.timestamp("ms"), mask=unset(0x01)),
            "ask_total": pa.array(_ms_np(self.asks), type=pa.int64(), mask=unset(0x02)),
            "bid_total": pa.array(_ms_np(self.bids), type=pa.int64(), mask=unset(0x04)),
            "oi": pa.array(_ms_np(self.ois), type=pa.int64(), mask=unset(0x08)),
            "last_price": _price_arr(_ms_np(self.pxs), self.inst, unset(0x10)),
            "hi_limit": _price_arr(his, self.inst, unset(0x20) | (his == 0)),
            "lo_limit": _price_arr(los, self.inst, unset(0x20) | (los == 0)),
            "deposit": pa.array(deps, type=pa.float64(), mask=unset(0x20) | (deps == 0)),
            "rate": pa.array(rates, type=pa.float64(), mask=unset(0x40) | (rates == 0)),
            "message": pa.array(self.msgs, type=pa.string()),
            "fields": pa.array(np.frombuffer(self.flags, dtype=np.uint8).astype(np.int16) if len(self.flags)
                               else np.zeros(0, np.int16), type=pa.int16()),
        })
        self.total += batch.num_rows
        self.recv = array("q")
        self._reset()
        return batch


class _OrdLog(_Stream):
    """Spec §4.7 (Plaza II orders_log). Not present on erinrv.qscalp.ru; decoded per spec for completeness."""
    kind = "ordlog"

    def __init__(self, inst, recv_off_ms):
        super().__init__(inst, recv_off_ms)
        self.t = self.oid = self.add_oid = self.px = self.amt = self.rest = self.did = self.dpx = self.oi = 0
        self._reset()

    def _reset(self):
        self.cols = {k: array("q") for k in ("ts", "order_id", "price", "amount", "amount_rest", "deal_id",
                                             "deal_price", "oi", "flags")}

    def frame(self, b, i, ms):
        ef = b[i]
        lf = b[i + 1] | (b[i + 2] << 8)
        i += 3
        is_add, is_fill = lf & 0x04, lf & 0x08
        if ef & 0x01:
            self.t, i = _growing(b, i, self.t)
        if ef & 0x02:
            if is_add:
                self.add_oid, i = _growing(b, i, self.add_oid)
                self.oid = self.add_oid
            else:
                d, i = _leb(b, i)
                self.oid = self.add_oid + d
        if ef & 0x04:
            d, i = _leb(b, i)
            self.px += d
        if ef & 0x08:
            self.amt, i = _leb(b, i)
        if is_fill:
            if ef & 0x10:
                self.rest, i = _leb(b, i)
            if ef & 0x20:
                self.did, i = _growing(b, i, self.did)
            if ef & 0x40:
                d, i = _leb(b, i)
                self.dpx += d
            if ef & 0x80:
                d, i = _leb(b, i)
                self.oi += d
            row = (self.rest, self.did, self.dpx, self.oi)
        else:
            row = (self.amt if is_add else 0, 0, 0, 0)
        c = self.cols
        self.recv.append(ms)
        for k, v in zip(("ts", "order_id", "price", "amount", "amount_rest", "deal_id", "deal_price", "oi", "flags"),
                        (self.t, self.oid, self.px, self.amt, *row, lf)):
            c[k].append(v)
        return i

    def take(self):
        c = {k: _ms_np(v) for k, v in self.cols.items()}
        batch = pa.record_batch({
            "ts": _ts_arr(c["ts"], 0, null_zero=True),
            "order_id": pa.array(c["order_id"], type=pa.int64()),
            "price": _price_arr(c["price"], self.inst),
            "amount": pa.array(c["amount"], type=pa.int64()),
            "amount_rest": pa.array(c["amount_rest"], type=pa.int64()),
            "deal_id": pa.array(c["deal_id"], type=pa.int64()),
            "deal_price": _price_arr(c["deal_price"], self.inst),
            "oi": pa.array(c["oi"], type=pa.int64()),
            "flags": pa.array(c["flags"].astype(np.int32), type=pa.int32()),
            "price_ticks": pa.array(c["price"], type=pa.int64()),
            "recv_ts": self._recv_arr(),
        })
        self.total += batch.num_rows
        self.recv = array("q")
        self._reset()
        return batch


class _Messages(_Stream):
    """Spec §4.5: DateTime (int64 .NET ticks, recorder local time), byte type (1 info, 2 warning, 3 error), String."""
    kind = "messages"
    has_price = False

    def __init__(self, inst, recv_off_ms):
        super().__init__(inst, recv_off_ms)
        self.rows: list = []

    def frame(self, b, i, ms):
        ticks = int.from_bytes(b[i:i + 8], "little", signed=True) & TICKS_MASK
        if i + 9 > len(b):
            raise IndexError("message past the end")
        typ = b[i + 8]
        text, i = _string(b, i + 9)
        self.recv.append(ms)
        self.rows.append((ticks // 10000, typ, text))
        return i

    def take(self):
        ms = np.array([r[0] for r in self.rows], dtype=np.int64)
        batch = pa.record_batch({"recv_ts": self._recv_arr(), "ts": _ts_arr(ms, 0, null_zero=True),
                                 "type": pa.array([r[1] for r in self.rows], type=pa.int8()),
                                 "text": pa.array([r[2] for r in self.rows], type=pa.string())})
        self.total += batch.num_rows
        self.recv, self.rows = array("q"), []
        return batch


class _OwnOrders(_Stream):
    """Spec §4.3 (the recorder's own orders; never in a public archive)."""
    kind = "own_orders"

    def __init__(self, inst, recv_off_ms):
        super().__init__(inst, recv_off_ms)
        self.rows: list = []

    def frame(self, b, i, ms):
        f = b[i]
        i += 1
        oid = px = amt = 0
        if not f & 0x01:
            oid, i = _leb(b, i)
            px, i = _leb(b, i)
            amt, i = _leb(b, i)
        self.recv.append(ms)
        self.rows.append((f, oid, px, amt))
        return i

    def take(self):
        cols = list(zip(*self.rows)) if self.rows else [[], [], [], []]
        batch = pa.record_batch({"recv_ts": self._recv_arr(), "flags": pa.array(cols[0], type=pa.int16()),
                                 "order_id": pa.array(cols[1], type=pa.int64()),
                                 "price": _price_arr(np.array(cols[2], dtype=np.int64), self.inst),
                                 "amount": pa.array(cols[3], type=pa.int64())})
        self.total += batch.num_rows
        self.recv, self.rows = array("q"), []
        return batch


class _OwnTrades(_Stream):
    """Spec §4.4 (the recorder's own trades; never in a public archive)."""
    kind = "own_trades"

    def __init__(self, inst, recv_off_ms):
        super().__init__(inst, recv_off_ms)
        self.t = self.no = self.oid = self.px = 0
        self.rows: list = []

    def frame(self, b, i, ms):
        self.t, i = _growing(b, i, self.t)
        d, i = _leb(b, i)
        self.no += d
        d, i = _leb(b, i)
        self.oid += d
        d, i = _leb(b, i)
        self.px += d
        amt, i = _leb(b, i)
        self.recv.append(ms)
        self.rows.append((self.t, self.no, self.oid, self.px, amt))
        return i

    def take(self):
        cols = list(zip(*self.rows)) if self.rows else [[]] * 5
        batch = pa.record_batch({"recv_ts": self._recv_arr(),
                                 "ts": _ts_arr(np.array(cols[0], dtype=np.int64), 0, null_zero=True),
                                 "tradeno": pa.array(cols[1], type=pa.int64()),
                                 "order_id": pa.array(cols[2], type=pa.int64()),
                                 "price": _price_arr(np.array(cols[3], dtype=np.int64), self.inst),
                                 "amount": pa.array(cols[4], type=pa.int64())})
        self.total += batch.num_rows
        self.recv, self.rows = array("q"), []
        return batch


STREAM_CLASSES = {S_QUOTES: _Quotes, S_DEALS: _Deals, S_AUX: _Aux, S_ORDLOG: _OrdLog, S_MESSAGES: _Messages,
                  S_OWN_ORDERS: _OwnOrders, S_OWN_TRADES: _OwnTrades}


def msk_offset_ms(day: dt.date) -> int:
    """UTC -> Moscow offset (ms) for a day; +3h for all of the archive (2015+), computed to stay exact anyway."""
    return int(dt.datetime(day.year, day.month, day.day, 12, tzinfo=MSK).utcoffset().total_seconds() * 1000)


class QshReader:
    """Decode a .qsh(.gz) payload. Iterate `batches()` -> (stream index, RecordBatch); afterwards `frames`,
    `truncated` (gzip cut or last frame incomplete) and `recv_backwards` (frame time going back) are set."""

    def __init__(self, raw: bytes, day: dt.date | None = None):
        self.data, self.truncated = inflate(raw)
        try:
            self.header, self.pos = read_header(self.data)
        except IndexError:
            raise QshError(f"file ends inside the header ({len(self.data)} bytes)") from None
        day = day or self.header.rec_start_utc.date()
        off = msk_offset_ms(day)
        self.streams: list[_Stream] = []
        for t, entry in self.header.streams:
            cls = STREAM_CLASSES.get(t)
            if cls is None:
                raise QshError(f"unknown stream type 0x{t:02x}")
            inst = Instrument.parse(entry)
            if cls.has_price and inst.step is None:
                # every price is an integer number of ticks: without the step all prices would silently become
                # null; fail loudly instead (the raw file stays mirrored, a decoder fix can re-run it)
                raise QshError(f"stream 0x{t:02x}: no valid tick size in the instrument entry {entry!r}")
            self.streams.append(cls(inst, off))
        self.frames = 0
        self.recv_backwards = 0
        self.tail_bytes = 0            # bytes of an incomplete last frame (dropped)

    def batches(self):
        b, n, i, ms = self.data, len(self.data), self.pos, self.header.rec_ms
        decs = self.streams
        multi = len(decs) > 1
        dec = decs[0] if decs else None
        si = 0
        frames = back = 0
        start = i
        try:
            while i < n:
                start = i
                x = b[i]
                if x < 0x80:
                    ms += x
                    i += 1
                else:
                    prev = ms
                    ms, i = _growing(b, i, ms)
                    if ms < prev and frames:      # the first frame may precede the header's start time
                        back += 1
                if multi:
                    si = b[i]
                    i += 1
                    if si >= len(decs):
                        raise QshError(f"frame {frames} at byte {start}: stream index {si} of {len(decs)}")
                    dec = decs[si]
                elif dec is None:
                    raise QshError("frames present but no stream declared")
                i = dec.frame(b, i, ms)
                frames += 1
                if not frames & 1023:            # every stream of the file, not only the current one
                    for k, d in enumerate(decs):
                        if d.weight() >= d.chunk:
                            yield k, d.take()
        except (IndexError, struct.error):
            self.truncated = True
            self.tail_bytes = n - start
        self.frames, self.recv_backwards = frames, back
        for k, d in enumerate(decs):
            if d.pending():
                yield k, d.take()

    def read_all(self) -> list[pa.Table]:
        """Whole file in memory: one table per stream (fine for tests / single files)."""
        parts: list[list[pa.RecordBatch]] = [[] for _ in self.streams]
        for k, batch in self.batches():
            parts[k].append(batch)
        return [pa.Table.from_batches(p) if p else pa.table({}) for p in parts]


def read_qsh(path: str | Path, day: dt.date | None = None) -> tuple[QshReader, list[pa.Table]]:
    r = QshReader(Path(path).read_bytes(), day)
    return r, r.read_all()


# ── consistency checks accumulated over batches (stored in the Parquet metadata, asserted by the test) ─────────
class _Checks:
    def __init__(self, kind: str, day: dt.date | None = None):
        self.kind = kind
        self.c: dict = {}
        self.last_ts = None
        self.last_no = None
        self.last_recv = None
        self.day0 = (day - dt.date(1970, 1, 1)).days * 86_400_000 if day else None

    def _other_day(self, ts_ms: np.ndarray) -> None:
        """Exchange times outside the file's calendar day (review): the recorder sometimes captured a broker
        replay / test feed on a non-trading day -- SBER.2017-10-07 (Saturday) holds 259 867 trades of 2017-09-18
        with their real trade numbers. Counted, and up to 3 foreign dates listed."""
        if self.day0 is None or not len(ts_ms):
            return
        other = (ts_ms < self.day0) | (ts_ms >= self.day0 + 86_400_000)
        n = int(other.sum())
        c = self.c
        c["ts_other_day"] = c.get("ts_other_day", 0) + n
        if n:
            ds = c.setdefault("ts_other_dates", [])
            for d in np.unique(ts_ms[other] // 86_400_000)[:3]:
                s = (dt.date(1970, 1, 1) + dt.timedelta(days=int(d))).isoformat()
                if s not in ds and len(ds) < 3:
                    ds.append(s)

    def add(self, batch: pa.RecordBatch) -> None:
        c = self.c
        if self.kind == "aux":
            tcol = batch.column("ts")
            self._other_day(tcol.cast(pa.int64()).to_numpy(zero_copy_only=False)[
                tcol.is_valid().to_numpy(zero_copy_only=False)])
        if self.kind == "deals":
            tcol = batch.column("ts")
            tvalid = tcol.is_valid().to_numpy(zero_copy_only=False)
            ts = tcol.cast(pa.int64()).to_numpy(zero_copy_only=False)[tvalid]
            self._other_day(ts)
            if len(ts):   # receive clock minus exchange clock: ~0.2-1.5 s normally; a replay is days / hours off
                lag = batch.column("recv_ts").cast(pa.int64()).to_numpy()[tvalid] - ts
                c["recv_lag_median_s"] = round(float(np.median(lag)) / 1000, 3)   # deals: one batch per file
            ncol = batch.column("tradeno")
            valid = ncol.is_valid().to_numpy(zero_copy_only=False)
            no = ncol.fill_null(0).to_numpy()[valid]
            c["tradeno_missing"] = c.get("tradeno_missing", 0) + int((~valid).sum())   # 2015-2016 files: no numbers
            c["ts_missing"] = c.get("ts_missing", 0) + tcol.null_count
            if self.last_ts is not None:
                ts = np.concatenate([[self.last_ts], ts])
            if self.last_no is not None:
                no = np.concatenate([[self.last_no], no])
            c["ts_backwards"] = c.get("ts_backwards", 0) + int((np.diff(ts) < 0).sum())
            c["tradeno_not_increasing"] = c.get("tradeno_not_increasing", 0) + int((np.diff(no) <= 0).sum())
            c["tradeno_repeats"] = c.get("tradeno_repeats", 0) + int((np.diff(no) == 0).sum())
            if len(ts):
                self.last_ts = int(ts[-1])
            if len(no):
                self.last_no = int(no[-1])
            c["zero_price"] = c.get("zero_price", 0) + int((batch.column("price_ticks").to_numpy() <= 0).sum())
            c["zero_qty"] = c.get("zero_qty", 0) + int((batch.column("qty").to_numpy() <= 0).sum())
            c["side_unknown"] = c.get("side_unknown", 0) + batch.column("buysell").null_count
            first = batch.column("ts")[0].as_py()
            c.setdefault("first_ts", str(first))
            c["last_ts"] = str(batch.column("ts")[batch.num_rows - 1].as_py())
        elif self.kind == "quotes":
            bp, ap = batch.column("bid_price"), batch.column("ask_price")
            bo, ao = bp.offsets.to_numpy(), ap.offsets.to_numpy()
            bl, al = np.diff(bo), np.diff(ao)
            both = (bl > 0) & (al > 0)
            bv = bp.values.to_numpy(zero_copy_only=False)
            av = ap.values.to_numpy(zero_copy_only=False)
            crossed = int((bv[bo[:-1][both]] >= av[ao[:-1][both]]).sum()) if both.any() else 0
            c["crossed"] = c.get("crossed", 0) + crossed
            c["one_sided_or_empty"] = c.get("one_sided_or_empty", 0) + int((~both).sum())
            c["max_bid_depth"] = max(c.get("max_bid_depth", 0), int(bl.max()) if len(bl) else 0)
            c["max_ask_depth"] = max(c.get("max_ask_depth", 0), int(al.max()) if len(al) else 0)
        recv = batch.column("recv_ts")
        c.setdefault("first_recv", str(recv[0].as_py()))
        c["last_recv"] = str(recv[batch.num_rows - 1].as_py())
        # receive gaps >= RECV_GAP_S: a recorder outage shows up as the same gap in every liquid symbol of the day
        # (2026-09-20 16:56:35-16:57:26: 2-151 trades per share lost). Night / clearing / illiquid gaps are listed too.
        r = recv.cast(pa.int64()).to_numpy()
        if self.last_recv is not None:
            r = np.concatenate([[self.last_recv], r])
        k = np.nonzero(np.diff(r) >= RECV_GAP_S * 1000)[0]
        gaps = c.setdefault("recv_gaps", [])
        c["recv_gaps_n"] = c.get("recv_gaps_n", 0) + len(k)
        for j in k[: max(0, MAX_GAPS_LISTED - len(gaps))]:
            a = dt.datetime(1970, 1, 1) + dt.timedelta(milliseconds=int(r[j]))
            b = dt.datetime(1970, 1, 1) + dt.timedelta(milliseconds=int(r[j + 1]))
            gaps.append([a.isoformat(sep=" ", timespec="milliseconds"), b.isoformat(sep=" ", timespec="milliseconds"),
                         round((r[j + 1] - r[j]) / 1000, 1)])
        self.last_recv = int(r[-1])


RECV_GAP_S = 30
MAX_GAPS_LISTED = 500


class _Sink:
    """Chunked atomic Parquet writer: tmp file + os.replace; nothing is created for 0 rows."""

    def __init__(self, path: Path):
        self.path = path
        self.tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
        self.writer: pq.ParquetWriter | None = None
        self.rows = 0

    def write(self, batch: pa.RecordBatch) -> None:
        if batch.num_rows == 0:
            return
        if self.writer is None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # store_schema=False: no ARROW:schema blob, so the key-value metadata added at close() is what
            # pq.read_schema().metadata (store.read_meta) returns; all types round-trip through Parquet types.
            # Dictionary encoding only for the string columns (review): for book sizes, prices, times and trade
            # numbers the dictionary defeats zstd -- measured 25-45 % smaller files without it (SiZ6 2026-09-25
            # quotes 9.9 -> 5.8 MB, deals 1.68 -> 0.94 MB, aux 1.57 -> 1.00 MB), same read speed, and the size no
            # longer depends on the row-group length (which is kept small for memory, see _Quotes.chunk)
            strings = [f.name for f in batch.schema if pa.types.is_string(f.type)]
            self.writer = pq.ParquetWriter(self.tmp, batch.schema, compression=COMPRESSION,
                                           compression_level=COMPRESSION_LEVEL, store_schema=False,
                                           use_dictionary=strings or False)
        self.writer.write_batch(batch)
        self.rows += batch.num_rows

    def close(self, meta: dict) -> int:
        if self.writer is None:
            return 0
        meta = {"fetched_at": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "rows": self.rows,
                **meta}
        self.writer.add_key_value_metadata({"moexdata": json.dumps(meta, ensure_ascii=False, default=str)})
        self.writer.close()
        os.replace(self.tmp, self.path)
        return self.rows

    def abort(self) -> None:
        if self.writer is not None:
            try:
                self.writer.close()
            except Exception:
                pass
        try:
            self.tmp.unlink()
        except FileNotFoundError:
            pass


# ══ paths / names ════════════════════════════════════════════════════════════════════════════════════════════════════
def raw_dir(p: Paths) -> Path:
    return p.raw / SOURCE


def inv_dir(p: Paths) -> Path:
    return raw_dir(p) / "_inventory"


def raw_file(p: Paths, day: str, name: str) -> Path:
    return raw_dir(p) / day / safe(name)


def parse_name(name: str) -> tuple[str, str, str] | None:
    """'Si-6.23_FT.2023-05-15.Deals.qsh' -> ('Si-6.23_FT', '2023-05-15', 'Deals')."""
    m = NAME_RE.match(name)
    return (m["symbol"], m["date"], m["stream"]) if m else None


def lake_path(p: Paths, stream: str, symbol: str, day: str) -> Path:
    return lake_file(p, SOURCE, f"stream={stream}", f"symbol={symbol}", name=day)


def file_url(day: str, name: str) -> str:
    return f"{BASE_URL}/{day}/{quote(name)}"


# ══ decode driver ════════════════════════════════════════════════════════════════════════════════════════════════════
def _up_to_date(out: Path, st: os.stat_result) -> bool:
    """The output was decoded from exactly this raw file (size + mtime recorded at decode time) by this decoder
    version. Review fix: the old rule 'output newer than raw' was fooled when `mirror` replaced the raw file while
    `decode` was reading the old one (the output then ends up newer than the new raw file but holds the old data)."""
    try:
        if not out.exists():
            return False
        m = read_meta(out)
    except Exception:           # unreadable / foreign file -> decode again
        return False
    if m.get("decoder") != DECODER_VERSION:
        return False
    if "raw_mtime_ns" in m:
        return m["raw_mtime_ns"] == st.st_mtime_ns and m.get("raw_size") == st.st_size
    return out.stat().st_mtime >= st.st_mtime and m.get("raw_size") == st.st_size   # outputs of the first version


def decode_file(root: str, raw_path: str, force: bool = False) -> dict:
    """Decode one mirrored .qsh into lake/qscalp/stream=../symbol=../{date}.parquet. Idempotent: skipped when the
    output was made by this decoder version from this very raw file (size and mtime match; unless force)."""
    p = get_paths(root)
    rp = Path(raw_path)
    parsed = parse_name(rp.name)
    if not parsed:
        return {"file": rp.name, "status": "skipped", "reason": "unrecognised name"}
    symbol, day, fstream = parsed
    expect = FILE_STREAMS.get(fstream)
    out_guess = lake_path(p, expect, symbol, day) if expect else None
    st = rp.stat()               # before reading: if the file is replaced in between, the next run re-decodes
    if not force and out_guess is not None and _up_to_date(out_guess, st):
        return {"file": rp.name, "status": "up_to_date"}
    t0 = time.monotonic()
    # Clean orphaned tmp files from failed decode attempts (>1 day old)
    lake_base = p.lake / SOURCE
    if lake_base.exists():
        cutoff = time.time() - 86400
        try:
            for tmp_f in lake_base.glob("stream=*/symbol=*/*.parquet.tmp*"):
                if tmp_f.stat().st_mtime < cutoff:
                    tmp_f.unlink()
        except Exception:
            pass  # Cleanup best effort
    raw = rp.read_bytes()
    reader = QshReader(raw, dt.date.fromisoformat(day))
    hdr = reader.header
    single = len(reader.streams) == 1
    sinks: dict[int, _Sink] = {}
    checks: dict[int, _Checks] = {}
    out_paths: dict[int, Path] = {}
    for k, s in enumerate(reader.streams):
        sym = symbol if single else (s.inst.ticker or f"{symbol}#{k}")
        out_paths[k] = lake_path(p, s.kind, sym, day)
        sinks[k] = _Sink(out_paths[k])
        checks[k] = _Checks(s.kind, dt.date.fromisoformat(day))
    try:
        for k, batch in reader.batches():
            sinks[k].write(batch)
            checks[k].add(batch)
    except Exception:
        for s in sinks.values():
            s.abort()
        raise
    res = {"file": rp.name, "status": "decoded", "frames": reader.frames, "truncated": reader.truncated,
           "outputs": {}, "warnings": []}
    if single and expect and reader.streams and reader.streams[0].kind != expect:
        msg = f"{rp.name}: file says {fstream}, header says {reader.streams[0].kind}"
        res["warnings"].append(msg)
        log.warning("%s", msg)
    for k, s in enumerate(reader.streams):
        meta = {"dataset": SOURCE, "stream": s.kind, "symbol": symbol, "date": day, "src": file_url(day, rp.name),
                "raw_file": f"raw/{SOURCE}/{day}/{rp.name}", "raw_size": len(raw), "raw_mtime_ns": st.st_mtime_ns,
                "decoder": DECODER_VERSION,
                "qsh": {"app": hdr.app, "comment": hdr.comment, "rec_start_utc": hdr.rec_start_utc.isoformat(),
                        "streams": len(hdr.streams)},
                "instrument": s.inst.as_dict(), "frames": reader.frames, "truncated": reader.truncated,
                "tail_bytes": reader.tail_bytes, "recv_backwards": reader.recv_backwards,
                "time": {"ts": "exchange time, naive Moscow", "recv_ts": "receive time, UTC in file -> naive Moscow"},
                "checks": {**checks[k].c, **s.extra}}
        # Retry close() with Windows file-locking resilience: retry os.replace up to 5 times
        err = None
        rows = 0
        for attempt in range(5):
            try:
                rows = sinks[k].close(meta)
                err = None
                break
            except OSError as e:
                err = e
                time.sleep(1 + attempt * 2)
        if err is not None:
            # Failed to write after retries; abort remaining sinks and propagate
            for s_fail in list(sinks.values())[k+1:]:
                s_fail.abort()
            raise err
        if rows == 0 and out_paths[k].exists():
            out_paths[k].unlink()          # an old output of a raw file that now decodes to nothing (it was
            #                                replaced on the server): the raw file is the truth, no empty files
        res["outputs"][s.kind] = {"rows": rows, "path": str(out_paths[k]) if rows else None,
                                  "checks": {**checks[k].c, **s.extra}, "instrument": s.inst.as_dict()}
    if not any(o["rows"] for o in res["outputs"].values()):
        res["status"] = "empty"            # header only (a contract without a single frame that day): no file
    if reader.truncated:
        msg = f"{rp.name}: truncated (gzip cut or incomplete last frame, {reader.tail_bytes} tail bytes)"
        res["warnings"].append(msg)
        log.warning("%s", msg)
    res["seconds"] = round(time.monotonic() - t0, 2)
    return res


def _select_raw(p: Paths, days: set[str] | None, lo: str | None, hi: str | None, symbols: set[str] | None,
                streams: set[str] | None) -> list[Path]:
    out = []
    base = raw_dir(p)
    if not base.exists():
        return out
    for d in sorted(x.name for x in base.iterdir() if x.is_dir() and not x.name.startswith("_")):
        if (days and d not in days) or (lo and d < lo) or (hi and d > hi):
            continue
        for f in sorted((base / d).iterdir()):
            parsed = parse_name(f.name)
            if not parsed or not f.is_file():
                continue
            if symbols and parsed[0] not in symbols:
                continue
            if streams and parsed[2] not in streams:
                continue
            out.append(f)
    return out


def low_priority() -> None:
    """Run this process below normal CPU priority: decoding is pure CPU (~2-2.5 CPU-s per MB of .qsh) and must never
    slow down the live collectors. Windows: BELOW_NORMAL_PRIORITY_CLASS; elsewhere nice +10."""
    try:
        if sys.platform == "win32":
            import ctypes
            k32 = ctypes.windll.kernel32
            k32.SetPriorityClass(k32.GetCurrentProcess(), 0x00004000)
        else:
            os.nice(10)
    except Exception:           # pragma: no cover - best effort
        pass


DEFAULT_DECODE_WORKERS = max(1, min(4, (os.cpu_count() or 2) - 2))


def decode(p: Paths, *, days=None, lo=None, hi=None, symbols=None, streams=None, workers: int = 1,
           force: bool = False) -> dict:
    files = _select_raw(p, days, lo, hi, symbols, streams)
    files.sort(key=lambda f: f.parent.name, reverse=True)          # newest days first
    stats = {"files": len(files), "decoded": 0, "empty": 0, "up_to_date": 0, "skipped": 0, "failed": 0, "rows": 0,
             "truncated": 0, "failures": []}
    log.info("decode: %d raw files, %d workers", len(files), workers)
    t0 = time.monotonic()

    def account(res):
        st = res.get("status")
        if st in ("decoded", "empty"):
            stats[st] += 1
            stats["rows"] += sum(o["rows"] for o in res["outputs"].values())
            stats["truncated"] += bool(res.get("truncated"))
        elif st in ("up_to_date", "skipped"):
            stats[st] += 1
        # Log warnings captured in worker processes
        for warn in res.get("warnings", []):
            log.warning("decode: %s", warn)
        n = stats["decoded"] + stats["empty"] + stats["up_to_date"] + stats["skipped"] + stats["failed"]
        if n % 500 == 0:
            log.info("decode: %d/%d files, %d rows, %.0fs", n, len(files), stats["rows"], time.monotonic() - t0)

    if workers <= 1:
        for f in files:
            try:
                account(decode_file(str(p.root), str(f), force))
            except Exception as e:
                stats["failed"] += 1
                if len(stats["failures"]) < 1000:
                    stats["failures"].append(f"{f.name}: {type(e).__name__}: {e}")
                log.warning("decode FAILED %s: %s: %s", f.name, type(e).__name__, e)
    else:
        from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
        from concurrent.futures.process import BrokenProcessPool
        import moexdata.qscalp as mod        # workers must import the module by its package name, not __main__
        todo = iter(files)
        pending: dict = {}
        try:
            with ProcessPoolExecutor(max_workers=workers, initializer=mod.low_priority) as ex:
                while True:
                    try:
                        while len(pending) < workers * 4:          # bounded window: ~570k files must not all be queued
                            f = next(todo, None)
                            if f is None:
                                break
                            pending[ex.submit(mod.decode_file, str(p.root), str(f), force)] = f
                    except BrokenProcessPool as e:
                        # Worker processes crashed; abort remaining work and report
                        log.error("decode: BrokenProcessPool; exiting: %s", e)
                        for fu in pending:
                            try:
                                fu.cancel()
                            except Exception:
                                pass
                        stats["failed"] += len(pending)
                        raise
                    if not pending:
                        break
                    done, _ = wait(pending, return_when=FIRST_COMPLETED)
                    for fu in done:
                        f = pending.pop(fu)
                        try:
                            account(fu.result())
                        except BrokenProcessPool as e:
                            # Pool broken while waiting for results
                            log.error("decode: BrokenProcessPool on result; exiting: %s", e)
                            stats["failed"] += len(pending)
                            raise
                        except Exception as e:
                            stats["failed"] += 1
                            if len(stats["failures"]) < 1000:
                                stats["failures"].append(f"{f.name}: {type(e).__name__}: {e}")
                            log.warning("decode FAILED %s: %s: %s", f.name, type(e).__name__, e)
        except BrokenProcessPool as e:
            log.error("decode: ProcessPoolExecutor broken; %d pending files, exiting", len(pending))
            raise RuntimeError(f"ProcessPoolExecutor broken (workers crashed); {len(pending)} files failed") from e
    stats["seconds"] = round(time.monotonic() - t0, 1)
    log.info("decode done: %s", {k: v for k, v in stats.items() if k != "failures"})
    return stats


# ══ inventory + mirror (network) ═════════════════════════════════════════════════════════════════════════════════════
class _Http:
    """Polite client for the IIS listing server: <= 2 req/s shared by all workers, retries with backoff."""

    def __init__(self, rate: float = MAX_RATE, connections: int = 4):
        if rate > MAX_RATE:
            log.warning("rate %.1f req/s capped at %.1f (third-party server)", rate, MAX_RATE)
        self.limiter = RateLimiter(min(max(rate, 0.1), MAX_RATE), burst=1)
        self.requests = 0
        self.bytes = 0
        self.http = httpx.AsyncClient(
            verify=ssl_context(), follow_redirects=True, headers={"User-Agent": USER_AGENT},
            timeout=httpx.Timeout(300, connect=30),
            limits=httpx.Limits(max_connections=connections, max_keepalive_connections=connections))

    async def aclose(self):
        await self.http.aclose()

    async def get(self, url: str, raw: bool = False, attempts: int = 6) -> tuple[int, bytes]:
        """Returns (status, body). 404 -> (404, b''); other failures retried, then raised."""
        delay = 3.0
        err = ""
        for attempt in range(1, attempts + 1):
            await self.limiter.acquire()
            self.requests += 1
            try:
                if raw:   # byte-exact: no transparent content decoding
                    async with self.http.stream("GET", url, headers={"Accept-Encoding": "identity"}) as r:
                        body = b"".join([c async for c in r.aiter_raw()])
                        status = r.status_code
                        retry_after = r.headers.get("retry-after")
                else:
                    r = await self.http.get(url)
                    body, status, retry_after = r.content, r.status_code, r.headers.get("retry-after")
            except (httpx.TransportError, httpx.TimeoutException) as e:
                err = type(e).__name__
            else:
                self.bytes += len(body)
                if status == 200:
                    return status, body
                if status == 404:
                    return 404, b""
                if status == 429:
                    try:
                        wait = min(float(retry_after or 60), 900.0)
                    except ValueError:             # an HTTP-date instead of seconds
                        wait = 60.0
                    log.warning("429 from qscalp; pausing %.0fs and halving the rate", wait)
                    self.limiter.slow_down()
                    await asyncio.sleep(wait)
                err = f"HTTP {status}"
            if attempt < attempts:
                await asyncio.sleep(delay)
                delay = min(delay * 2, 120)
        raise RuntimeError(f"GET {url}: {err} after {attempts} attempts")


_END_RE = re.compile(r"</pre>\s*<hr>\s*</body>\s*</html>\s*$", re.I)


def parse_root(text: str) -> list[str]:
    """Day directories of the root listing. Raises on an unexpected or incomplete page, or when a date-like link
    was not recognised as a day directory (review fix: a silently short listing would shrink the whole mirror)."""
    if "erinrv.qscalp.ru - /" not in text or not _END_RE.search(text):
        raise RuntimeError("root listing: unexpected or incomplete page")
    days = sorted(set(_DAY_RE.findall(text)))
    links = set(re.findall(r'<A HREF="/(\d{4}-\d{2}-\d{2})/">', text, re.I))
    if links != set(days):
        raise RuntimeError(f"root listing: {len(links)} day links but {len(days)} parsed day directories")
    return days


def parse_day(text: str, day: str) -> list[tuple[str, int]]:
    """(name, size) of every file of a day listing. Raises on an unexpected or incomplete page, when a file link
    was not parsed, or when a link text differs from its target (review fix: the listing is the mirror's only
    source of truth, a short parse would silently skip files forever)."""
    if f"erinrv.qscalp.ru - /{day}/" not in text or not _END_RE.search(text):
        raise RuntimeError(f"listing of {day}: unexpected or incomplete page")
    out = []
    for size, href, name in _FILE_RE.findall(text):
        name = html.unescape(name)
        if unquote(href) != f"/{day}/{name}":
            raise RuntimeError(f"listing of {day}: link {href!r} does not match its text {name!r}")
        out.append((name, int(size)))
    n_links = len(re.findall(rf'<A HREF="/{re.escape(day)}/[^"]+">', text, re.I))
    if n_links != len(out):
        raise RuntimeError(f"listing of {day}: {n_links} file links but {len(out)} parsed")
    return sorted(out)


def _read_json(path: Path, default=None):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        return default


def _write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=1, default=str), encoding="utf-8")
    os.replace(tmp, path)


def _now() -> str:
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")


async def _list_root(http: _Http, p: Paths) -> list[str]:
    st, body = await http.get(BASE_URL + "/")
    if st != 200:
        raise RuntimeError(f"root listing: HTTP {st}")
    days = parse_root(body.decode("utf-8", "replace"))
    _write_json(inv_dir(p) / "root.json", {"listed_at": _now(), "days": days})
    return days


async def _list_day(http: _Http, p: Paths, day: str) -> dict:
    st, body = await http.get(f"{BASE_URL}/{day}/")
    if st == 404:
        rec = {"date": day, "listed_at": _now(), "error": "404", "files": []}
    else:
        rec = {"date": day, "listed_at": _now(), "files": parse_day(body.decode("utf-8", "replace"), day)}
    _write_json(inv_dir(p) / "days" / f"{day}.json", rec)
    return rec


def _stream_class(symbol: str) -> str:
    """Rough instrument class for the summary: futures / fx / index / share."""
    if symbol.endswith("_FT") or re.fullmatch(r"[A-Za-z]{2}[FGHJKMNQUVXZ]\d", symbol):
        return "futures"
    if re.search(r"(TOM|TOD|TODTOM)$", symbol) or symbol.startswith(("USD", "EUR", "CNY")):
        return "fx"
    if symbol in ("MICEX", "MICEXINDEXCF", "RTSI", "IMOEX", "IMOEX_TQBR", "RTS"):
        return "index"
    return "share"


def summarize(p: Paths, sampled_every: int | None = None) -> dict:
    root = _read_json(inv_dir(p) / "root.json", {"days": []})
    all_days = root["days"]
    per_year: dict[str, dict] = {}
    per_stream: dict[str, list] = {}
    per_class: dict[str, list] = {}
    symbols: dict[str, int] = {}
    listed = 0
    files = size = 0
    idx: dict[str, list] = {k: [] for k in ("date", "symbol", "stream", "file_stream", "size", "class",
                                            "iss_shortname", "name")}
    for day in all_days:
        rec = _read_json(inv_dir(p) / "days" / f"{day}.json")
        y = per_year.setdefault(day[:4], {"days": 0, "listed_days": 0, "files": 0, "bytes": 0})
        y["days"] += 1
        if rec is None:
            continue
        listed += 1
        y["listed_days"] += 1
        d0 = dt.date.fromisoformat(day)
        for name, sz in rec["files"]:
            parsed = parse_name(name)
            sym, st = (parsed[0], parsed[2]) if parsed else ("?", "?")
            cls = _stream_class(sym)
            for k, v in (("date", d0), ("symbol", sym), ("stream", FILE_STREAMS.get(st)), ("file_stream", st),
                         ("size", sz), ("class", cls), ("iss_shortname", iss_shortname(sym)), ("name", name)):
                idx[k].append(v)
            y["files"] += 1
            y["bytes"] += sz
            files += 1
            size += sz
            ps = per_stream.setdefault(st, [0, 0])
            ps[0] += 1
            ps[1] += sz
            pc_ = per_class.setdefault(cls, [0, 0])
            pc_[0] += 1
            pc_[1] += sz
            symbols[sym] = symbols.get(sym, 0) + 1
    est = 0.0
    est_files = 0.0
    for y in per_year.values():
        y["est_bytes"] = y["bytes"] / y["listed_days"] * y["days"] if y["listed_days"] else None
        est += y["est_bytes"] or 0
        est_files += y["files"] / y["listed_days"] * y["days"] if y["listed_days"] else 0
    all_years = all(y["listed_days"] for y in per_year.values())
    out = {"made_at": _now(), "days": len(all_days), "listed_days": listed, "files": files, "bytes": size,
           "gb": round(size / 1e9, 2), "complete": listed == len(all_days) and bool(all_days),
           # extrapolated per year from the listed days; null until every year has at least one listed day
           "estimated_total_gb": round(est / 1e9, 1) if all_years else None,
           "estimated_total_files": round(est_files) if all_years else None, "sampled_every": sampled_every,
           "per_year": per_year, "per_stream": {k: {"files": v[0], "gb": round(v[1] / 1e9, 2)} for k, v in
                                                per_stream.items()},
           "per_class": {k: {"files": v[0], "gb": round(v[1] / 1e9, 2)} for k, v in per_class.items()},
           "symbols": len(symbols), "first_day": all_days[0] if all_days else None,
           "last_day": all_days[-1] if all_days else None}
    _write_json(inv_dir(p) / "summary.json", out)
    if idx["date"]:
        t = pa.table({"date": pa.array(idx["date"], pa.date32()), "symbol": pa.array(idx["symbol"], pa.string()),
                      "stream": pa.array(idx["stream"], pa.string()),
                      "file_stream": pa.array(idx["file_stream"], pa.string()),
                      "size": pa.array(idx["size"], pa.int64()), "class": pa.array(idx["class"], pa.string()),
                      "iss_shortname": pa.array(idx["iss_shortname"], pa.string()),
                      "name": pa.array(idx["name"], pa.string())})
        write_parquet(files_index_path(p), t, {"dataset": "qscalp_inventory", "src": BASE_URL,
                                               "listed_days": listed, "days": len(all_days),
                                               "complete": out["complete"], "sampled_every": sampled_every})
    return out


def files_index_path(p: Paths) -> Path:
    """One row per file on the server (from the inventory): lake/qscalp_inventory/files.parquet."""
    return lake_file(p, "qscalp_inventory", name="files")


def iss_shortname(symbol: str) -> str | None:
    """Old SmartCOM futures names are the ISS SHORTNAME plus '_FT' ('Si-6.23_FT' -> 'Si-6.23', SECID SiM3); the
    newer names (SiZ6, GAZP, USD000UTSTOM) already are ISS SECIDs, so there is nothing to map for them."""
    return symbol[:-3] if symbol.endswith("_FT") else None


class Busy(RuntimeError):
    """Another process of this root is talking to the QScalp server right now."""


class NetLock:
    """One process per data root may talk to erinrv.qscalp.ru at a time (inventory / mirror / daily), so the
    <= 2 req/s promise holds across processes too. An OS file lock on raw/qscalp/_inventory/network.lock: released
    by the OS when the process dies, never stale."""

    def __init__(self, p: Paths):
        self.path = inv_dir(p) / "network.lock"
        self.owner = inv_dir(p) / "network.owner.json"
        self.f = None

    def acquire(self, what: str) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        f = open(self.path, "a+b")
        try:
            if sys.platform == "win32":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            holder = _read_json(self.owner, {})
            raise Busy(f"another qscalp network process holds {self.path} ({holder})") from None
        self.f = f
        _write_json(self.owner, {"pid": os.getpid(), "what": what, "since": _now()})

    def release(self) -> None:
        if self.f is None:
            return
        try:
            if sys.platform == "win32":
                import msvcrt
                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.f, fcntl.LOCK_UN)
        except OSError:
            pass
        self.f.close()
        self.f = None


async def inventory_async(p: Paths, *, refresh: bool = False, refresh_days: int = 10,
                          sample_every: int | None = None, days: list[str] | None = None,
                          rate: float = MAX_RATE) -> dict:
    """List the root, then every day directory not listed yet (or listed within `refresh_days` of the newest
    day: recent days may still be filled). sample_every=N lists every N-th day only (size estimate). Raises Busy
    when another process of this root is talking to the server."""
    lock = NetLock(p)
    lock.acquire("inventory")
    http = _Http(rate)
    try:
        all_days = await _list_root(http, p)
        cands = all_days
        if days:
            cands = [d for d in all_days if d in set(days)]
            missing = sorted(set(days) - set(all_days))
            if missing:
                log.warning("days not on the server: %s", missing)
        elif sample_every:
            cands = all_days[::sample_every]
        newest = all_days[-1] if all_days else ""
        fresh_from = (dt.date.fromisoformat(newest) - dt.timedelta(days=refresh_days)).isoformat() if newest else ""
        todo = [d for d in cands
                if refresh or d >= fresh_from or not (inv_dir(p) / "days" / f"{d}.json").exists()]
        log.info("inventory: %d days on the server, %d to list (%.0f min at %.1f req/s)", len(all_days), len(todo),
                 len(todo) / http.limiter.base_rate / 60, http.limiter.base_rate)
        q: asyncio.Queue = asyncio.Queue()
        for d in reversed(todo):
            q.put_nowait(d)
        done = 0
        failed: list[str] = []

        async def worker():
            nonlocal done
            while True:
                try:
                    d = q.get_nowait()
                except asyncio.QueueEmpty:
                    return
                try:
                    await _list_day(http, p, d)
                except Exception as e:     # one day must not stop the others; reported (exit code 1), retried
                    failed.append(f"{d}: {type(e).__name__}: {e}")   # by the next inventory / mirror run
                    log.warning("listing %s failed: %s: %s", d, type(e).__name__, e)
                done += 1
                if done % 100 == 0:
                    log.info("inventory: %d/%d days listed", done, len(todo))

        await asyncio.gather(*(worker() for _ in range(2)))
    finally:
        await http.aclose()
        lock.release()
    s = summarize(p, sample_every)
    s["requests"] = http.requests
    s["failed_days"] = failed
    return s


def _verify_payload(body: bytes) -> str | None:
    """None if the body is a complete QSH v4 file (gzip or plain), else the problem."""
    try:
        data, truncated = inflate(body)
    except Exception as e:           # pragma: no cover
        return f"inflate: {e}"
    if truncated:
        return "gzip truncated/corrupt"
    if not data.startswith(SIGNATURE) or len(data) <= len(SIGNATURE) or data[len(SIGNATURE)] != 4:
        return "no QSH v4 signature"
    return None


async def mirror_async(p: Paths, *, days: list[str] | None = None, lo: str | None = None, hi: str | None = None,
                       symbols: set[str] | None = None, streams: set[str] | None = None, rate: float = MAX_RATE,
                       workers: int = 3, max_files: int | None = None, oldest_first: bool = False,
                       by_day: bool = False) -> dict:
    """Download every inventoried file that is missing locally or has a different size. Byte-exact copies,
    written via *.part + rename, checked against the listed size and for a complete gzip + QSH v4 signature.
    Order: stream by stream -- Quotes (the only free order-book history, unique), Deals, AuxInfo -- and inside a
    stream days newest first (oldest_first flips it); by_day=True fetches day by day instead (daily increment).
    Raises Busy when another process of this root is talking to the server."""
    lock = NetLock(p)
    lock.acquire("mirror")
    http = _Http(rate, connections=max(workers, 2))
    stop_file = p.state / "stop-qscalp"          # same convention as the runner: <root>/state/stop-<lane>
    if stop_file.exists():
        stop_file.unlink()
    stats = {"listed_files": 0, "present": 0, "todo": 0, "todo_bytes": 0, "downloaded": 0, "bytes": 0,
             "missing_404": 0, "failed": 0, "bad_payload": 0, "failures": []}
    t_start = time.monotonic()
    try:
        root = _read_json(inv_dir(p) / "root.json")
        all_days = root["days"] if root else await _list_root(http, p)
        sel = [d for d in all_days if (not days or d in set(days)) and (not lo or d >= lo) and (not hi or d <= hi)]
        sel.sort(reverse=not oldest_first)
        todo: list[tuple[str, str, int]] = []
        for d in sel:
            rec = _read_json(inv_dir(p) / "days" / f"{d}.json")
            if rec is None:
                try:
                    rec = await _list_day(http, p, d)
                except Exception as e:   # skip this day (reported, exit code 1), keep mirroring the others
                    stats["failed"] += 1
                    if len(stats["failures"]) < 1000:
                        stats["failures"].append(f"{d}/: listing: {type(e).__name__}: {e}")
                    log.warning("mirror: listing of %s failed: %s: %s", d, type(e).__name__, e)
                    continue
            local: dict[str, int] = {}
            if (raw_dir(p) / d).is_dir():
                with os.scandir(raw_dir(p) / d) as it:
                    local = {e.name: e.stat().st_size for e in it if e.is_file()}
            for name, size in rec["files"]:
                parsed = parse_name(name)
                if parsed is None:
                    log.warning("unexpected file name %s/%s (kept, mirrored as is)", d, name)
                    if symbols or streams:
                        continue
                elif (symbols and parsed[0] not in symbols) or (streams and parsed[2] not in streams):
                    continue
                stats["listed_files"] += 1
                if local.get(safe(name)) == size:
                    stats["present"] += 1
                    continue
                todo.append((d, name, size))
        if not by_day:     # stable: keeps the day order inside each stream
            todo.sort(key=lambda t: STREAM_ORDER.get((parse_name(t[1]) or ("", "", ""))[2], len(STREAM_ORDER)))
        if max_files is not None:
            todo = todo[:max_files]
        stats["todo"] = len(todo)
        stats["todo_bytes"] = sum(t[2] for t in todo)
        log.info("mirror: %d files listed, %d present, %d to fetch (%.2f GB), >= %.1f h at %.1f req/s",
                 stats["listed_files"], stats["present"], len(todo), stats["todo_bytes"] / 1e9,
                 len(todo) / http.limiter.base_rate / 3600, http.limiter.base_rate)
        q: asyncio.Queue = asyncio.Queue()
        for t in todo:
            q.put_nowait(t)
        t0 = time.monotonic()

        async def worker():
            while not stop_file.exists():
                try:
                    d, name, size = q.get_nowait()
                except asyncio.QueueEmpty:
                    return
                try:
                    st, body = await http.get(file_url(d, name), raw=True)
                except Exception as e:
                    stats["failed"] += 1
                    if len(stats["failures"]) < 1000:
                        stats["failures"].append(f"{d}/{name}: {e}")
                    log.warning("mirror FAILED %s/%s: %s", d, name, e)
                    continue
                if st == 404:
                    stats["missing_404"] += 1
                    log.warning("mirror: %s/%s listed but 404", d, name)
                    continue
                if len(body) != size:
                    stats["failed"] += 1
                    if len(stats["failures"]) < 1000:
                        stats["failures"].append(f"{d}/{name}: {len(body)} bytes, listed {size}")
                    log.warning("mirror: %s/%s got %d bytes, listed %d (retry next run)", d, name, len(body), size)
                    continue
                problem = _verify_payload(body)
                if problem:        # keep the byte-exact copy anyway (it is what the server has); decode flags it
                    stats["bad_payload"] += 1
                    log.warning("mirror: %s/%s: %s (kept as served)", d, name, problem)
                dst = raw_file(p, d, name)
                tmp = dst.with_suffix(dst.suffix + ".part")
                err = None
                for attempt in range(5):
                    # review fix: an OSError here (Windows sharing violation while `decode` or an antivirus scanner
                    # has the old file open, disk full) used to escape the worker and abort the whole mirror
                    try:
                        dst.parent.mkdir(parents=True, exist_ok=True)
                        tmp.write_bytes(body)
                        os.replace(tmp, dst)
                        err = None
                        break
                    except OSError as e:
                        err = e
                        await asyncio.sleep(1 + attempt * 2)
                if err is not None:
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
                    stats["failed"] += 1
                    if len(stats["failures"]) < 1000:
                        stats["failures"].append(f"{d}/{name}: write: {type(err).__name__}: {err}")
                    log.warning("mirror: %s/%s could not be written (%s: %s); retry next run", d, name,
                                type(err).__name__, err)
                    continue
                stats["downloaded"] += 1
                stats["bytes"] += len(body)
                if stats["downloaded"] % 500 == 0:
                    el = time.monotonic() - t0
                    log.info("mirror: %d/%d files, %.2f GB, %.2f files/s, %.1f MB/s (at %s)", stats["downloaded"],
                             len(todo), stats["bytes"] / 1e9, stats["downloaded"] / el, stats["bytes"] / el / 1e6, d)

        await asyncio.gather(*(worker() for _ in range(max(1, workers))))
        if stop_file.exists():
            log.info("mirror: stopped by %s", stop_file)
    finally:
        await http.aclose()
        lock.release()
    stats["requests"] = http.requests
    stats["seconds"] = round(time.monotonic() - t_start, 1)
    stats["mb_per_s"] = round(stats["bytes"] / 1e6 / max(stats["seconds"], 1e-3), 2)
    log.info("mirror done: %s", {k: v for k, v in stats.items() if k != "failures"})
    return stats


def inventory(p: Paths, **kw) -> dict:
    return aio.run(inventory_async(p, **kw))


def mirror(p: Paths, **kw) -> dict:
    return aio.run(mirror_async(p, **kw))


def daily(p: Paths, days_back: int = 14, workers: int = DEFAULT_DECODE_WORKERS) -> dict:
    """Daily increment: re-list the last `days_back` days (+ any day never listed), fetch what is missing in them,
    decode them. If a backfill mirror is running (network lock held), only the decode step runs -- the next daily
    run or the backfill itself picks the new files up (both skip what is already on disk)."""
    out: dict = {}
    today = dt.datetime.now(MSK).date()
    lo = (today - dt.timedelta(days=days_back)).isoformat()
    try:
        s = inventory(p, refresh_days=days_back)
        out["inventory"] = {k: s.get(k) for k in ("days", "listed_days", "files", "gb", "last_day", "requests",
                                                  "failed_days")}
        m = mirror(p, lo=lo, by_day=True)
        out["mirror"] = {k: v for k, v in m.items() if k != "failures"}
        out["mirror_failures"] = m["failures"][:50]
    except Busy as e:
        log.warning("daily: network steps skipped: %s", e)
        out["network"] = f"skipped: {e}"
    low_priority()
    out["decode"] = decode(p, lo=lo, workers=workers)
    try:
        out["qa"] = qa(p, lo=lo)
    except Exception as e:           # reported (exit code 1); the decoded files are fine, `qa` can be re-run alone
        log.warning("daily: qa failed: %s: %s", type(e).__name__, e)
        out["qa"] = {"error": f"{type(e).__name__}: {e}"}
    return out


def status(p: Paths) -> dict:
    s = _read_json(inv_dir(p) / "summary.json", {})
    base = raw_dir(p)
    files = size = 0
    per_stream: dict[str, list] = {}
    if base.exists():
        for d in base.iterdir():
            if d.is_dir() and not d.name.startswith("_"):
                with os.scandir(d) as it:
                    for e in it:
                        if e.name.endswith(".qsh"):
                            sz = e.stat().st_size
                            files += 1
                            size += sz
                            st = (parse_name(e.name) or ("", "", "?"))[2]
                            ps = per_stream.setdefault(st, [0, 0])
                            ps[0] += 1
                            ps[1] += sz
    lake = {}
    lroot = p.lake / SOURCE
    if lroot.exists():
        for sd in lroot.iterdir():
            if sd.is_dir():
                n = sum(1 for _ in sd.rglob("*.parquet"))
                lake[sd.name] = n
    qa_flags = None
    if qa_path(p).exists():
        try:
            fl = pq.read_table(qa_path(p), columns=["flag"], partitioning=None).column("flag").to_pylist()
            qa_flags = {k: fl.count(k) for k in sorted(set(fl))}
        except Exception as e:
            qa_flags = f"unreadable: {e}"
    return {"inventory": {k: s.get(k) for k in ("days", "listed_days", "files", "gb", "complete",
                                                "estimated_total_gb", "estimated_total_files", "first_day",
                                                "last_day", "per_stream")},
            "mirrored": {"files": files, "gb": round(size / 1e9, 2),
                         "per_stream": {k: {"files": v[0], "gb": round(v[1] / 1e9, 2)} for k, v in per_stream.items()}},
            "lake_files": lake, "qa_flags": qa_flags, "last_network_owner": _read_json(NetLock(p).owner, None)}


# ══ QA: per symbol-day quality flag vs ISS (BACKFILL_PLAN Q1) ═══════════════════════════════════════════════════════
# Offline: the decoder's per-file metadata joined with the ISS daily history the `history` / `history_weekend`
# datasets already keep in the lake (no request). Reference boards = what QScalp records: TQBR shares, CETS fx,
# FORTS by SECID. Tolerances: SmartCOM loses 0.01-0.1 % of share trades on a normal day; FORTS NUMTRADES also
# counts a few trades the feed never shows (SiZ6 2026-09-25: -0.08 %).
QA_TOL = {"share": 0.001, "fx": 0.005, "futures": 0.005}
QA_REPLAY_LAG_S = 600
QA_REF = (("share", "history", "stock", "shares", "TQBR"), ("share", "history_weekend", "stock", "shares", "TQBR"),
          ("fx", "history", "currency", "selt", "CETS"), ("futures", "history", "futures", "forts", None))


def qa_path(p: Paths) -> Path:
    return lake_file(p, "qscalp_qa", name="days")


def _iss_reference(p: Paths, years: set[int]) -> dict:
    """{cls: {'months': {(y, m): last stored date}, 'days': {date}, 'n': {(secid, date): numtrades},
    'n_weekend': {...}}}."""
    ref: dict = {}
    for cls, ds, eng, mkt, board in QA_REF:
        r = ref.setdefault(cls, {"months": {}, "days": set(), "n": {}, "n_weekend": {}})
        for y in sorted(years):
            base = p.lake / ds / f"engine={eng}" / f"market={mkt}" / f"year={y}"
            if not base.is_dir():
                continue
            for f in sorted(base.glob("*.parquet")):
                try:
                    names = set(pq.read_schema(f).names)
                    cols = [c for c in ("tradedate", "boardid", "secid", "numtrades") if c in names]
                    t = pq.read_table(f, columns=cols, partitioning=None)
                except Exception as e:     # a file being rewritten right now: skip it, say so
                    log.warning("qa: cannot read %s: %s", f, e)
                    continue
                if not {"tradedate", "secid", "numtrades"} <= set(cols):
                    continue
                d_, s_, n_ = (t.column(c).to_pylist() for c in ("tradedate", "secid", "numtrades"))
                if ds == "history":        # the month counts as covered only by the main (all-session) table
                    ym = f.stem.split("-")
                    stored = [x for x in d_ if x is not None]
                    if len(ym) == 2 and ym[0].isdigit() and ym[1].isdigit() and stored:
                        r["months"][(int(ym[0]), int(ym[1]))] = max(stored)
                b_ = t.column("boardid").to_pylist() if "boardid" in cols else [None] * t.num_rows
                target = r["n_weekend"] if ds == "history_weekend" else r["n"]
                for d, s, n, b in zip(d_, s_, n_, b_):
                    if d is None or not n:
                        continue
                    r["days"].add(d)       # any board with trades: the market traded that day
                    if board is None or b == board:
                        target[(s, d)] = target.get((s, d), 0) + int(n)
    return ref


def _qa_flag(d: dt.date, sym: str, cls: str, deals: dict | None, aux: dict | None, ref: dict):
    """-> (flag, trading day per ISS or None, ISS NUMTRADES or None); see qa()."""
    r = ref.get(cls)
    last = r["months"].get((d.year, d.month)) if r else None
    newest = max(r["months"]) if r and r["months"] else None
    # a month is covered up to its last stored date; entirely once a later month is stored (the `history` dataset
    # writes whole months; the current month may lag a day behind -> such days stay 'no_reference', re-run later)
    covered = last is not None and (d <= last or (d.year, d.month) < newest)
    trading = (d in r["days"]) if covered else None
    comparable = cls in ("share", "fx") or (cls == "futures" and not sym.endswith("_FT")
                                             and d >= FORTS_CALENDAR_DAY_FROM)
    n = None
    if covered and trading and comparable:
        n = r["n_weekend"].get((sym, d)) if d.weekday() >= 5 and (sym, d) in r["n_weekend"] else r["n"].get((sym, d))
    replay = False
    for m in (deals, aux):
        if m:
            c, rows = m.get("checks") or {}, int(m.get("rows") or 0)
            lag = c.get("recv_lag_median_s")
            replay |= bool(rows and int(c.get("ts_other_day") or 0) > rows / 2)
            replay |= lag is not None and abs(lag) > QA_REPLAY_LAG_S
    if replay:
        return "replay", trading, n
    if trading is False:
        return "not_trading_day", trading, n
    if deals is not None and n is not None:
        diff = int(deals.get("rows") or 0) - n
        ok = abs(diff) <= max(1.0, QA_TOL.get(cls, 0.005) * n)
        return ("ok" if ok else ("loss" if diff < 0 else "excess")), trading, n
    if trading:
        if deals is None:
            return "no_deals", trading, n
        return ("no_iss_row" if comparable else "day_ok"), trading, n
    return "no_reference", trading, n


def qa(p: Paths, lo: str | None = None, hi: str | None = None) -> dict:
    """Write lake/qscalp_qa/days.parquet: one row per decoded symbol-day (any stream) with a quality flag
        replay           deal / aux exchange times of another day, or deals received > 10 min after their exchange
                         time: a broker replay / test feed (2017-10-07: SBER deals of 2017-09-18)
        not_trading_day  ISS has no trades of that market on the file's day (a non-trading weekend / holiday feed,
                         e.g. Si-12.17 on Saturday 2017-10-07: 1 M deals re-dated to that day)
        ok / loss / excess   deals vs ISS NUMTRADES of the day (shares TQBR incl. weekend sessions, fx CETS, FORTS
                         SECIDs since 2026-03-23 when the file day is the trading day), tolerance QA_TOL
        day_ok           a trading day per ISS, deal count not comparable (FORTS before 2026-03-23, '_FT' names)
        no_deals         a trading day, only quotes / aux decoded for the symbol (no deals file or no deal)
        no_iss_row       a trading day, but no ISS row of that symbol on the reference board
        no_reference     the ISS history of that month is not in the lake yet (re-run `qa` later)
    Consumers keep ok / loss / day_ok / no_deals / no_iss_row days and drop replay / not_trading_day.
    lo/hi limit the dates re-checked; rows of other dates are kept from the previous table. No request."""
    groups: dict[tuple, dict] = {}
    nfiles = 0
    for stream in ("deals", "aux", "quotes"):
        base = p.lake / SOURCE / f"stream={stream}"
        if not base.exists():
            continue
        for sd in base.iterdir():
            if not sd.is_dir():
                continue
            for f in sd.glob("*.parquet"):
                if (lo and f.stem < lo) or (hi and f.stem > hi):
                    continue
                try:
                    m = read_meta(f)
                    key = (dt.date.fromisoformat(m["date"]), m["symbol"])
                except Exception as e:
                    log.warning("qa: unreadable %s: %s", f, e)
                    continue
                nfiles += 1
                groups.setdefault(key, {})[stream] = m
    ref = _iss_reference(p, {d.year for d, _ in groups})
    cols: dict[str, list] = {k: [] for k in (
        "date", "symbol", "class", "flag", "streams", "deals", "iss_numtrades", "diff", "diff_pct",
        "iss_trading_day", "ts_other_day", "recv_lag_median_s", "recv_gaps_n", "replays_dropped",
        "tradeno_missing", "truncated", "connector", "app", "decoder")}
    flags: dict[str, int] = {}
    for (d, sym), g in groups.items():
        cls = _stream_class(sym)
        deals, aux = g.get("deals"), g.get("aux")
        flag, trading, n = _qa_flag(d, sym, cls, deals, aux, ref)
        flags[flag] = flags.get(flag, 0) + 1
        dc = (deals or {}).get("checks") or {}
        rows = int(deals.get("rows") or 0) if deals else None
        any_m = deals or aux or g.get("quotes")
        for k, v in (("date", d), ("symbol", sym), ("class", cls), ("flag", flag),
                     ("streams", ",".join(s for s in ("quotes", "deals", "aux") if s in g)), ("deals", rows),
                     ("iss_numtrades", n), ("diff", None if n is None or rows is None else rows - n),
                     ("diff_pct", None if not n or rows is None else round((rows - n) / n * 100, 4)),
                     ("iss_trading_day", trading),
                     ("ts_other_day", sum(int(((x or {}).get("checks") or {}).get("ts_other_day") or 0)
                                          for x in (deals, aux))),
                     ("recv_lag_median_s", dc.get("recv_lag_median_s")),
                     ("recv_gaps_n", dc.get("recv_gaps_n") if deals else None),
                     ("replays_dropped", dc.get("replays_dropped")), ("tradeno_missing", dc.get("tradeno_missing")),
                     ("truncated", any(bool(m.get("truncated")) for m in g.values())),
                     ("connector", (any_m.get("instrument") or {}).get("connector")),
                     ("app", (any_m.get("qsh") or {}).get("app")),
                     ("decoder", min(int(m.get("decoder") or 0) for m in g.values()))):
            cols[k].append(v)
    types = {"date": pa.date32(), "deals": pa.int64(), "iss_numtrades": pa.int64(), "diff": pa.int64(),
             "diff_pct": pa.float64(), "iss_trading_day": pa.bool_(), "ts_other_day": pa.int64(),
             "recv_lag_median_s": pa.float64(), "recv_gaps_n": pa.int64(), "replays_dropped": pa.int64(),
             "tradeno_missing": pa.int64(), "truncated": pa.bool_(), "decoder": pa.int64()}
    t = pa.table({k: pa.array(v, type=types.get(k, pa.string())) for k, v in cols.items()})
    out = qa_path(p)
    if (lo or hi) and out.exists():      # keep the rows of the dates not re-checked now
        old = pq.read_table(out, partitioning=None).replace_schema_metadata(None)
        dcol = old.column("date")
        keep = pa.array([False] * old.num_rows)
        if lo:
            keep = pc.or_(keep, pc.less(dcol, pa.scalar(dt.date.fromisoformat(lo), pa.date32())))
        if hi:
            keep = pc.or_(keep, pc.greater(dcol, pa.scalar(dt.date.fromisoformat(hi), pa.date32())))
        keep = pc.fill_null(keep, False)
        if old.schema.equals(t.schema) and pc.any(keep).as_py():
            t = pa.concat_tables([old.filter(keep), t])
    t = t.sort_by([("date", "ascending"), ("symbol", "ascending")])
    if t.num_rows:
        write_parquet(out, t, {"dataset": "qscalp_qa", "src": "lake/qscalp + lake/history, lake/history_weekend",
                               "tolerance": QA_TOL, "replay_lag_s": QA_REPLAY_LAG_S})
    res = {"files": nfiles, "symbol_days": len(groups), "flags": flags, "rows_total": t.num_rows,
           "path": str(out) if t.num_rows else None,
           "reference_months": {k: len(v["months"]) for k, v in ref.items()}}
    log.info("qa: %s", res)
    return res


# ══ CLI ══════════════════════════════════════════════════════════════════════════════════════════════════════════════
def _set(s: str | None) -> set[str] | None:
    return {x.strip() for x in s.split(",") if x.strip()} if s else None


def _streams(s: str | None) -> set[str] | None:
    """Accept file names (Deals, Quotes, AuxInfo) or lake names (deals, quotes, aux)."""
    if not s:
        return None
    rev = {v: k for k, v in FILE_STREAMS.items()}
    out = set()
    for x in _set(s) or ():
        k = next((f for f in FILE_STREAMS if f.lower() == x.lower()), None) or rev.get(x.lower())
        if not k:
            raise SystemExit(f"unknown stream {x}; use {sorted(FILE_STREAMS)}")
        out.add(k)
    return out


def main(argv: list[str] | None = None) -> int:
    from .runner import setup_logging
    ap = argparse.ArgumentParser(prog="python -m moexdata.qscalp", description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=None, help="data root (default MOEX_DATA_ROOT or D:\\moex_data)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    si = sub.add_parser("inventory", help="list the server (root + day directories), write summary.json")
    si.add_argument("--refresh", action="store_true", help="re-list every day")
    si.add_argument("--refresh-days", type=int, default=10, help="re-list days this close to the newest one")
    si.add_argument("--sample-every", type=int, default=None, help="list every N-th day only (size estimate)")
    si.add_argument("--days", default=None, help="comma list of days to list")
    si.add_argument("--rate", type=float, default=MAX_RATE)
    for name in ("mirror", "decode"):
        sp = sub.add_parser(name)
        sp.add_argument("--from", dest="lo", default=None)
        sp.add_argument("--to", dest="hi", default=None)
        sp.add_argument("--days", default=None)
        sp.add_argument("--symbols", default=None, help="comma list of file symbols (GAZP, Si-6.23_FT, SiZ6...)")
        sp.add_argument("--streams", default=None, help="Deals,Quotes,AuxInfo (default all)")
    sm = sub.choices["mirror"]
    sm.add_argument("--rate", type=float, default=MAX_RATE, help="requests/s, capped at 2")
    sm.add_argument("--workers", type=int, default=3)
    sm.add_argument("--max-files", type=int, default=None)
    sm.add_argument("--oldest-first", action="store_true")
    sm.add_argument("--by-day", action="store_true", help="day by day, all streams of a day together "
                                                          "(default: Quotes, then Deals, then AuxInfo)")
    sd = sub.choices["decode"]
    sd.add_argument("--workers", type=int, default=DEFAULT_DECODE_WORKERS,
                    help=f"decoder processes (default {DEFAULT_DECODE_WORKERS}; each takes one core, below-normal "
                         "priority)")
    sd.add_argument("--force", action="store_true")
    sy = sub.add_parser("daily", help="increment: inventory of recent days + mirror + decode + qa of them")
    sy.add_argument("--days-back", type=int, default=14)
    sy.add_argument("--workers", type=int, default=DEFAULT_DECODE_WORKERS)
    sq = sub.add_parser("qa", help="quality flag per deals file vs the ISS history in the lake (no request)")
    sq.add_argument("--from", dest="lo", default=None)
    sq.add_argument("--to", dest="hi", default=None)
    sub.add_parser("status")
    a = ap.parse_args(argv)
    p = get_paths(a.root)
    setup_logging(p.logs / "qscalp.log")
    try:
        return _run(a, p)
    except Busy as e:
        log.error("%s", e)
        return 3


def _run(a, p: Paths) -> int:
    if a.cmd == "inventory":
        s = inventory(p, refresh=a.refresh, refresh_days=a.refresh_days, sample_every=a.sample_every,
                      days=sorted(_set(a.days)) if a.days else None, rate=a.rate)
        print(json.dumps({k: v for k, v in s.items() if k != "per_year"}, ensure_ascii=False, indent=1))
        print(f"{'year':6} {'days':>5} {'listed':>6} {'files':>8} {'GB':>8} {'est GB':>8}")
        for y, v in sorted(s["per_year"].items()):
            est = v["est_bytes"] / 1e9 if v["est_bytes"] is not None else float("nan")
            print(f"{y:6} {v['days']:5d} {v['listed_days']:6d} {v['files']:8d} {v['bytes'] / 1e9:8.2f} {est:8.2f}")
        return 1 if s["failed_days"] else 0
    elif a.cmd == "mirror":
        s = mirror(p, days=sorted(_set(a.days)) if a.days else None, lo=a.lo, hi=a.hi, symbols=_set(a.symbols),
                   streams=_streams(a.streams), rate=a.rate, workers=a.workers, max_files=a.max_files,
                   oldest_first=a.oldest_first, by_day=a.by_day)
        print(json.dumps(s, ensure_ascii=False, indent=1))
        return 1 if s["failed"] else 0
    elif a.cmd == "decode":
        low_priority()
        s = decode(p, days=_set(a.days), lo=a.lo, hi=a.hi, symbols=_set(a.symbols), streams=_streams(a.streams),
                   workers=a.workers, force=a.force)
        print(json.dumps(s, ensure_ascii=False, indent=1))
        return 1 if s["failed"] else 0
    elif a.cmd == "daily":
        s = daily(p, days_back=a.days_back, workers=a.workers)
        print(json.dumps(s, ensure_ascii=False, indent=1, default=str))
        return 1 if (s["decode"]["failed"] or s.get("mirror", {}).get("failed")
                     or s.get("inventory", {}).get("failed_days") or "error" in s.get("qa", {})) else 0
    elif a.cmd == "qa":
        print(json.dumps(qa(p, lo=a.lo, hi=a.hi), ensure_ascii=False, indent=1))
    elif a.cmd == "status":
        print(json.dumps(status(p), ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())
