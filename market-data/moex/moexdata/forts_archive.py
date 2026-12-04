"""FORTS free archive -> Parquet.

Source (read-only): the mirror of https://ftp.moex.com/pub/info/stats/history/F/ (DECISIONS D-007),
    <src>/{folder year}/{FT|TE|FE|f|fm}*.zip   13,523 files, 2003..2021, one zip per trading day and kind:
  ft  FT{YYMMDD}.zip  every trade of the trading day, futures + options, 2003-01-04 .. 2017-04-13.
        .. 2006-10-31: one XLS, sheets futures_trades / options_trades, times as Excel serials
                       (SQL Server 1/300 s ticks -> rounded to ms), no trade_id before 2004-02;
        2006-11-01 ..: YYMMDDft.csv + YYMMDDot.csv, ';', ASCII/cp1251,
                       code;contract;price;amount;dat_time;trade_id[;Nosystem]  (Nosystem missing 2007-11..2008-07)
      The file of day D starts with the evening session of the previous trading day (D-1 18:00/19:00).
  te  TE{YYMMDD}.zip  trades of the evening session that opens trading day YYMMDD (a subset of ft),
      2008-11-26 .. 2017-04-13: YYMMDDfe.csv + YYMMDDoe.csv, same columns.
  f   daily results per contract, main session (sheets forts_summary / futures / options), 2003-09-01 .. 2021-07-09.
      Name fMMDDhh (year = folder, hh = snapshot hour) up to 2008, fYYMMDD from 2009.
  fe  FE{YYMMDD}.zip  the same for the evening session opening day YYMMDD (moment = previous evening ~23:50),
      2008-06-06 .. 2021-07-09.
  fm  fm{YYMMDD}.zip  results of the MICEX derivatives section (forts_summary_micex / futures_micex), 2011-2012.

Output (one Parquet per kind and trading day; deterministic path, atomic write, resumable):
    lake/forts_archive/kind={ft|te|fe|f|fm}/year={Y}/{YYYY-MM-DD}.parquet
    lake/forts_archive/kind={kind}_alt/year={Y}/{YYYY-MM-DD}_{zip stem}.parquet   other distinct versions of a day
    lake/forts_archive/_qa/sources.parquet   role of every source zip (primary/alt/duplicate/subset/misdated/empty)
    lake/forts_archive/_qa/daily.parquet     trades vs daily-results reconciliation per day and section
    lake/forts_archive/_qa/overlaps.parquet  trades present in two consecutive trades files (same trade_id)
    lake/forts_archive/_qa/te_only.parquet   te (evening) trades that no ft file holds (same trade_id)
    (a _qa table without rows has no file; one run per root at a time: logs/forts_archive.lock)
Schemas: TRADES_SCHEMA (ft, te) and SUMMARY_SCHEMA (f, fe, fm; the union of every column layout 2003..2021).
Timestamps are naive Moscow time as the exchange wrote them. Docs: moex_data/docs/datasets/forts_archive.md.

    python -m moexdata.forts_archive --src D:\\moex_data\\raw\\moex_ftp\\stats_history_F --root <root>
           [--kinds ft,te,f,fe,fm] [--years 2003-2006,2016] [--dates 2016-06-01,2016-06-01..2016-06-30]
           [--workers 4] [--priority low|normal] [--force] [--dry-run] [--plan] [--no-qa] [--qa-only]
"""
from __future__ import annotations

import argparse
import contextlib
import datetime as dt
import io
import json
import logging
import re
import sys
import time
import traceback
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor, as_completed
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.csv as pcsv
import pyarrow.parquet as pq

from .config import Paths, paths as get_paths
from .store import lake_file, read_meta, write_parquet

log = logging.getLogger("moexdata.forts_archive")

DATASET = "forts_archive"
PARSER_VERSION = 4                                  # bump -> days written by an older parser are redone
#   2 -> 3: trades rows doubled by a short-code collision are resolved (resolve_code_collisions)
#   3 -> 4: an empty code / contract of a CSV trade is null (as in XLS), not ''; checks count null contracts
KINDS = ("ft", "te", "f", "fe", "fm")
TRADE_KINDS = ("ft", "te")
PAIRS = (("ft", "f"), ("te", "fe"))                 # trades kind -> daily-results kind of the same session
DEFAULT_SRC = r"D:\moex_data\raw\moex_ftp\stats_history_F"
NAME_RE = re.compile(r"^(ft|te|fe|fm|f)(\d\d)(\d\d)(\d\d)(_?)\.zip$", re.I)
CSV_MEMBER_RE = re.compile(r"^(\d{6})(ft|ot|fe|oe)\.csv$", re.I)
XLS_MEMBER_RE = re.compile(r"^(ft|fe|fm|f)\d{6}\.xls$", re.I)
MS_PER_DAY = 86_400_000
EXCEL_EPOCH = {0: 25569, 1: 24107}                  # days from the Excel epoch (1900 / 1904 system) to 1970-01-01
EMPTY, TEXT, NUMBER, DATE, BOOLEAN, ERROR, BLANK = range(7)   # xlrd cell types

# ── schemas ─────────────────────────────────────────────────────────────────────────────────────────────────────────
_S, _F, _I, _TS, _D = pa.string(), pa.float64(), pa.int64(), pa.timestamp("ms"), pa.date32()

TRADES_SCHEMA = pa.schema([
    ("section", _S),            # futures | options
    ("trade_date", _D),         # trading (clearing) day = file date; dat_time of the evening session is D-1
    ("code", _S),               # short code, e.g. SiM6 / Si66000BF6
    ("contract", _S),           # full contract name, e.g. Si-6.16 / Si-6.16M150616CA 66000
    ("price", _F),
    ("amount", _I),             # contracts
    ("dat_time", _TS),          # trade time, naive MSK, ms
    ("trade_id", _I),           # exchange trade number; null in 2003 .. 2004-02 (XLS without trade_id)
    ("nosystem", pa.int8()),    # 1 = off-system (negotiated) trade, 0 = order book; null where the source has none
])

SUMMARY_SCHEMA = pa.schema([
    ("section", _S),            # summary (sector totals) | futures | options
    ("trade_date", _D),         # trading day of the file (fe: the day the evening session opens)
    ("forts_id", _S), ("forts_name", _S), ("forts_name_en", _S),          # summary rows only (F / O / MICEX)
    ("moment", _TS),            # snapshot time of the results (naive MSK)
    ("name", _S), ("name_en", _S), ("ticker", _S), ("short_ticker", _S), ("delivery_date", _D),
    ("bid", _F), ("ask", _F), ("average", _F), ("first_price", _F), ("max_price", _F), ("min_price", _F),
    ("last_price", _F), ("last_price_change", _F),
    ("rur_volume", _F), ("volume", _I), ("trades_num", _I), ("open_positions", _I), ("rur_open_positions", _F),
    ("quotation_price", _F), ("volat", _F),
    ("rur_volume_market", _F), ("volume_market", _I), ("trades_num_market", _I),
    ("rur_volume_tdq", _F), ("volume_tdq", _I), ("trades_num_tdq", _I),
    ("first_price_tdq", _F), ("max_price_tdq", _F), ("min_price_tdq", _F), ("last_price_tdq", _F),
    ("last_price_change_tdq", _F),
    ("unnamed_28", _F), ("unnamed_29", _F), ("unnamed_30", _F),   # 3 unlabeled columns of f 2014-07/08 (16 files)
])
SUMMARY_TYPES = {f.name: f.type for f in SUMMARY_SCHEMA}

SHEETS = {"forts_summary": "summary", "forts_summary_micex": "summary",
          "futures": "futures", "futures_micex": "futures", "options": "options", "options_micex": "options",
          "futures_trades": "futures", "options_trades": "options"}
IGNORED_SHEETS = {"help_ru", "help_en", "announcement"}          # docs / the 2009-08 file-renaming notice
HEADER_ALIASES = {"trades_tdq": "trades_num_tdq"}                # 2008..2014 spelling
TRADES_CSV_COLS = ["code", "contract", "price", "amount", "dat_time", "trade_id", "Nosystem"]
TRADES_XLS_COLS = ["code", "contract", "price", "amount", "dat_time", "trade_id"]


class FormatError(Exception):
    """The file does not look like any known layout -- never guess, report."""


# ── source discovery ────────────────────────────────────────────────────────────────────────────────────────────────
@dataclass(frozen=True)
class Source:
    rel: str                 # '2016/FT160601.zip' (relative to the source root)
    kind: str
    date: dt.date            # trading day from the file name
    hour: int | None = None  # snapshot hour of old-style f names (fMMDDhh)

    @property
    def folder_year(self) -> int:
        return int(self.rel.split("/")[0])

    @property
    def stem(self) -> str:
        return self.rel.split("/")[1].rsplit(".", 1)[0]


def parse_name(folder: str, name: str) -> Source | None:
    m = NAME_RE.match(name)
    if not m or not folder.isdigit():
        return None
    kind = m.group(1).lower()
    a, b, c = (int(x) for x in m.group(2, 3, 4))
    try:
        if kind == "f" and int(folder) <= 2008:          # fMMDDhh until the 2009-08-26 renaming (9 dates of
            return Source(f"{folder}/{name}", kind, dt.date(int(folder), a, b), c)   # 2009 keep MMDDhh inside)
        return Source(f"{folder}/{name}", kind, dt.date(2000 + a, b, c))
    except ValueError:
        return None


def scan(src: Path) -> tuple[dict[tuple[str, dt.date], list[Source]], list[str]]:
    """Group the source zips by (kind, trading day from the name). Returns (groups, unrecognized files)."""
    groups: dict[tuple[str, dt.date], list[Source]] = defaultdict(list)
    unknown = []
    for folder in sorted(src.iterdir()):
        if not folder.is_dir():
            unknown.append(folder.name)
            continue
        for f in sorted(folder.iterdir()):
            s = parse_name(folder.name, f.name)
            if s is None:
                unknown.append(f"{folder.name}/{f.name}")
            else:
                groups[(s.kind, s.date)].append(s)
    return dict(groups), unknown


def out_path(p: Paths, kind: str, d: dt.date) -> Path:
    return lake_file(p, DATASET, f"kind={kind}", f"year={d.year}", name=d.isoformat())


def alt_path(p: Paths, kind: str, d: dt.date, stem: str) -> Path:
    return lake_file(p, DATASET, f"kind={kind}_alt", f"year={d.year}", name=f"{d.isoformat()}_{stem}")


def qa_dir(p: Paths) -> Path:
    return p.lake / DATASET / "_qa"


# ── helpers ─────────────────────────────────────────────────────────────────────────────────────────────────────────
def _serial_to_ms(v: np.ndarray, datemode: int) -> np.ndarray:
    """Excel serial days -> epoch ms (rounded to ms: sources are SQL Server datetimes, 1/300 s ticks)."""
    return np.round(v * MS_PER_DAY).astype(np.int64) - EXCEL_EPOCH[datemode] * MS_PER_DAY


def _ts_text_ms(s: str) -> int:
    t = dt.datetime.fromisoformat(s.strip())
    return int((t - dt.datetime(1970, 1, 1)) / dt.timedelta(milliseconds=1))


def _num_text(s: str) -> float | None:
    s = s.strip().replace("\xa0", "").replace(" ", "")
    if not s:
        return None
    try:
        return float(s.replace(",", "."))
    except ValueError:
        raise FormatError(f"not a number: {s!r}") from None


def _convert(col: str, typ: pa.DataType, ts: list[int], vs: list, datemode: int, issues: Counter) -> pa.Array:
    """One XLS column (xlrd cell types + values) -> Arrow array of the canonical type."""
    n = len(ts)
    if pa.types.is_string(typ):
        out = []
        for t, v in zip(ts, vs):
            if t == TEXT:
                v = v.strip()
                out.append(v or None)
            elif t == NUMBER:
                out.append(str(int(v)) if float(v).is_integer() else repr(v))
            elif t in (EMPTY, BLANK):
                out.append(None)
            else:
                raise FormatError(f"{col}: unexpected cell type {t} value {v!r}")
        return pa.array(out, type=typ)
    # numeric / temporal: first to float (NaN = null), text parsed, errors -> null (counted)
    f = np.full(n, np.nan)
    text_ms: dict[int, int] = {}
    for i, (t, v) in enumerate(zip(ts, vs)):
        if t == NUMBER or t == DATE:
            f[i] = v
        elif t == TEXT:
            if not v.strip():
                continue
            if pa.types.is_timestamp(typ) or pa.types.is_date(typ):
                text_ms[i] = _ts_text_ms(v)
                issues[f"text_dates:{col}"] += 1
            else:
                x = _num_text(v)
                if x is not None:
                    f[i] = x
                    issues[f"text_numbers:{col}"] += 1
        elif t in (BOOLEAN, ERROR):
            issues[f"error_cells:{col}"] += 1
    null = np.isnan(f)
    if pa.types.is_timestamp(typ) or pa.types.is_date(typ):
        ms = np.zeros(n, dtype=np.int64)
        ms[~null] = _serial_to_ms(f[~null], datemode)
        for i, v in text_ms.items():
            ms[i] = v
            null[i] = False
        if pa.types.is_date(typ):
            if (ms[~null] % MS_PER_DAY).any():
                issues[f"date_with_time:{col}"] += int((ms[~null] % MS_PER_DAY != 0).sum())
            days = (ms // MS_PER_DAY).astype(np.int32)
            return pa.array(days, type=pa.date32(), mask=null)
        return pa.array(ms, type=typ, mask=null)
    if pa.types.is_integer(typ):
        bad = ~null & (f != np.round(f))
        if bad.any():
            raise FormatError(f"{col}: non-integer value {f[bad][0]!r}")
        return pa.array(np.where(null, 0, f).astype(np.int64), type=typ, mask=null)
    return pa.array(f, type=typ, mask=null)


def _open_xls(data: bytes):
    import xlrd   # only needed for the XLS years; installed into the venv (uv pip install xlrd)
    warn = io.StringIO()
    wb = xlrd.open_workbook(file_contents=data, logfile=warn, verbosity=0)
    return wb, warn.getvalue().strip()


def _norm_header(cells: list) -> list[str]:
    out: list[str] = []
    for i, v in enumerate(cells):
        h = str(v).strip().lower() if v not in (None, "") else ""
        h = HEADER_ALIASES.get(h, h) or f"unnamed_{i + 1}"
        if h in out:
            if h == "ticker" and "short_ticker" not in out:   # fe 2008-06-09: the short code is headed 'ticker'
                h = "short_ticker"
            else:
                raise FormatError(f"duplicate column {h!r}")
        out.append(h)
    return out


def _sheet_cells(sh) -> tuple[list[str], list[list[int]], list[list]]:
    hdr = _norm_header(sh.row_values(0)) if sh.nrows else []
    types = [list(sh.col_types(c, start_rowx=1)) for c in range(len(hdr))]
    values = [list(sh.col_values(c, start_rowx=1)) for c in range(len(hdr))]
    # cells right of the header must be empty (a longer row would be data without a column name)
    for c in range(len(hdr), sh.ncols):
        if any(t not in (EMPTY, BLANK) and not (t == TEXT and not v.strip())
               for t, v in zip(sh.col_types(c, 1), sh.col_values(c, 1))):
            raise FormatError(f"sheet {sh.name}: data in column {c + 1} without a header")
    return hdr, types, values


# ── parsed source ───────────────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class Parsed:
    src: Source
    table: pa.Table | None = None
    info: dict = field(default_factory=dict)
    role: str | None = None      # primary | alt | duplicate | subset | misdated | empty | error
    note: str = ""

    @property
    def rows(self) -> int:
        return self.table.num_rows if self.table is not None else 0

    def nonnull(self) -> int:
        t = self.table
        return 0 if t is None else sum(t.num_rows - c.null_count for c in t.columns)

    def moment_max(self):
        t = self.table
        if t is None or "moment" not in t.column_names:
            return None
        return pc.max(t["moment"]).as_py()


def _const(value, typ: pa.DataType, n: int) -> pa.Array:
    return pa.array([value] * n, type=typ)


# ── trades (ft, te) ─────────────────────────────────────────────────────────────────────────────────────────────────
def _trades_csv(data: bytes, section: str, d: dt.date, info: dict) -> pa.Table:
    if not data.isascii():
        data = data.decode("cp1251").encode("utf-8")
        info["non_ascii"] = True
    header = data.split(b"\n", 1)[0].decode().strip()
    cols = header.split(";")
    if cols not in (TRADES_CSV_COLS, TRADES_CSV_COLS[:6]):
        raise FormatError(f"unknown trades header {header!r}")
    types = {"code": _S, "contract": _S, "price": _F, "amount": _I, "dat_time": _TS, "trade_id": _I,
             "Nosystem": pa.int8()}
    t = pcsv.read_csv(pa.BufferReader(data), read_options=pcsv.ReadOptions(block_size=1 << 24),
                      parse_options=pcsv.ParseOptions(delimiter=";"),
                      convert_options=pcsv.ConvertOptions(column_types={c: types[c] for c in cols},
                                                          strings_can_be_null=False))
    expected = data.count(b"\n") + (0 if data.endswith(b"\n") else 1) - 1
    if t.num_rows != expected:
        expected = sum(1 for line in data.splitlines() if line.strip()) - 1
        if t.num_rows != expected:
            raise FormatError(f"{t.num_rows} rows parsed, {expected} data lines")
    n = t.num_rows
    for c in ("dat_time", "price", "amount"):        # a trade always has these (verified on the whole archive)
        if t[c].null_count:
            raise FormatError(f"{t[c].null_count} trades without {c}")
    nosys = t["Nosystem"] if "Nosystem" in cols else pa.nulls(n, pa.int8())
    # empty text -> null, as the XLS reader does (2010-03-12: the whole day has an empty contract, the code is there)
    code, contract = (pc.if_else(pc.equal(t[c], ""), pa.scalar(None, _S), t[c]) for c in ("code", "contract"))
    return pa.table([_const(section, _S, n), _const(d, _D, n), code, contract, t["price"], t["amount"],
                     t["dat_time"], t["trade_id"], nosys], schema=TRADES_SCHEMA)


def _trades_xls(wb, d: dt.date, info: dict) -> list[pa.Table]:
    out = []
    for sh in wb.sheets():
        if sh.name in IGNORED_SHEETS:
            continue
        section = SHEETS.get(sh.name)
        if section not in ("futures", "options") or not sh.name.endswith("_trades"):
            raise FormatError(f"unexpected sheet {sh.name!r} in a trades workbook")
        hdr, types, values = _sheet_cells(sh)
        if hdr not in (TRADES_XLS_COLS, TRADES_XLS_COLS[:5]):
            raise FormatError(f"unknown trades header {hdr}")
        issues: Counter = Counter()
        cols = {c: _convert(c, TRADES_SCHEMA.field(c).type, types[i], values[i], wb.datemode, issues)
                for i, c in enumerate(hdr)}
        n = sh.nrows - 1
        if n and cols["dat_time"].null_count:
            raise FormatError(f"{sh.name}: {cols['dat_time'].null_count} trades without time")
        if issues:
            info.setdefault("issues", {}).update(issues)
        out.append(pa.table([_const(section, _S, n), _const(d, _D, n), cols["code"], cols["contract"],
                             cols["price"], cols["amount"], cols["dat_time"],
                             cols.get("trade_id", pa.nulls(n, _I)), pa.nulls(n, pa.int8())], schema=TRADES_SCHEMA))
    return out


UNDERLYING_RE = re.compile(r"^[^-_ ]+-(\d{1,2})\.(\d{2})")   # 'Si-9.15', 'RTS-9.06_140906CA 100000' -> (9, 15)


def _expired(contract: str | None, day: dt.date) -> bool:
    """The contract (or the future under the option) expired before `day`: its month/year is over."""
    m = UNDERLYING_RE.match(contract or "")
    if not m or not 1 <= int(m.group(1)) <= 12:
        return False
    y, mo = 2000 + int(m.group(2)), int(m.group(1))
    return (y, mo) < (day.year, day.month)


def resolve_code_collisions(t: pa.Table, info: dict) -> pa.Table:
    """Two contracts with one short code (SiU5 = Si-9.05 and Si-9.15; SiZ1 = Si-12.01 and Si-12.11) made the exchange
    export write such a trade once per contract: same section, trade_id, code, price, amount, time, flag -- only
    `contract` differs (te 2010-09-09 .. 12-30: 126 trades). The variant whose contract expired before the trade is
    impossible and is dropped (recorded in info['code_collisions']). Groups this rule cannot settle (both contracts
    alive: ft 2006-07-25 RI00000I6 strikes 100000/200000, ft 2007-11-02 GM75000W7) stay as the source has them."""
    ids = t["trade_id"]
    if ids.null_count == t.num_rows:
        return t
    g = t.group_by(["section", "trade_id"]).aggregate([("trade_id", "count")])
    g = g.filter(pc.and_(pc.greater(g["trade_id_count"], 1), pc.is_valid(g["trade_id"])))
    if not g.num_rows:
        return t
    dup_keys = set(zip(g["section"].to_pylist(), g["trade_id"].to_pylist()))
    cand = np.nonzero(pc.fill_null(pc.is_in(ids, value_set=g["trade_id"]), False).to_numpy(zero_copy_only=False))[0]
    rows = t.take(pa.array(cand, pa.int64())).to_pylist()
    groups: dict[tuple, list[tuple[int, dict]]] = defaultdict(list)
    for i, r in zip(cand.tolist(), rows):
        if (r["section"], r["trade_id"]) in dup_keys:
            groups[(r["section"], r["trade_id"])].append((i, r))
    drop, dropped, unresolved = [], [], []
    for key, members in groups.items():
        rest = {tuple((k, v) for k, v in r.items() if k != "contract") for _, r in members}
        alive = [(i, r) for i, r in members if not _expired(r["contract"], r["dat_time"].date())]
        if len(rest) == 1 and len(alive) == 1:
            keep = alive[0][1]["contract"]
            for i, r in members:
                if i != alive[0][0]:
                    drop.append(i)
                    dropped.append([key[0], key[1], r["contract"], keep])
        else:
            unresolved.append([key[0], key[1], sorted(r["contract"] or "" for _, r in members)])
    info["code_collisions"] = {"dropped_rows": len(drop), "unresolved_ids": len(unresolved),
                               "dropped": dropped[:200], "unresolved": unresolved[:50]}
    if not drop:
        return t
    mask = np.ones(t.num_rows, dtype=bool)
    mask[drop] = False
    return t.filter(pa.array(mask))


def parse_trades(src: Source, path: Path) -> Parsed:
    ps = Parsed(src)
    info = ps.info
    tables: dict[str, pa.Table] = {}
    with zipfile.ZipFile(path) as z:
        members = z.infolist()
        info["members"] = [m.filename for m in members]
        info["member_mtime"] = max(dt.datetime(*m.date_time) for m in members).isoformat()
        for m in members:
            data = z.read(m)
            name = m.filename
            if XLS_MEMBER_RE.match(name) and src.kind == "ft":
                wb, warn = _open_xls(data)
                if warn:
                    info["xlrd_warnings"] = warn[:500]
                info["format"] = "xls"
                for t in _trades_xls(wb, src.date, info):
                    sec = t["section"][0].as_py() if t.num_rows else None
                    if sec in tables:
                        raise FormatError(f"two members hold {sec} trades: {info['members']}")
                    if sec:
                        tables[sec] = t
                continue
            mm = CSV_MEMBER_RE.match(name)
            if not mm:
                raise FormatError(f"unexpected member {name!r}")
            if mm.group(1) != src.date.strftime("%y%m%d"):
                info.setdefault("member_date_mismatch", []).append(name)
            suffix = mm.group(2).lower()
            if (src.kind == "ft") != (suffix in ("ft", "ot")):
                raise FormatError(f"member {name!r} does not belong to kind {src.kind}")
            section = "futures" if suffix in ("ft", "fe") else "options"
            if section in tables:          # never let a second member of a section overwrite the first
                raise FormatError(f"two members hold {section} trades: {info['members']}")
            info["format"] = "csv"
            tables[section] = _trades_csv(data, section, src.date, info)
    parts = [tables[s] for s in ("futures", "options") if s in tables]
    ps.table = resolve_code_collisions(pa.concat_tables(parts), info) if parts else TRADES_SCHEMA.empty_table()
    return ps


def trades_checks(t: pa.Table) -> dict:
    out = {}
    for sec in ("futures", "options"):
        s = t.filter(pc.equal(t["section"], sec))
        if not s.num_rows:
            continue
        ids = s["trade_id"]
        nn = s.num_rows - ids.null_count
        distinct = pc.count_distinct(ids).as_py() if nn else 0
        mm = pc.min_max(s["dat_time"]).as_py()
        im = pc.min_max(ids).as_py()
        out[sec] = {"rows": s.num_rows, "amount": pc.sum(s["amount"]).as_py(), "null_ids": ids.null_count,
                    "dup_ids": nn - distinct, "id_min": im["min"], "id_max": im["max"],
                    "t_min": mm["min"].isoformat(sep=" "), "t_max": mm["max"].isoformat(sep=" "),
                    "contracts": pc.count_distinct(s["contract"]).as_py(),
                    "null_contract": s["contract"].null_count,
                    "zero_price": pc.sum(pc.equal(s["price"], 0)).as_py() or 0,
                    "nosystem": pc.sum(s["nosystem"]).as_py() or 0}
    return out


# ── daily results (f, fe, fm) ───────────────────────────────────────────────────────────────────────────────────────
def _summary_sheet(sh, section: str, d: dt.date, datemode: int, info: dict) -> pa.Table:
    hdr, types, values = _sheet_cells(sh)
    unknown = [h for h in hdr if h not in SUMMARY_TYPES or h in ("section", "trade_date")]
    # unnamed columns that hold nothing are dropped; named-but-unknown columns are an error
    for h in list(unknown):
        if h.startswith("unnamed_"):
            i = hdr.index(h)
            if all(t in (EMPTY, BLANK) or (t == TEXT and not v.strip()) for t, v in zip(types[i], values[i])):
                del hdr[i], types[i], values[i]
                unknown.remove(h)
    if unknown:
        raise FormatError(f"sheet {sh.name}: unknown columns {unknown}")
    n = sh.nrows - 1
    issues: Counter = Counter()
    # rows that lost their 'name' cell (fe 2015-12-22 options, 50 rows): everything from 'name' on sits one
    # column to the left -- 'ticker' holds the delivery date. Shift them back.
    if n and "ticker" in hdr and "moment" in hdr and hdr[1] == "name":
        it, im = hdr.index("ticker"), hdr.index("moment")
        for r in range(n):
            if types[it][r] == DATE and types[im][r] in (EMPTY, BLANK):
                if types[-1][r] not in (EMPTY, BLANK):
                    raise FormatError(f"sheet {sh.name} row {r + 2}: shifted row with a full last cell")
                for c in range(len(hdr) - 1, 1, -1):
                    types[c][r], values[c][r] = types[c - 1][r], values[c - 1][r]
                types[1][r], values[1][r] = EMPTY, ""
                issues["repaired_shifted_rows"] += 1
    # drop rows with no data at all
    keep = np.zeros(n, dtype=bool)
    for ts, vs in zip(types, values):
        ta = np.asarray(ts, dtype=np.int8)
        keep |= (ta == NUMBER) | (ta == DATE) | (ta == BOOLEAN) | (ta == ERROR)
        for r in np.nonzero((ta == TEXT) & ~keep)[0]:
            if str(vs[r]).strip():
                keep[r] = True
    if not keep.all():
        issues["empty_rows_dropped"] += int((~keep).sum())
        idx = np.nonzero(keep)[0]
        types = [[ts[i] for i in idx] for ts in types]
        values = [[vs[i] for i in idx] for vs in values]
        n = len(idx)
    cols = {h: _convert(h, SUMMARY_TYPES[h], types[i], values[i], datemode, issues) for i, h in enumerate(hdr)}
    arrays = []
    for f in SUMMARY_SCHEMA:
        if f.name == "section":
            arrays.append(_const(section, _S, n))
        elif f.name == "trade_date":
            arrays.append(_const(d, _D, n))
        else:
            arrays.append(cols.get(f.name, pa.nulls(n, f.type)))
    t = pa.table(arrays, schema=SUMMARY_SCHEMA)
    # a row repeated verbatim carries nothing (FE 2010-06-09: the 'F' totals row twice) -- keep the first copy
    seen: set = set()
    keep_idx = []
    for i, row in enumerate(zip(*[c.to_pylist() for c in t.columns])):
        if row not in seen:
            seen.add(row)
            keep_idx.append(i)
    if len(keep_idx) < t.num_rows:
        issues["duplicate_rows_dropped"] += t.num_rows - len(keep_idx)
        t = t.take(pa.array(keep_idx, pa.int64()))
    for k, v in issues.items():
        info.setdefault("issues", {})[f"{sh.name}:{k}"] = v
    return t


def parse_summary(src: Source, path: Path) -> Parsed:
    ps = Parsed(src)
    info = ps.info
    with zipfile.ZipFile(path) as z:
        members = z.infolist()
        info["members"] = [m.filename for m in members]
        info["member_mtime"] = max(dt.datetime(*m.date_time) for m in members).isoformat()
        if len(members) != 1 or not XLS_MEMBER_RE.match(members[0].filename):
            raise FormatError(f"unexpected members {info['members']}")
        wb, warn = _open_xls(z.read(members[0]))
    if warn:
        info["xlrd_warnings"] = warn[:500]
    tables = []
    seen: dict[str, object] = {}
    for sh in wb.sheets():
        base = re.sub(r"\s*\(\d+\)$", "", sh.name)
        if base in IGNORED_SHEETS:
            if base == "announcement":
                info.setdefault("ignored_sheets", []).append(sh.name)
            continue
        section = SHEETS.get(base)
        if section is None or sh.name.endswith("_trades"):
            raise FormatError(f"unexpected sheet {sh.name!r}")
        cells = [sh.row_values(r) for r in range(sh.nrows)]
        if base != sh.name:          # 'futures (2)': must repeat the sheet it copies (FE 2014-03-27)
            if seen.get(base) != cells:
                raise FormatError(f"sheet {sh.name!r} differs from {base!r}")
            info.setdefault("duplicate_sheets", []).append(sh.name)
            continue
        if base in seen:
            raise FormatError(f"sheet {base!r} twice")
        seen[base] = cells
        tables.append(_summary_sheet(sh, section, src.date, wb.datemode, info))
    ps.table = pa.concat_tables(tables) if tables else SUMMARY_SCHEMA.empty_table()
    return ps


def summary_checks(t: pa.Table) -> dict:
    out = {}
    for sec in ("summary", "futures", "options"):
        s = t.filter(pc.equal(t["section"], sec))
        if not s.num_rows:
            continue
        mm = pc.min_max(s["moment"]).as_py()
        out[sec] = {"rows": s.num_rows, "trades_num": pc.sum(s["trades_num"]).as_py() or 0,
                    "volume": pc.sum(s["volume"]).as_py() or 0,
                    "moment_min": mm["min"].isoformat(sep=" ") if mm["min"] else None,
                    "moment_max": mm["max"].isoformat(sep=" ") if mm["max"] else None}
        if sec != "summary":
            key = s["ticker"]
            out[sec]["dup_tickers"] = (s.num_rows - key.null_count) - pc.count_distinct(key).as_py()
    return out


def _content_dates(ps: Parsed) -> set[dt.date]:
    t = ps.table
    col = "dat_time" if ps.src.kind in TRADE_KINDS else "moment"
    vals = pc.unique(pc.cast(pc.drop_null(t[col]), pa.date32())).to_pylist()
    return set(vals)


def _date_problem(ps: Parsed) -> str:
    """'' when the content matches the trading day of the file name, else the reason (-> role 'misdated')."""
    d, kind = ps.src.date, ps.src.kind
    days = _content_dates(ps)
    if not days:
        return "" if kind not in ("f", "fm") else "no moment"
    lo, hi = min(days), max(days)
    if kind in ("f", "fm"):
        return "" if days == {d} else f"moment dates {sorted(x.isoformat() for x in days)} != {d}"
    if kind == "fe":             # evening session before the trading day
        return "" if (d - dt.timedelta(days=15)) <= lo and hi < d else f"moment {lo}..{hi} not before {d}"
    if kind == "te":
        return "" if (d - dt.timedelta(days=15)) <= lo and hi < d else f"trades {lo}..{hi} not before {d}"
    # ft: evening session of the previous trading day + the day itself
    return "" if (d - dt.timedelta(days=15)) <= lo and hi == d else f"trades {lo}..{hi} do not end on {d}"


# ── one trading day of one kind ─────────────────────────────────────────────────────────────────────────────────────
def _rowset(t: pa.Table) -> Counter:
    return Counter(zip(*[c.to_pylist() for c in t.columns]))


def convert_day(job: dict) -> dict:
    """Parse every source of (kind, day), pick the primary version, write it (+ distinct alternates).
    Runs in a worker process; returns a JSON-able report and never raises."""
    t0 = time.monotonic()
    kind, d = job["kind"], dt.date.fromisoformat(job["date"])
    p = Paths(Path(job["root"]))
    src_root = Path(job["src"])
    rep = {"kind": kind, "date": d.isoformat(), "status": "", "rows": 0, "sources": [], "error": ""}
    parsed: list[Parsed] = []
    try:
        for rel, hour in job["sources"]:
            s = Source(rel, kind, d, hour)
            try:
                ps = (parse_trades if kind in TRADE_KINDS else parse_summary)(s, src_root / rel)
            except Exception as e:     # a broken source file: report it, keep the others
                ps = Parsed(s, role="error", note=f"{type(e).__name__}: {e}")
                if not isinstance(e, FormatError):
                    ps.note += "\n" + traceback.format_exc(limit=4)
            ps.info["size"] = (src_root / rel).stat().st_size
            parsed.append(ps)
        # roles
        for ps in parsed:
            if ps.role:
                continue
            if ps.rows == 0:
                ps.role = "empty"
            elif (why := _date_problem(ps)):
                ps.role, ps.note = "misdated", why
        cands = [ps for ps in parsed if not ps.role]
        cands.sort(key=lambda ps: (ps.moment_max() or dt.datetime.min, ps.nonnull(),
                                   ps.info.get("member_mtime", ""), ps.src.folder_year == d.year), reverse=True)
        primary = cands[0] if cands else None
        if primary:
            primary.role = "primary"
            prim_rows = None
            for ps in cands[1:]:
                a, b = primary.table, ps.table
                if a.num_rows == b.num_rows and a.sort_by([(c, "ascending") for c in a.column_names]).equals(
                        b.sort_by([(c, "ascending") for c in b.column_names])):
                    ps.role = "duplicate"
                    continue
                prim_rows = prim_rows or _rowset(a)
                other = _rowset(b)
                if all(prim_rows[k] >= v for k, v in other.items()):
                    ps.role, ps.note = "subset", f"{b.num_rows} of {a.num_rows} rows"
                else:
                    ps.role = "alt"
        check = trades_checks if kind in TRADE_KINDS else summary_checks
        checks = check(primary.table) if primary else {}

        def meta_of(ps: Parsed) -> dict:
            return {"rel": ps.src.rel, "role": ps.role, "rows": ps.rows, "note": ps.note, **ps.info}

        if not job.get("dry_run"):
            for ps in parsed:                 # alternates first: the primary file marks the day as done
                if ps.role == "alt":
                    path = alt_path(p, kind, d, ps.src.stem)
                    ps.info["output"] = path.relative_to(p.lake).as_posix()
                    write_parquet(path, ps.table, {"dataset": DATASET, "key": f"{kind}_alt/{d}/{ps.src.stem}",
                                                   "kind": f"{kind}_alt", "trade_date": d.isoformat(),
                                                   "parser": PARSER_VERSION, "src": [ps.src.rel],
                                                   "sources": [meta_of(ps)], "checks": check(ps.table)})
            if primary:
                path = out_path(p, kind, d)
                primary.info["output"] = path.relative_to(p.lake).as_posix()
                write_parquet(path, primary.table, {"dataset": DATASET, "key": f"{kind}/{d}", "kind": kind,
                                                    "trade_date": d.isoformat(), "parser": PARSER_VERSION,
                                                    "src": [ps.src.rel for ps in parsed],
                                                    "sources": [meta_of(ps) for ps in parsed], "checks": checks})
        rep["sources"] = [meta_of(ps) for ps in parsed]
        rep["checks"] = checks
        rep["rows"] = primary.rows if primary else 0
        rep["status"] = "written" if primary else ("error" if any(ps.role == "error" for ps in parsed)
                                                   else "no_data")
        if any(ps.role == "error" for ps in parsed):
            rep["error"] = "; ".join(f"{ps.src.rel}: {ps.note}" for ps in parsed if ps.role == "error")[:4000]
    except Exception as e:
        rep["status"] = "error"
        rep["error"] = f"{type(e).__name__}: {e}\n{traceback.format_exc(limit=6)}"
    rep["seconds"] = round(time.monotonic() - t0, 2)
    return rep


# ── manifest + reconciliation ───────────────────────────────────────────────────────────────────────────────────────
MANIFEST_SCHEMA = pa.schema([("kind", _S), ("trade_date", _D), ("source", _S), ("role", _S), ("rows", _I),
                             ("size", _I), ("members", _S), ("member_mtime", _S), ("format", _S), ("note", _S),
                             ("issues", _S), ("status", _S), ("checks", _S), ("parser", pa.int32())])


def _manifest_rows(kind: str, date: str, sources: list[dict], status: str, checks: dict | None = None,
                   parser: int | None = PARSER_VERSION) -> list[dict]:
    out = []
    for s in sources:
        extra = {k: v for k, v in s.items() if k not in ("rel", "role", "rows", "note", "size", "members",
                                                          "member_mtime", "format", "output")}
        out.append({"kind": kind, "trade_date": dt.date.fromisoformat(date), "source": s["rel"], "role": s["role"],
                    "rows": s.get("rows", 0), "size": s.get("size"), "members": ",".join(s.get("members", [])),
                    "member_mtime": s.get("member_mtime"), "format": s.get("format"), "note": s.get("note", ""),
                    "issues": json.dumps(extra, ensure_ascii=False, default=str) if extra else None,
                    "status": status,
                    "checks": json.dumps(checks, default=str) if checks and s["role"] == "primary" else None,
                    "parser": parser})
    return out


def known_no_data(p: Paths) -> dict[tuple[str, dt.date], frozenset]:
    """Days whose sources hold nothing to write (empty zips, a misdated copy), as recorded in _qa/sources.parquet by
    this parser version: (kind, day) -> {(source, size)}. No lake file marks them (no empty files), so without this
    every run would re-open them; a changed or added source zip (other size / name) makes the day due again."""
    path = qa_dir(p) / "sources.parquet"
    if not path.exists():
        return {}
    try:
        rows = pq.read_table(path).to_pylist()
    except Exception:
        return {}
    days: dict[tuple, list] = defaultdict(list)
    for r in rows:
        days[(r["kind"], r["trade_date"])].append(r)
    return {k: frozenset((r["source"], r["size"]) for r in rs) for k, rs in days.items()
            if all(r.get("status") == "no_data" and (r.get("parser") or 0) >= PARSER_VERSION for r in rs)}


def _signature(src: Path, sources: list[Source]) -> frozenset:
    return frozenset((s.rel, (src / s.rel).stat().st_size) for s in sources)


def update_manifest(p: Paths, reports: list[dict], existing: dict[tuple[str, dt.date], int]) -> Path:
    """_qa/sources.parquet: one row per source zip. Rows of the days processed now are replaced; days skipped
    because their output exists ({(kind, day): parser version of the file}) are filled from that file's metadata
    when the manifest does not know them or knows another parser version (a run killed before this step)."""
    path = qa_dir(p) / "sources.parquet"
    try:
        old = pq.read_table(path).to_pylist() if path.exists() else []
    except Exception:                           # unreadable manifest: rebuilt from the reports and the lake files
        old = []
    if old and "checks" not in old[0]:          # manifest of an older parser version
        old = []
    new = []
    for r in reports:
        new += _manifest_rows(r["kind"], r["date"], r["sources"], r["status"], r.get("checks"))
    known = defaultdict(set)
    for r in old:
        known[(r["kind"], r["trade_date"])].add(r.get("parser"))
    for (kind, d), parser in existing.items():
        if known.get((kind, d)) != {parser}:
            meta = read_meta(out_path(p, kind, d))
            new += _manifest_rows(kind, d.isoformat(), meta.get("sources", []), "written", meta.get("checks"),
                                  meta.get("parser"))
    done = {(r["kind"], r["trade_date"]) for r in new}
    rows = [r for r in old if (r["kind"], r["trade_date"]) not in done] + new
    rows.sort(key=lambda r: (KINDS.index(r["kind"]), r["trade_date"], r["source"]))
    write_parquet(path, pa.Table.from_pylist(rows, schema=MANIFEST_SCHEMA), {"dataset": DATASET, "key": "_qa/sources"})
    return path


def _qa_con(threads: int = 4):
    import duckdb
    con = duckdb.connect()
    con.execute(f"SET threads = {max(1, threads)}")
    con.execute("SET memory_limit = '4GB'")
    con.execute("SET preserve_insertion_order = false")
    return con


def _arrow(rel) -> pa.Table:
    """DuckDB result -> Arrow table (to_arrow_table in DuckDB >= 1.4, fetch_arrow_table before)."""
    f = getattr(rel, "to_arrow_table", None) or rel.fetch_arrow_table
    return f()


OVERLAP_SCHEMA = pa.schema([("kind", _S), ("section", _S), ("trade_date", _D), ("dup_of", _D), ("trade_id", _I),
                            ("dat_time", _TS), ("amount", _I)])
TE_ONLY_SCHEMA = pa.schema([("section", _S), ("trade_date", _D), ("trade_id", _I), ("dat_time", _TS),
                            ("amount", _I)])
TE_ONLY_WINDOW = (dt.timedelta(days=10), dt.timedelta(days=3))   # ft files searched around the day of a te file


def find_te_only(con, p: Paths) -> pa.Table:
    """Evening trades present in a te file but in no ft file (same section and trade_id). te is normally the evening
    part of the ft file of the same day; days where the two agree (count, first and last trade_id) are skipped,
    the rest are anti-joined against the ft files of the neighbouring days. Known cases: the 2008-12-02 evening
    (ft081203 holds 1 264 of its 62 727 trades) and the 2016-11-29 evening (FT161130.zip is empty)."""
    tdir, fdir = p.lake / DATASET / "kind=te", p.lake / DATASET / "kind=ft"
    te_files = {dt.date.fromisoformat(f.stem): f for f in tdir.glob("year=*/*.parquet")}
    ft_files = {dt.date.fromisoformat(f.stem): f for f in fdir.glob("year=*/*.parquet")}
    if not te_files:
        return TE_ONLY_SCHEMA.empty_table()
    stats = """SELECT trade_date, section, count(*) AS n, min(trade_id) AS lo, max(trade_id) AS hi
               FROM read_parquet('{g}', hive_partitioning=false) {w} GROUP BY ALL"""
    te = {(d, s): v for d, s, *v in con.execute(stats.format(g=(tdir / "*/*.parquet").as_posix(), w="")).fetchall()}
    ev = {}
    if ft_files:
        w = f"WHERE trade_date >= DATE '{min(te_files)}' AND dat_time < trade_date"
        ev = {(d, s): v for d, s, *v in con.execute(stats.format(g=(fdir / "*/*.parquet").as_posix(), w=w)).fetchall()}
    todo: dict[dt.date, list[str]] = defaultdict(list)
    for (d, s), v in te.items():
        if ev.get((d, s)) != v:
            todo[d].append(s)
    parts = []
    before, after = TE_ONLY_WINDOW
    for d, secs in sorted(todo.items()):
        near = [f.as_posix() for x, f in ft_files.items() if d - before <= x <= d + after]
        sec_list = ", ".join(f"'{s}'" for s in secs)
        base = f"""SELECT section, trade_date, trade_id, dat_time, amount FROM read_parquet('{te_files[d].as_posix()}')
                   WHERE section IN ({sec_list})"""
        if near:
            files = ", ".join(f"'{f}'" for f in near)
            q = f"""SELECT * FROM ({base}) te ANTI JOIN
                        (SELECT section, trade_id FROM read_parquet([{files}], hive_partitioning=false)
                         WHERE section IN ({sec_list})) ft USING (section, trade_id)"""
        else:
            q = base
        t = _arrow(con.execute(q))
        if t.num_rows:
            parts.append(t.cast(TE_ONLY_SCHEMA))
    return pa.concat_tables(parts) if parts else TE_ONLY_SCHEMA.empty_table()


def find_overlaps(con, p: Paths, kind: str) -> pa.Table:
    """Trades present in two consecutive files of one kind (same section and trade_id). Only file pairs whose
    trade_id ranges intersect are joined, so this stays cheap. Known case: the evening session 2006-10-31
    18:00-18:45 is both in the last XLS day (ft061031, old calendar-day files) and in the first CSV day
    (ft061101, files cut at the trading-day boundary)."""
    base = p.lake / DATASET / f"kind={kind}"
    files = {dt.date.fromisoformat(f.stem): f for f in base.glob("year=*/*.parquet")}
    if len(files) < 2:
        return OVERLAP_SCHEMA.empty_table()
    glob = (base / "*" / "*.parquet").as_posix()
    rng = con.execute(f"""SELECT trade_date, section, min(trade_id) AS lo, max(trade_id) AS hi
                          FROM read_parquet('{glob}', hive_partitioning=false)
                          WHERE trade_id IS NOT NULL GROUP BY ALL ORDER BY section, trade_date""").fetchall()
    parts = []
    prev: dict[str, tuple] = {}
    for d, sec, lo, hi in rng:
        if sec in prev:
            pd_, plo, phi = prev[sec]
            if lo <= phi and plo <= hi:
                a, b = files[d].as_posix(), files[pd_].as_posix()
                t = _arrow(con.execute(f"""SELECT '{kind}' AS kind, section, trade_date, DATE '{pd_}' AS dup_of,
                                                  trade_id, dat_time, amount
                                           FROM read_parquet('{a}') WHERE section = '{sec}' AND trade_id IN
                                               (SELECT trade_id FROM read_parquet('{b}') WHERE section = '{sec}')
                                           """))
                if t.num_rows:
                    parts.append(t.cast(OVERLAP_SCHEMA))
        prev[sec] = (d, lo, hi)
    return pa.concat_tables(parts) if parts else OVERLAP_SCHEMA.empty_table()


def run_qa(p: Paths, threads: int = 4) -> dict:
    """Reconcile every trades day with the daily results of the same session (ft~f, te~fe).

    Per trading day and section: trade count and sum of amount of the trades file vs the forts_summary row
    (trades_num, volume) of the results file, and per contract vs the futures / options sheets. The 'window' column
    says which set of trades reproduces the exchange count exactly:
      file      the trades file of the day;
      calendar  (ft~f) all trades whose time falls on that date, duplicates between files removed -- in 2006-11 ..
                2007-02 the CSV trades files start with the previous evening while the results counted calendar days;
      file+te   (ft~f) the trades file plus the te trades missing from every ft file (_qa/te_only.parquet);
      none      no exact match -- 'diff' (file) and 'diff_calendar' give the sign and size (docs §5).
    Also writes the trades duplicated between two consecutive files (_qa/overlaps.parquet) and the te trades that no
    ft file holds (_qa/te_only.parquet). Writes _qa/daily.parquet; returns a summary."""
    con = _qa_con(threads)
    base = (p.lake / DATASET).as_posix()
    parts, summary = [], {}
    ov_all, teo = [], TE_ONLY_SCHEMA.empty_table()
    empty_day = pa.table({"trade_date": pa.array([], _D), "section": pa.array([], _S), "n": pa.array([], _I)})
    for tk, sk in PAIRS:
        tdir, sdir = p.lake / DATASET / f"kind={tk}", p.lake / DATASET / f"kind={sk}"
        if not any(tdir.glob("*/*.parquet")):
            continue
        ov = find_overlaps(con, p, tk)
        ov_all.append(ov)
        con.register("ov", ov)
        teo_day = empty_day
        if tk == "ft":
            teo = find_te_only(con, p)
            con.register("teo", teo)
            teo_day = _arrow(con.execute("SELECT trade_date, section, count(*)::BIGINT AS n FROM teo GROUP BY ALL"))
        con.register("teo_day", teo_day)
        tg = f"{base}/kind={tk}/*/*.parquet"
        con.execute(f"""CREATE OR REPLACE TEMP TABLE tc AS
            SELECT trade_date, section, contract, count(*) AS n, sum(amount)::BIGINT AS v,
                   count(*) FILTER (WHERE nosystem = 1) AS ns
            FROM read_parquet('{tg}', hive_partitioning=false) GROUP BY ALL""")
        con.execute(f"""CREATE OR REPLACE TEMP TABLE cal AS
            WITH raw AS (SELECT dat_time::DATE AS trade_date, section, count(*) AS n, sum(amount)::BIGINT AS v
                         FROM read_parquet('{tg}', hive_partitioning=false) GROUP BY ALL),
                 dup AS (SELECT dat_time::DATE AS trade_date, section, count(*) AS n, sum(amount)::BIGINT AS v
                         FROM ov GROUP BY ALL)
            SELECT raw.trade_date, raw.section, raw.n - coalesce(dup.n, 0) AS n, raw.v - coalesce(dup.v, 0) AS v
            FROM raw LEFT JOIN dup USING (trade_date, section)""")
        n_trade_days = con.execute("SELECT count(DISTINCT trade_date) FROM tc").fetchone()[0]
        if not any(sdir.glob("*/*.parquet")):
            summary[f"{tk}~{sk}"] = {"trade_days": n_trade_days, "reconciled_day_sections": 0,
                                    "overlap_trades": ov.num_rows}
            if tk == "ft":
                summary[f"{tk}~{sk}"]["te_only_trades"] = teo.num_rows
            continue
        sg = f"{base}/kind={sk}/*/*.parquet"
        q = f"""
        WITH s AS (SELECT trade_date, section, ticker AS contract,
                          sum(trades_num)::BIGINT AS n, sum(volume)::BIGINT AS v
                   FROM read_parquet('{sg}', hive_partitioning=false)
                   WHERE section IN ('futures', 'options') AND coalesce(trades_num, 0) > 0 GROUP BY ALL),
             days AS (SELECT DISTINCT trade_date FROM tc INTERSECT SELECT DISTINCT trade_date FROM s),
             c AS (SELECT coalesce(tc.trade_date, s.trade_date) AS trade_date,
                          coalesce(tc.section, s.section) AS section,
                          coalesce(tc.n, 0) AS tn, coalesce(s.n, 0) AS sn, coalesce(tc.v, 0) AS tv,
                          coalesce(s.v, 0) AS sv, coalesce(tc.ns, 0) AS tns
                   FROM tc FULL JOIN s USING (trade_date, section, contract)),
             cc AS (SELECT trade_date, section, sum(tn)::BIGINT AS trades_rows, sum(tv)::BIGINT AS trades_amount,
                           sum(sn)::BIGINT AS contracts_trades_num, sum(sv)::BIGINT AS contracts_volume,
                           count(*) FILTER (WHERE tn > 0) AS contracts_traded,
                           count(*) FILTER (WHERE tn <> sn) AS contracts_count_mismatch,
                           count(*) FILTER (WHERE tv <> sv) AS contracts_volume_mismatch,
                           sum(tns)::BIGINT AS nosystem_rows
                    FROM c WHERE trade_date IN (SELECT trade_date FROM days) GROUP BY ALL),
             tot AS (SELECT trade_date, CASE forts_id WHEN 'F' THEN 'futures' WHEN 'O' THEN 'options' END AS section,
                            sum(trades_num)::BIGINT AS summary_trades_num, sum(volume)::BIGINT AS summary_volume
                     FROM read_parquet('{sg}', hive_partitioning=false)
                     WHERE section = 'summary' AND forts_id IN ('F', 'O') GROUP BY ALL)
        SELECT '{tk}~{sk}' AS pair, cc.*, tot.summary_trades_num, tot.summary_volume,
               coalesce(tot.summary_trades_num, cc.contracts_trades_num) AS ref_trades_num,
               coalesce(tot.summary_volume, cc.contracts_volume) AS ref_volume,
               cal.n AS calendar_rows, cal.v AS calendar_amount, coalesce(teo_day.n, 0)::BIGINT AS te_only_rows
        FROM cc LEFT JOIN tot USING (trade_date, section) LEFT JOIN cal USING (trade_date, section)
                LEFT JOIN teo_day USING (trade_date, section)
        ORDER BY trade_date, section"""
        t = _arrow(con.execute(q))
        ref = pc.cast(t["ref_trades_num"], _I)
        f_ok = pc.fill_null(pc.equal(t["trades_rows"], ref), False)
        if tk == "ft":
            c_ok = pc.fill_null(pc.equal(t["calendar_rows"], ref), False)
            t_ok = pc.fill_null(pc.and_(pc.greater(t["te_only_rows"], 0),
                                        pc.equal(pc.add(t["trades_rows"], t["te_only_rows"]), ref)), False)
        else:
            c_ok = t_ok = pa.array([False] * t.num_rows)
        window = pc.if_else(f_ok, "file", pc.if_else(c_ok, "calendar", pc.if_else(t_ok, "file+te", "none")))
        t = t.append_column("count_match", f_ok)
        t = t.append_column("volume_match", pc.fill_null(pc.equal(t["trades_amount"], t["ref_volume"]), False))
        t = t.append_column("window", window)
        t = t.append_column("diff", pc.subtract(pc.cast(t["trades_rows"], _I), ref))
        t = t.append_column("diff_calendar", pc.subtract(pc.cast(t["calendar_rows"], _I), ref))
        parts.append(t)
        con.register("qa", t)
        by_year: dict[int, dict] = defaultdict(dict)
        for y, w, n in con.execute("""SELECT year(trade_date), "window", count(*) FROM qa GROUP BY ALL
                                      ORDER BY 1, 2""").fetchall():
            by_year[int(y)][w] = n
        bad = con.execute("""SELECT trade_date, section, trades_rows, calendar_rows, ref_trades_num, diff FROM qa
                             WHERE "window" = 'none' ORDER BY abs(diff) DESC LIMIT 15""").fetchall()
        wc = Counter(window.to_pylist())
        none_diff = pc.filter(t["diff"], pc.equal(window, "none"))
        summary[f"{tk}~{sk}"] = {
            "trade_days": n_trade_days, "reconciled_day_sections": t.num_rows, "match_file": wc["file"],
            "match_calendar": wc["calendar"], "match_file_te": wc["file+te"], "no_match": wc["none"],
            "no_match_trades_short": int(pc.sum(pc.less(none_diff, 0)).as_py() or 0) if len(none_diff) else 0,
            "no_match_trades_extra": int(pc.sum(pc.greater(none_diff, 0)).as_py() or 0) if len(none_diff) else 0,
            "volume_match": pc.sum(t["volume_match"]).as_py() or 0,
            "all_contracts_match": pc.sum(pc.equal(t["contracts_count_mismatch"], 0)).as_py() or 0,
            "abs_diff_no_match": int(pc.sum(pc.abs(none_diff)).as_py() or 0) if len(none_diff) else 0,
            "overlap_trades": ov.num_rows,
            "by_year": dict(by_year),
            "worst_no_match": [(r[0].isoformat(), *r[1:]) for r in bad]}
        if tk == "ft":
            summary[f"{tk}~{sk}"]["te_only_trades"] = teo.num_rows
    # no empty files: a QA table without rows removes its old file
    ovt = pa.concat_tables(ov_all) if ov_all else OVERLAP_SCHEMA.empty_table()
    write_parquet(qa_dir(p) / "overlaps.parquet", ovt, {"dataset": DATASET, "key": "_qa/overlaps"}, skip_empty=True)
    write_parquet(qa_dir(p) / "te_only.parquet", teo, {"dataset": DATASET, "key": "_qa/te_only"}, skip_empty=True)
    tbl = pa.concat_tables(parts, promote_options="permissive") if parts else pa.table({})
    write_parquet(qa_dir(p) / "daily.parquet", tbl, {"dataset": DATASET, "key": "_qa/daily"}, skip_empty=True)
    return summary


# ── command line ────────────────────────────────────────────────────────────────────────────────────────────────────
def _years(s: str | None) -> set[int] | None:
    if not s:
        return None
    out = set()
    for part in s.split(","):
        a, _, b = part.strip().partition("-")
        out |= set(range(int(a), int(b or a) + 1))
    return out


def _dates(s: str | None) -> set[dt.date] | None:
    if not s:
        return None
    out = set()
    for part in s.split(","):
        a, _, b = part.strip().partition("..")
        lo, hi = dt.date.fromisoformat(a), dt.date.fromisoformat(b or a)
        out |= {lo + dt.timedelta(days=i) for i in range((hi - lo).days + 1)}
    return out


def select(groups: dict, kinds, years, dates) -> list[tuple[str, dt.date]]:
    keys = [k for k in groups if k[0] in kinds and (not years or k[1].year in years) and (not dates or k[1] in dates)]
    # heavy trades days first (newest first), then the XLS results
    return sorted(keys, key=lambda k: (KINDS.index(k[0]), -k[1].toordinal()))


def _file_parser(path: Path) -> int | None:
    """Parser version that wrote the primary file of a day (0 = unreadable / truncated, None = no file)."""
    if not path.exists():
        return None
    try:
        return int(read_meta(path).get("parser", 0))
    except Exception:
        return 0


def lower_priority() -> None:
    """Run below normal CPU priority so the converter never competes with the live collectors / trading
    processes on this machine (Windows: BELOW_NORMAL_PRIORITY_CLASS, inherited by the worker processes)."""
    try:
        if sys.platform == "win32":
            import ctypes
            k32 = ctypes.windll.kernel32
            k32.SetPriorityClass(k32.GetCurrentProcess(), 0x00004000)
        else:
            import os
            os.nice(10)
    except Exception:          # best effort
        pass


class RunLock:
    """One converter per data root. _qa/sources.parquet is read, merged and rewritten at the end of a run, so two
    concurrent runs would lose each other's rows. An OS file lock (released by the OS when the process dies, so a
    killed run never leaves a stale lock) on <root>/logs/forts_archive.lock; a second run exits at once."""

    def __init__(self, p: Paths):
        self.path = p.logs / "forts_archive.lock"
        self.f = None

    def __enter__(self) -> "RunLock":
        self.path.parent.mkdir(parents=True, exist_ok=True)
        f = open(self.path, "a+b")
        try:
            if sys.platform == "win32":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            raise SystemExit(f"forts_archive: another run holds {self.path} -- wait for it to finish") from None
        self.f = f
        return self

    def __exit__(self, *exc) -> None:
        if self.f is not None:
            try:
                if sys.platform == "win32":
                    import msvcrt
                    self.f.seek(0)
                    msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
            self.f.close()
            self.f = None


def _worker_init(low_priority: bool) -> None:
    """One parser process = one core: Arrow's own thread pool is capped at 1 so --workers N uses ~N cores."""
    pa.set_cpu_count(1)
    if low_priority:
        lower_priority()


def _clean_stale_tmp(p: Paths, age_s: float = 600) -> int:
    """Remove *.parquet.tmp<pid> files left by a killed run (a day is written in seconds, so older ones are dead)."""
    n = 0
    now = time.time()
    for f in (p.lake / DATASET).glob("**/*.parquet.tmp*"):
        try:
            if now - f.stat().st_mtime > age_s:
                f.unlink()
                n += 1
        except OSError:
            pass
    return n


def run(src: Path, root: str | Path, kinds=KINDS, years=None, dates=None, workers: int = 4, force: bool = False,
        dry_run: bool = False, qa: bool = True, low_priority: bool = True) -> dict:
    p = get_paths(root)
    if low_priority:
        lower_priority()
    with (contextlib.nullcontext() if dry_run else RunLock(p)):
        return _run(p, src, kinds, years, dates, workers, force, dry_run, qa, low_priority)


def _run(p: Paths, src: Path, kinds, years, dates, workers: int, force: bool, dry_run: bool, qa: bool,
         low_priority: bool) -> dict:
    if not dry_run and (n := _clean_stale_tmp(p)):
        log.info("removed %d stale temporary files of an interrupted run", n)
    groups, unknown = scan(src)
    if unknown:
        log.warning("unrecognized source files (ignored): %s", unknown[:20])
    keys = select(groups, kinds, years, dates)
    todo, empty = [], []
    existing: dict[tuple[str, dt.date], int] = {}
    no_data = known_no_data(p) if not force and not dry_run else {}
    for k in keys:
        if not force and not dry_run and (fp := _file_parser(out_path(p, *k)) or 0) >= PARSER_VERSION:
            existing[k] = fp
            continue
        if k in no_data and no_data[k] == _signature(src, groups[k]):
            empty.append(k)
            continue
        todo.append({"kind": k[0], "date": k[1].isoformat(), "root": str(p.root), "src": str(src),
                     "dry_run": dry_run, "sources": [(s.rel, s.hour) for s in groups[k]]})
    log.info("forts_archive: %d days selected, %d already written, %d known to hold no data, %d to convert "
             "(%d workers%s)", len(keys), len(existing), len(empty), len(todo), workers,
             ", dry run" if dry_run else "")
    reports: list[dict] = []
    stats = Counter()
    t0 = last = time.monotonic()
    if todo:
        # no max_tasks_per_child: with it the pool of CPython 3.12 hung for good once the first workers retired
        with ProcessPoolExecutor(max_workers=workers, initializer=_worker_init, initargs=(low_priority,)) as ex:
            futs = [ex.submit(convert_day, j) for j in todo]
            for fut in as_completed(futs):
                r = fut.result()
                reports.append(r)
                stats[r["status"]] += 1
                stats["rows"] += r["rows"]
                for s in r["sources"]:
                    stats[f"role:{s['role']}"] += 1
                if r["status"] == "error":
                    log.error("%s %s: %s", r["kind"], r["date"], r["error"][:1000])
                for s in r["sources"]:
                    if s["role"] in ("alt", "subset", "duplicate", "misdated", "empty"):
                        log.info("%s %s: %s is %s %s", r["kind"], r["date"], s["rel"], s["role"], s.get("note", ""))
                if time.monotonic() - last > 30:
                    last = time.monotonic()
                    log.info("progress %d/%d days, %s rows, %.0fs", len(reports), len(todo), f"{stats['rows']:,}",
                             last - t0)
    log.info("converted %d days in %.0fs: %s", len(reports), time.monotonic() - t0, dict(stats))
    result = {"selected": len(keys), "existing": len(existing), "known_empty": len(empty), "processed": len(reports),
              "stats": dict(stats),
              "errors": [(r["kind"], r["date"], r["error"][:300]) for r in reports if r["status"] == "error"],
              "reports": reports}
    if not dry_run:
        update_manifest(p, reports, existing)
        if qa:
            t1 = time.monotonic()
            result["qa"] = run_qa(p, threads=workers)
            for pair, s in result["qa"].items():
                log.info("QA %s: %s", pair, json.dumps(s, default=str))
            log.info("QA done in %.0fs", time.monotonic() - t1)
    return result


def plan(src: Path, kinds=KINDS, years=None, dates=None) -> None:
    groups, unknown = scan(src)
    keys = select(groups, kinds, years, dates)
    per = Counter((k[0], k[1].year) for k in keys)
    for kind in kinds:
        ys = sorted(y for (k, y) in per if k == kind)
        if ys:
            print(f"{kind:3} {sum(per[(kind, y)] for y in ys):5d} days  " +
                  " ".join(f"{y}:{per[(kind, y)]}" for y in ys))
    multi = [(k, [s.rel for s in groups[k]]) for k in keys if len(groups[k]) > 1]
    print(f"days with several source files: {len(multi)}")
    for k, rels in multi:
        print(f"  {k[0]} {k[1]}: {rels}")
    if unknown:
        print(f"unrecognized files: {unknown}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m moexdata.forts_archive", description=__doc__.split("\n")[0])
    ap.add_argument("--src", default=DEFAULT_SRC, help="mirror of ftp.moex.com/pub/info/stats/history/F (read-only)")
    ap.add_argument("--root", default=None, help="data root (default MOEX_DATA_ROOT or D:\\moex_data)")
    ap.add_argument("--kinds", default=",".join(KINDS), help="comma list of ft,te,f,fe,fm")
    ap.add_argument("--years", default=None, help="e.g. 2003-2006,2016 (trading-day year)")
    ap.add_argument("--dates", default=None, help="e.g. 2016-06-01,2016-07-01..2016-07-31")
    ap.add_argument("--workers", type=int, default=4, help="parallel parser processes (and DuckDB threads for QA)")
    ap.add_argument("--priority", choices=("low", "normal"), default="low",
                    help="CPU priority of the converter (default low: below normal, yields to other processes)")
    ap.add_argument("--force", action="store_true", help="rewrite days already written")
    ap.add_argument("--dry-run", action="store_true", help="parse and check, write nothing")
    ap.add_argument("--plan", action="store_true", help="only list what the source holds")
    ap.add_argument("--no-qa", action="store_true", help="skip the reconciliation step")
    ap.add_argument("--qa-only", action="store_true", help="only rebuild _qa/{daily,overlaps,te_only}.parquet from the lake")
    a = ap.parse_args(argv)
    kinds = tuple(k.strip().lower() for k in a.kinds.split(",") if k.strip())
    if set(kinds) - set(KINDS):
        ap.error(f"unknown kinds {set(kinds) - set(KINDS)}")
    src = Path(a.src)
    if a.plan:
        plan(src, kinds, _years(a.years), _dates(a.dates))
        return 0
    p = get_paths(a.root)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s", "%Y-%m-%d %H:%M:%S")
    root_log = logging.getLogger()
    root_log.setLevel(logging.INFO)
    for h in (logging.StreamHandler(), logging.FileHandler(p.logs / "forts_archive.log", encoding="utf-8")):
        h.setFormatter(fmt)
        root_log.addHandler(h)
    if a.qa_only:
        if a.priority == "low":
            lower_priority()
        with RunLock(p):
            for pair, s in run_qa(p, threads=a.workers).items():
                log.info("QA %s: %s", pair, json.dumps(s, default=str))
        return 0
    if not src.is_dir():
        ap.error(f"source {src} not found")
    res = run(src, p.root, kinds, _years(a.years), _dates(a.dates), a.workers, a.force, a.dry_run, not a.no_qa,
              a.priority == "low")
    return 1 if res["errors"] else 0


if __name__ == "__main__":
    # re-import under the package name so worker processes (spawn) pickle functions as moexdata.forts_archive.*
    from moexdata.forts_archive import main as _main
    sys.exit(_main())
