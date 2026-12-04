"""DuckDB catalog over the lake: <root>/catalog/moex.duckdb (views + a few derived tables), and quality commands.

    python -m moexdata.catalog --root R build [--roll-days 5] [--threads 4] [--role splits=refdata__splits ...]
    python -m moexdata.catalog --root R info                       objects, roles, inventory of the last build
    python -m moexdata.catalog --root R verify [--checks ...] [--markets ...] [--since D] [--force] [--workers N]
    python -m moexdata.catalog --root R requeue [--apply] [--datasets ticks,candles,history]
    python -m moexdata.catalog --root R query "SELECT ..."

What `build` creates (docs/datasets/catalog.md has the full list, schemas and the reasons):
  * lake views, current and future datasets alike: one VIEW per lake table = read_parquet over the directory globs with
    hive_partitioning and union_by_name, one glob per partition layout (layouts united BY NAME). A dataset directory
    holding several tables gets one view per table, `<dataset>__<table>`:
      - plain sub-directories are tables (lake/refdata/splits/... -> refdata__splits, ref_cards/boards -> ref_cards__boards)
      - hive keys block= / dataset= / kind= / stream= / table= name tables (bondization/block=coupons ->
        bondization__coupons, algopack/market=eq/dataset=tradestats -> algopack__eq__tradestats); the dataset itself
        stays available as the union view (bondization, algopack)
      - a directory with a few files of different schemas splits by file name (refdata/index/engines.parquet ->
        refdata__index__engines)
    A hive key that repeats a column of the files is not parsed from the path (the file's column wins).
    Views are lazy: files written after the build are visible at once; a new dataset / table / layout needs a re-build.
  * macros: msk_to_utc(ts), lake_read(dataset, 'k=v/...'), ticks_day(market, 'YYYY-MM-DD'),
    futures_continuous_candles(interval).
  * views: ticks_ts, candles_ts, bars_from_ticks_ts, bars_unified, history_boards, instrument_master, instruments,
    ticker_links, ticker_identity, shares_daily_main, bonds_daily_main, funds_stitched, split_events, split_factors,
    shares_history_adj, bars_from_ticks_adj, futures_continuous_daily, liquidity_tiers_current, quality_results,
    quality_summary, quality_requeue, calendar_dailytable.
  * tables (snapshots of the lake at build time -- re-run `build` after collection): board_policy, redomiciliations,
    static_tiers, split_events_inferred, trading_calendar, futures_contracts, futures_roll_calendar, liquidity_tiers,
    lake_inventory, catalog_roles, catalog_objects, catalog_info.
Datasets of other modules (splits, changeover, futures series, engine dailytables, security cards, index members) are
found by their columns ("roles"), whatever they are called; `--role name=view` overrides.
Missing inputs never fail the build: dependent objects are skipped and listed in catalog_objects with the reason.
Timestamps: ISS sends naive Moscow time; ts_msk keeps it, ts_utc = msk_to_utc(ts_msk) via ICU 'Europe/Moscow'
(UTC+4 in 2011-03-27 .. 2014-10-26 and in summers before 2011), naive UTC.
The build runs with 4 DuckDB threads (--threads) so the collector lanes keep their CPU.
"""
from __future__ import annotations

import argparse
import bisect
import datetime as dt
import json
import logging
import os
import re
import sys
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import duckdb
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq

from .config import paths as get_paths

log = logging.getLogger("moexdata.catalog")

CATALOG_FILE = "moex.duckdb"
# hive keys with a non-string type; every other key is VARCHAR (secid=, board=, idx=, ... never auto-cast)
HIVE_TYPES = {"year": "BIGINT", "month": "BIGINT", "day": "BIGINT", "interval": "BIGINT", "tradingsession": "BIGINT",
              "date": "DATE"}
TABLE_KEYS = {"block", "dataset", "kind", "stream", "table"}     # hive keys whose values are different tables
MULTI_STEM_MAX = 64            # a table dir with <= this many files of different schemas splits by file name

# ── static reference: boards (ASSET_UNIVERSE §2-§7) ────────────────────────────────────────────────────────────────
# (engine, market, boardid, main, included, currency_dup, priority, role)
_B = []
for i, b in enumerate(["TQBR", "TQNE", "TQNL", "TQBS", "TQLV", "TQDE", "TQPI"]):
    _B.append(("stock", "shares", b, True, True, False, 10 + i, "T+ main board"))
for i, b in enumerate(["EQBR", "EQNL", "EQNE", "EQBS", "EQLV", "EQLI", "EQDE"]):
    _B.append(("stock", "shares", b, True, True, False, 30 + i, "T0 main board (until 2013-08-30)"))
_B += [("stock", "shares", "TQTF", True, True, False, 50, "funds (ETF/BPIF) until 2026-06-19"),
       ("stock", "shares", "TQIF", True, True, False, 51, "funds (PIF) until 2026-06-19")]
for b in ["TQTY", "TQTD", "TQTE", "TQFD", "TQFE", "EQTD"]:
    _B.append(("stock", "shares", b, False, True, True, 90, "fund/ETF in foreign currency: separate series"))
for b in ["SMAL", "SPEQ", "EQDP", "TQDP", "EQCC", "TQBE", "TQLI", "TQPD", "TQPE", "TQPH", "TQPY", "TQTH", "EQTU"]:
    _B.append(("stock", "shares", b, False, False, False, 99, "excluded board (odd lots, delivery, dark pool...)"))
for i, b in enumerate(["TQOB", "TQCB", "TQIR", "TQRD", "EQOB", "EQNB", "EQNO", "EQOS", "EQOV", "EQDB"]):
    _B.append(("stock", "bonds", b, True, True, False, 10 + i, "bond board"))
for b in ["TQOY", "TQOD", "TQOE", "TQUD", "TQIU", "TQIE", "TQIY", "EQUS", "EQEU", "EQEO"]:
    _B.append(("stock", "bonds", b, False, True, True, 90, "bond board settled in foreign currency"))
for b in ["SPOB", "AUCT", "PACT", "PAYT", "AUBB", "TQDB", "TQDU", "TQED", "TQNO", "TQNB", "TQOS", "TQOV", "TQUS",
          "TQTC", "EQTC"]:
    _B.append(("stock", "bonds", b, False, False, False, 99, "excluded board (placement, delivery, block trades)"))
_B += [("state", "bonds", "MAIN", True, True, False, 20, "old state securities sector (1993-2014)"),
       ("currency", "selt", "CETS", True, True, False, 10, "FX system trades"),
       ("currency", "selt", "CURR", True, True, False, 11, "FX 1997-2004, other secids"),
       ("currency", "selt", "CNGD", False, True, False, 50, "negotiated FX trades (raw layer)"),
       ("currency", "selt", "SDBP", False, True, False, 50, "large USD/EUR trades"),
       ("currency", "selt", "WAPS", False, True, False, 50, "weighted average rates"),
       ("currency", "selt", "WAPN", False, True, False, 50, "weighted average rates"),
       ("currency", "selt", "AUCB", False, True, False, 50, "auctions"),
       ("currency", "selt", "SPEC", False, True, False, 50, "special"),
       ("currency", "selt", "LICU", False, False, False, 99, "settlement"),
       ("currency", "selt", "FIXS", False, False, False, 99, "fixing auction, no trades"),
       ("currency", "selt", "FIXN", False, False, False, 99, "fixing auction, no trades"),
       ("futures", "forts", "RFUD", True, True, False, 10, "futures"),
       ("futures", "options", "ROPD", True, True, False, 10, "options")]
for b in ["SNDX", "RTSI", "MMIX", "INAV", "INPF", "AGRO", "SDII"]:
    _B.append(("stock", "index", b, True, True, False, 10, "index board"))
_B.append(("currency", "index", "FIXI", True, True, False, 10, "FX fixings"))
FUND_BOARDS = ["TQTF", "TQIF", "TQTY", "TQTD", "TQTE", "TQFD", "TQFE", "EQTD"]
T0_T_PLUS_OVERLAP = ("2013-03-25", "2013-08-30")

# redomiciliations: new issuer and ISIN, not in changeover (ASSET_UNIVERSE §8.3, research/shares.md §2.2)
REDOMICILIATIONS = [("YNDX", "YDEX", "2024-07-08"), ("FIVE", "X5", "2025-01-09"), ("HHRU", "HEAD", None),
                    ("AGRO", "RAGR", None), ("CIAN", "CNRU", None)]

INDEX_CORE_T1 = ["IMOEX", "IMOEX2", "MOEX10", "MOEXBC", "MOEXBMI", "MRBC", "IMOEXCNY", "RTSI", "MOEXOG", "MOEXEU",
                 "MOEXTL", "MOEXMM", "MOEXFN", "MOEXCN", "MOEXCH", "MOEXTN", "MOEXINN", "MOEXIT", "MOEXRE", "RTSOG",
                 "RTSEU", "RTSTL", "RTSMM", "RTSFN", "RTSCR", "RTSCH", "RTSTN", "RTSIT", "RTSRE", "RGBI", "RGBITR",
                 "RUCBITR", "RUCBTRNS", "RVI", "RTSVX", "RUSFARRT", "RTSUSDCUR", "USDFIX", "RGBILP", "RUGBITR1Y"]
FX_T1 = ["USD000UTSTOM", "USD000000TOD", "EUR_RUB__TOM", "EUR_RUB__TOD", "EURUSD000TOM", "CNYRUB_TOM",
         "CNY000000TOD", "CNYRUB_TMS", "GLDRUB_TOM", "SLVRUB_TOM", "USDRUB_TOM1D", "USD000TODTOM"]
MONEY_T1 = ["RU000A0JW4Z1", "GCRP", "RUSFAR", "RUSFAR1W", "RUSFARRT", "RUSFAR1WRT", "DEPOSIT"]

# tier thresholds (ASSET_UNIVERSE §9): enter <= n, stay while <= n * 1.4 (hysteresis: exit 40 % beyond the threshold)
HYST = 1.4
TIER_RULES = {
    "share": {"t1": 50, "t2": 200},
    "fund": {"t1": 10, "t2": 200},
    "bond": {"t1": 300, "t2": 1000, "t1_days": 0.9, "t2_days": 0.5},
    "future_asset": {"t1": 20},
}
WINDOW_DAYS = 60
FUTURES_WINDOW_DAYS = 250
METRIC_NAMES = {"share": "median_value_rub_60d", "fund": "median_value_rub_60d", "bond": "median_value_rub_60d",
                "bond_ofz": "median_value_rub_60d", "future_asset": "sum_value_rub_250d",
                "fx": "median_numtrades_60d"}
# inferred splits (candles vs raw history): the factor must jump by more than this and be stable around the jump
SPLIT_MIN_JUMP = 1.1
SPLIT_STABLE = 0.01            # |ln| tolerance of the factor on the neighbouring days
SPLIT_ISS_WINDOW = 10          # an inferred event within +-10 days of an ISS split of the secid is the same event

# ── roles: datasets of other modules found by their columns ─────────────────────────────────────────────────────────
ROLES: dict[str, dict] = {
    "splits": {"cols": {"tradedate", "secid", "before", "after"}, "names": ["ref_splits", "refdata__splits", "splits"]},
    "changeover": {"cols": {"action_date", "old_secid", "new_secid"},
                   "names": ["ref_changeover", "refdata__changeover", "changeover"]},
    "futures_series": {"cols": {"secid", "expiration_date", "asset_code"},
                       "names": ["ref_futures_series", "refdata__series_forts", "futures_series"]},
    "dailytable": {"cols": {"date", "is_work_day", "engine"},
                   "names": ["ref_dailytable", "refdata__dailytable", "dailytable"]},
    "cards_boards": {"cols": {"secid", "boardid", "listed_from", "listed_till", "is_primary"},
                     "names": ["ref_cards_boards", "ref_cards__boards"]},
    "cards_description": {"cols": {"secid", "name", "title", "value"},
                          "names": ["ref_cards_description", "ref_cards__description"]},
    "securities_info": {"cols": {"secid", "isin", "primary_boardid"}, "distinctive": {"shortname", "regnumber", "type", "group"}, "names": ["securities"]},
    "index_tickers": {"cols": {"ticker", "from", "till", "indexid"}, "names": ["index_tickers"]},
    "index_weights": {"cols": {"ticker", "tradedate", "indexid", "weight"}, "names": ["index_weights"]},
}
# roles resolved straight from the lake (verify.py uses them without a catalog)
ROLE_PATHS = {"splits": ["ref_splits", "refdata/splits", "splits"]}
CARD_ATTRS = ["ISIN", "REGNUMBER", "TYPE", "GROUP", "TYPENAME", "ISSUESIZE", "FACEVALUE", "FACEUNIT",
              "INITIALFACEVALUE", "ISSUEDATE", "MATDATE", "EMITTER_ID", "LISTLEVEL", "LATNAME", "LOTSIZE",
              "FRSTTRADE", "LSTTRADE", "LSTDELDATE", "ASSETCODE", "UNIT", "EXPIRATION_TIME", "CONTRACTNAME"]

# every object `build` may create (a lake dataset with one of these names gets the view name lake_<name>)
DERIVED = {"ticks_ts", "candles_ts", "bars_from_ticks_ts", "bars_unified", "history_boards", "index_daily",
           "instrument_master", "instruments", "ticker_links", "ticker_identity", "shares_daily_main",
           "bonds_daily_main", "funds_stitched", "split_events", "split_events_inferred", "split_factors",
           "shares_history_adj", "bars_from_ticks_adj", "futures_continuous_daily", "liquidity_tiers",
           "liquidity_tiers_current", "quality_results", "quality_summary", "quality_requeue", "calendar_dailytable",
           "board_policy", "redomiciliations", "static_tiers", "trading_calendar", "futures_contracts",
           "futures_roll_calendar", "lake_inventory", "catalog_roles", "catalog_objects", "catalog_info", "msk_to_utc",
           "lake_read", "ticks_day", "futures_continuous_candles"}


def q(name: str) -> str:
    """Quoted SQL identifier."""
    return '"' + name.replace('"', '""') + '"'


def lit(s) -> str:
    return "'" + str(s).replace("'", "''") + "'"


def _ident(s: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", s.lower()).strip("_") or "x"


# ── lake scan ───────────────────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class Layout:
    parts: tuple[str, ...]          # generalized glob segments below the table dir: ('year=*',) or ('*',)
    files: int = 0
    bytes: int = 0
    sample: str = ""                # one file of the layout (schema probe for hive-key collisions)
    names: list = field(default_factory=list)       # stems of files directly in the table dir (layout ())

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(p[:-2] for p in self.parts if p.endswith("=*"))


@dataclass
class Table:
    dataset: str
    disc: tuple[str, ...]           # literal leading path segments that select the table
    layouts: dict = field(default_factory=dict)     # parts -> Layout
    stem: str | None = None         # multi-schema directory split: only <stem>.parquet

    @property
    def hive_only(self) -> bool:
        return all("=" in s for s in self.disc)

    def view_name(self) -> str:
        bits = [s.split("=", 1)[1] if "=" in s else s for s in self.disc] + ([self.stem] if self.stem else [])
        return "__".join([self.dataset] + [_ident(b) for b in bits])


def _split_segments(segs: tuple[str, ...]) -> tuple[tuple, tuple]:
    """(table discriminator, generalized layout): the discriminator is the shortest prefix that contains every plain
    (non k=v) directory and every table-like hive key; the rest becomes 'k=*' / '*' glob segments."""
    j = 0
    for i, s in enumerate(segs):
        if "=" not in s or s.split("=", 1)[0] in TABLE_KEYS:
            j = i + 1
    rest = tuple(s.split("=", 1)[0] + "=*" if "=" in s else "*" for s in segs[j:])
    return tuple(segs[:j]), rest


def scan_lake(lake: Path) -> dict[str, dict[tuple, Table]]:
    """{dataset: {discriminator: Table}} for every directory of the lake holding *.parquet files (tmp files and
    directories starting with '.' excluded)."""
    out: dict[str, dict[tuple, Table]] = {}
    if not lake.exists():
        return out
    for d in sorted(os.scandir(lake), key=lambda e: e.name):
        if not d.is_dir() or d.name.startswith((".", "_")):
            continue
        tables: dict[tuple, Table] = {}

        def walk(path: str, segs: tuple):
            try:
                entries = list(os.scandir(path))
            except OSError:
                return
            for e in entries:
                if e.is_dir():
                    if not e.name.startswith("."):
                        walk(e.path, segs + (e.name,))
                elif e.name.endswith(".parquet"):
                    disc, rest = _split_segments(segs)
                    t = tables.get(disc)
                    if t is None:
                        t = tables[disc] = Table(d.name, disc)
                    lay = t.layouts.get(rest)
                    if lay is None:
                        lay = t.layouts[rest] = Layout(rest, sample=e.path)
                    lay.files += 1
                    try:
                        lay.bytes += e.stat().st_size
                    except OSError:
                        pass
                    if not rest and len(lay.names) <= MULTI_STEM_MAX:
                        lay.names.append(e.name[:-8])
        walk(d.path, ())
        if tables:
            out[d.name] = _split_multi_schema(lake, tables)
    return out


def _split_multi_schema(lake: Path, tables: dict[tuple, Table]) -> dict[tuple, Table]:
    """A table whose files lie directly in its directory, are few and have different columns (refdata/index/*.parquet,
    forts_archive/_qa/*.parquet) is one table per file name."""
    out: dict[tuple, Table] = {}
    for disc, t in tables.items():
        lay = t.layouts.get(())
        if lay is None or len(t.layouts) != 1 or not (2 <= lay.files <= MULTI_STEM_MAX):
            out[disc] = t
            continue
        base = lake.joinpath(t.dataset, *disc)
        sigs = {}
        for stem in lay.names:
            try:
                sigs[stem] = frozenset(n.lower() for n in pq.read_schema(base / f"{stem}.parquet").names)
            except Exception:
                sigs[stem] = frozenset()
        if len(set(sigs.values())) <= 1:
            out[disc] = t
            continue
        for stem in sorted(sigs):
            f = base / f"{stem}.parquet"
            try:
                size = f.stat().st_size
            except OSError:
                size = 0
            out[disc + (f"#{stem}",)] = Table(t.dataset, disc, {(): Layout((), 1, size, str(f), [stem])}, stem=stem)
    return out


_SCHEMA_CACHE: dict[str, set] = {}


def _file_columns(path: str) -> set:
    if path not in _SCHEMA_CACHE:
        try:
            _SCHEMA_CACHE[path] = {n.lower() for n in pq.read_schema(path).names}
        except Exception:
            _SCHEMA_CACHE[path] = set()
    return _SCHEMA_CACHE[path]


def layout_sql(lake: Path, t: Table, lay: Layout) -> str:
    """SELECT over one layout of a table. Hive keys are typed (HIVE_TYPES, else VARCHAR); a key that repeats a column
    of the files is left to the file (DuckDB would overwrite the column with the directory value)."""
    segs = [*t.disc, *lay.parts]
    glob = "/".join([lake.joinpath(t.dataset).as_posix(), *segs, f"{t.stem}.parquet" if t.stem else "*.parquet"])
    keys = [s.split("=", 1)[0] for s in segs if "=" in s]
    if not keys:
        return f"SELECT * FROM read_parquet({lit(glob)}, hive_partitioning=false, union_by_name=true)"
    types = {k: HIVE_TYPES.get(k, "VARCHAR") for k in keys}
    clash = set(keys) & _file_columns(lay.sample)
    if not clash:
        ht = ", ".join(f"{lit(k)}: {lit(v)}" for k, v in types.items())
        return (f"SELECT * FROM read_parquet({lit(glob)}, hive_partitioning=true, union_by_name=true, "
                f"hive_types={{{ht}}}, hive_types_autocast=false)")
    extra = ""
    for k, v in types.items():
        if k not in clash:
            pattern = lit("[/\\\\]" + re.escape(k) + "=([^/\\\\]*)[/\\\\]")
            extra += f", CAST(regexp_extract(filename, {pattern}, 1) AS {v}) AS {q(k)}"
    return (f"SELECT * EXCLUDE (filename){extra} FROM read_parquet({lit(glob)}, hive_partitioning=false, "
            f"union_by_name=true, filename=true)")


def table_sql(lake: Path, t: Table) -> str:
    lays = sorted(t.layouts.values(), key=lambda x: (len(x.parts), x.parts))
    return "\nUNION ALL BY NAME\n".join(layout_sql(lake, t, lay) for lay in lays)


def plan_views(lake: Path, scan: dict[str, dict[tuple, Table]]) -> list[tuple[str, str, Table]]:
    """[(view name, dataset, Table)]: the dataset view (single table, or the union of its hive-keyed tables) plus one
    view per sub-table."""
    out = []
    for ds, tables in scan.items():
        base = ds if ds not in DERIVED else f"lake_{ds}"
        if len(tables) == 1 and () in tables:
            out.append((base, ds, tables[()]))
            continue
        umbrella = Table(ds, ())
        for disc, t in tables.items():
            if t.stem is None and t.hive_only:
                gen = tuple(s.split("=", 1)[0] + "=*" for s in disc)
                for parts, lay in t.layouts.items():
                    u = umbrella.layouts.setdefault(gen + parts, Layout(gen + parts, sample=lay.sample))
                    u.files += lay.files
                    u.bytes += lay.bytes
        if umbrella.layouts:
            out.append((base, ds, umbrella))
        for disc, t in tables.items():
            if disc:
                out.append((t.view_name() if ds not in DERIVED else "lake_" + t.view_name(), ds, t))
    return out


def find_role_files(lake: Path, role: str, scan: bool = False) -> list[Path]:
    """Parquet files of a role straight from the lake (no catalog needed): the known paths (ROLE_PATHS); with scan=True
    also the first lake table whose sample file has the role's columns (walks the whole lake: slow on a full lake)."""
    need = ROLES[role]["cols"]

    def files_under(d: Path) -> list[Path]:
        out = []
        for rootdir, _, fs in os.walk(d):
            out += [Path(rootdir) / f for f in fs if f.endswith(".parquet")]
        return out

    def ok(files: list[Path], base: Path) -> bool:
        if not files:
            return False
        cols = _file_columns(str(files[0]))
        keys = {p.split("=", 1)[0] for p in files[0].relative_to(base).parts[:-1] if "=" in p}
        return need <= (cols | keys)

    for rel in ROLE_PATHS.get(role, []):
        d = lake / rel
        if d.is_dir():
            fs = files_under(d)
            if ok(fs, d):
                return fs
    if not scan or not lake.exists():
        return []
    for view, ds, t in plan_views(lake, scan_lake(lake)):
        if len(t.layouts) != 1:
            continue
        d = lake.joinpath(ds, *t.disc)
        fs = [d / f"{t.stem}.parquet"] if t.stem else [f for f in files_under(d)]
        if len(fs) <= 5000 and ok(fs, d):
            return fs
    return []


# ── builder ─────────────────────────────────────────────────────────────────────────────────────────────────────────
@dataclass
class Obj:
    name: str
    kind: str
    status: str
    note: str = ""
    sql: str = ""
    seconds: float = 0.0


@dataclass
class Builder:
    con: duckdb.DuckDBPyConnection
    lake: Path
    roll_days: int = 5
    role_override: dict = field(default_factory=dict)
    objects: list = field(default_factory=list)
    datasets: dict = field(default_factory=dict)       # view name -> dataset
    columns: dict = field(default_factory=dict)        # object name -> set of columns
    roles: dict = field(default_factory=dict)          # role -> view name

    # -- helpers ------------------------------------------------------------------------------------------------------
    def has(self, name: str) -> bool:
        return name in self.columns

    def cols(self, name: str) -> set:
        return self.columns.get(name, set())

    def _describe(self, name: str) -> set:
        return {r[0].lower() for r in self.con.execute(f"DESCRIBE {q(name)}").fetchall()}

    def create(self, name: str, kind: str, sql: str, needs: list[str] | tuple = (), note: str = "") -> bool:
        missing = [n for n in needs if not self.has(n)]
        if missing:
            self.objects.append(Obj(name, kind, "skipped", f"missing inputs: {', '.join(missing)}", sql))
            return False
        verb = {"view": "VIEW", "table": "TABLE"}[kind]
        t0 = time.monotonic()
        try:
            self.con.execute(f"CREATE OR REPLACE {verb} {q(name)} AS {sql}")
            self.columns[name] = self._describe(name)
            self.objects.append(Obj(name, kind, "ok", note, sql, round(time.monotonic() - t0, 2)))
            return True
        except Exception as e:
            self.objects.append(Obj(name, kind, "error", f"{type(e).__name__}: {e}"[:2000], sql,
                                    round(time.monotonic() - t0, 2)))
            log.warning("catalog object %s failed: %s", name, str(e)[:300])
            try:
                self.con.execute(f"DROP {verb} IF EXISTS {q(name)}")
            except Exception:
                pass
            return False

    def macro(self, name: str, sql: str, needs: list[str] | tuple = (), note: str = "") -> bool:
        missing = [n for n in needs if not self.has(n)]
        if missing:
            self.objects.append(Obj(name, "macro", "skipped", f"missing inputs: {', '.join(missing)}", sql))
            return False
        try:
            self.con.execute(f"CREATE OR REPLACE MACRO {name} {sql}")
            self.objects.append(Obj(name, "macro", "ok", note, sql))
            return True
        except Exception as e:
            self.objects.append(Obj(name, "macro", "error", f"{type(e).__name__}: {e}"[:2000], sql))
            log.warning("catalog macro %s failed: %s", name, e)
            return False

    def table_from_arrow(self, name: str, table: pa.Table, note: str = "") -> None:
        self.con.register("_arrow_tmp", table)
        try:
            self.create(name, "table", "SELECT * FROM _arrow_tmp", note=note)
        finally:
            self.con.unregister("_arrow_tmp")

    # -- steps ----------------------------------------------------------------------------------------------------------
    def dataset_views(self) -> None:
        inv = []
        for view, ds, t in plan_views(self.lake, scan_lake(self.lake)):
            self.datasets[view] = ds
            where = "/".join(t.disc) + (f"/{t.stem}.parquet" if t.stem else "")
            self.create(view, "view", table_sql(self.lake, t), note=f"lake {ds}/{where}".rstrip("/"))
            for lay in t.layouts.values():
                inv.append({"dataset": ds, "view": view, "table": where or None,
                            "layout": "/".join(lay.parts) or ".", "keys": list(lay.keys), "files": lay.files,
                            "mb": round(lay.bytes / 1e6, 3)})
        schema = pa.schema([("dataset", pa.string()), ("view", pa.string()), ("table", pa.string()),
                            ("layout", pa.string()), ("keys", pa.list_(pa.string())), ("files", pa.int64()),
                            ("mb", pa.float64())])
        self.table_from_arrow("lake_inventory", pa.Table.from_pylist(inv, schema=schema),
                              "files and size per lake view and partition layout at build time")

    def detect_roles(self) -> None:
        rows = []
        for role, spec in ROLES.items():
            chosen, how = None, ""
            if role in self.role_override:
                v = self.role_override[role]
                if self.has(v):
                    chosen, how = v, "override"
            if chosen is None:
                # filter by required columns + distinctive columns if specified
                cands = [v for v in self.datasets if spec["cols"] <= self.cols(v) and
                         (not spec.get("distinctive") or spec["distinctive"] & self.cols(v))]
                names = spec["names"]
                cands.sort(key=lambda v: (names.index(v) if v in names else len(names), len(self.cols(v)), v))
                if cands:
                    chosen, how = cands[0], "columns" + (f" (also: {', '.join(cands[1:4])})" if cands[1:] else "")
            if chosen:
                self.roles[role] = chosen
            rows.append({"role": role, "view": chosen, "matched_by": how, "required": sorted(spec["cols"])})
        self.table_from_arrow("catalog_roles", pa.Table.from_pylist(rows, schema=pa.schema([
            ("role", pa.string()), ("view", pa.string()), ("matched_by", pa.string()),
            ("required", pa.list_(pa.string()))])), "which lake view plays which role")

    def static_tables(self) -> None:
        bp = pa.Table.from_pylist([dict(zip(["engine", "market", "boardid", "main", "included", "currency_dup",
                                             "priority", "role"], r)) for r in _B])
        self.table_from_arrow("board_policy", bp, "board roles from ASSET_UNIVERSE (main/included/currency dup)")
        rd = pa.Table.from_pylist([{"old_secid": a, "new_secid": b,
                                    "action_date": dt.date.fromisoformat(d) if d else None,
                                    "kind": "redomiciliation"} for a, b, d in REDOMICILIATIONS],
                                  schema=pa.schema([("old_secid", pa.string()), ("new_secid", pa.string()),
                                                    ("action_date", pa.date32()), ("kind", pa.string())]))
        self.table_from_arrow("redomiciliations", rd, "manual links: new issuer/ISIN, not in changeover")
        st = [{"asset_class": "index", "secid": s, "tier": 1, "rule": "index core-40"} for s in INDEX_CORE_T1] + \
             [{"asset_class": "fx", "secid": s, "tier": 1, "rule": "FX T1 list"} for s in FX_T1] + \
             [{"asset_class": "money", "secid": s, "tier": 1, "rule": "money market T1"} for s in MONEY_T1]
        self.table_from_arrow("static_tiers", pa.Table.from_pylist(st), "fixed T1 lists (ASSET_UNIVERSE §9.2)")

    def macros(self) -> None:
        self.macro("msk_to_utc", "(ts) AS timezone('UTC', timezone('Europe/Moscow', ts))",
                   note="naive Moscow timestamp -> naive UTC (ICU tz data: UTC+4 2011-03-27..2014-10-26)")
        lake = self.lake.as_posix()
        self.macro("lake_read", f"(ds, sub) AS TABLE SELECT * FROM read_parquet({lit(lake + '/')} || ds || '/' || sub "
                                f"|| '/**/*.parquet', hive_partitioning=true, union_by_name=true)",
                   note="read a sub-tree of a dataset: lake_read('candles', 'interval=1/engine=stock')")
        self.macro("ticks_day", f"(mkt, d) AS TABLE SELECT *, tradedate + CAST(tradetime AS TIME) AS ts_msk, "
                                f"msk_to_utc(tradedate + CAST(tradetime AS TIME)) AS ts_utc FROM read_parquet("
                                f"{lit(lake + '/ticks/market=')} || mkt || '/year=' || substr(d, 1, 4) || '/' || d || "
                                f"'.parquet', hive_partitioning=false)",
                   note="one tick file with ts columns: ticks_day('bonds', '2024-06-03')")

    def ts_views(self) -> None:
        self.create("ticks_ts", "view",
                    "SELECT *, tradedate + CAST(tradetime AS TIME) AS ts_msk, "
                    "msk_to_utc(tradedate + CAST(tradetime AS TIME)) AS ts_utc FROM ticks",
                    ["ticks"], "ticks + ts_msk (naive Moscow) + ts_utc (naive UTC)")
        self.create("candles_ts", "view",
                    'SELECT *, begin AS ts_msk, msk_to_utc(begin) AS ts_utc, msk_to_utc("end") AS end_utc, '
                    "(engine = 'stock' AND market = 'shares') AS price_adjusted_by_iss, false AS volume_adjusted "
                    "FROM candles", ["candles"],
                    "candles + UTC; share prices split-adjusted by ISS at fetch time, volumes never")
        self.create("bars_from_ticks_ts", "view",
                    "SELECT *, begin AS ts_msk, msk_to_utc(begin) AS ts_utc FROM bars_from_ticks",
                    ["bars_from_ticks"], "derived bars + UTC")
        parts = []
        if self.has("candles"):
            parts.append("SELECT 'iss_candles' AS source, \"interval\", engine, market, "
                         "CASE WHEN board = 'ALL' THEN NULL ELSE board END AS boardid, secid, begin, \"end\", open, high, "
                         "low, close, volume, value, NULL::BIGINT AS numtrades, 0::TINYINT AS is_derived "
                         "FROM candles WHERE \"interval\" IN (1, 10, 60)")
        if self.has("bars_from_ticks"):
            parts.append("SELECT 'ticks' AS source, \"interval\", CASE market WHEN 'selt' THEN 'currency' "
                         "WHEN 'forts' THEN 'futures' WHEN 'options' THEN 'futures' ELSE 'stock' END AS engine, market, "
                         "boardid, secid, begin, \"end\", open, high, low, close, volume, value, numtrades, "
                         "CAST(is_derived AS TINYINT) AS is_derived FROM bars_from_ticks")
        if parts:
            self.create("bars_unified", "view", "\nUNION ALL BY NAME\n".join(parts),
                        note="official candles 1/10/60 (is_derived=0, boardid NULL = board-less path) + bars from ticks "
                             "(is_derived=1, per board)")
        else:
            self.create("bars_unified", "view", "", ["candles|bars_from_ticks"])

    def history_boards(self) -> None:
        self.create("history_boards", "view", """
SELECT h.*, NOT coalesce(bp.included, true) AS excluded_board, coalesce(bp.currency_dup, false) AS currency_dup,
       coalesce(bp.main, false) AS main_board
FROM history h
LEFT JOIN board_policy bp ON bp.engine = h.engine AND bp.market = h.market AND bp.boardid = upper(h.boardid)""",
                    ["history", "board_policy"], "daily history + excluded_board / currency_dup / main_board flags")

    def index_daily(self) -> None:
        # normalized index_daily view: secid and boardid normalized (upper+trim) for deduplication
        self.create("index_daily", "view", """
SELECT *, upper(trim(secid)) AS secid_norm, upper(trim(boardid)) AS boardid_norm
FROM index_daily""",
                    ["index_daily"],
                    "index daily data with normalized secid/boardid (upper+trim for case/space issues)")

    def instruments(self) -> None:
        if not self.has("listing"):
            self.create("instrument_master", "view", "", ["listing"])
            self.create("instruments", "view", "", ["listing"])
            return
        joins, extra = [], []
        cb = self.roles.get("cards_boards")
        if cb:
            ccols = self.cols(cb)
            pick = [c for c in ("listed_from", "listed_till", "is_primary", "is_traded", "currencyid", "board_group_id")
                    if c in ccols]
            joins.append(f"LEFT JOIN (SELECT secid, upper(boardid) AS boardid, "
                         f"{', '.join(f'any_value({c}) AS card_{c}' for c in pick)} FROM {q(cb)} "
                         f"WHERE boardid IS NOT NULL GROUP BY ALL) cb ON cb.secid = l.secid AND cb.boardid = "
                         f"upper(l.boardid)")
            extra += [f"cb.card_{c}" for c in pick]
        cd = self.roles.get("cards_description")
        si = self.roles.get("securities_info")
        if cd:
            piv = ", ".join(f"max(value) FILTER (WHERE upper(name) = {lit(a)}) AS {q(a.lower())}" for a in CARD_ATTRS)
            joins.append(f"LEFT JOIN (SELECT secid, {piv} FROM {q(cd)} WHERE name IS NOT NULL GROUP BY secid) d "
                         f"ON d.secid = l.secid")
            extra += [f"d.{q(a.lower())}" for a in CARD_ATTRS]
        elif si:
            scols = self.cols(si)
            pick = [c for c in ("isin", "regnumber", "type", "group", "emitent_id", "emitent_inn", "primary_boardid",
                                "marketprice_boardid") if c in scols]
            joins.append(f"LEFT JOIN (SELECT secid, {', '.join(f'any_value({q(c)}) AS {q(c)}' for c in pick)} "
                         f"FROM {q(si)} GROUP BY secid) d ON d.secid = l.secid")
            extra += [f"d.{q(c)}" for c in pick]
        type_expr = "d.\"type\"" if (cd or (si and "type" in self.cols(si))) else "NULL::VARCHAR"
        fund_boards = ", ".join(lit(b) for b in FUND_BOARDS)
        sql = f"""
WITH l AS (SELECT *, bool_or(upper(boardid) IN ({fund_boards})) OVER (PARTITION BY secid) AS on_fund_board
           FROM listing)
SELECT l.engine, l.market, upper(l.boardid) AS boardid, l.secid, l.shortname, l.name, l.decimals,
       l.history_from, l.history_till,
       coalesce(bp.main, false) AS board_main, coalesce(bp.included, true) AS board_included,
       NOT coalesce(bp.included, true) AS excluded_board,
       coalesce(bp.currency_dup, false) AS board_currency_dup, bp.role AS board_role,
       CASE WHEN l.engine = 'stock' AND l.market = 'shares' THEN
                CASE WHEN l.on_fund_board OR {type_expr} ILIKE '%ppif%' OR {type_expr} ILIKE '%etf%' THEN 'fund'
                     WHEN {type_expr} = 'depositary_receipt' THEN 'dr'
                     WHEN {type_expr} = 'preferred_share' THEN 'pref' ELSE 'share' END
            WHEN l.market = 'bonds' THEN 'bond'
            WHEN l.market IN ('index', 'otcindices') THEN 'index'
            WHEN l.engine = 'currency' THEN 'fx'
            WHEN l.market = 'forts' THEN 'future'
            WHEN l.market = 'options' THEN 'option'
            WHEN l.market IN ('gcc', 'ccp', 'repo', 'deposit') THEN 'money'
            WHEN l.market = 'foreignshares' OR l.engine = 'otc' THEN 'share_foreign'
            ELSE l.market END AS asset_class{''.join(', ' + e for e in extra)}
FROM l
LEFT JOIN board_policy bp ON bp.engine = l.engine AND bp.market = l.market AND bp.boardid = upper(l.boardid)
{chr(10).join(joins)}"""
        self.create("instrument_master", "view", sql, ["listing", "board_policy"],
                    "one row per (engine, market, board, secid) of the listing + board policy + card attributes")
        isin = "any_value(isin)" if "isin" in self.cols("instrument_master") else "NULL::VARCHAR"
        self.create("instruments", "view", f"""
SELECT engine, market, secid, any_value(asset_class) AS asset_class, any_value(shortname) AS shortname,
       {isin} AS isin, min(history_from) AS history_from, max(history_till) AS history_till,
       arg_max(boardid, coalesce(history_till, DATE '1900-01-01')) FILTER (WHERE board_main) AS main_boardid,
       string_agg(boardid, ',' ORDER BY history_from) AS boards, count(*) AS n_boards,
       bool_or(board_main) AS on_main_board
FROM instrument_master GROUP BY engine, market, secid""", ["instrument_master"],
                    "one row per (engine, market, secid)")

    def identity(self) -> None:
        ch = self.roles.get("changeover")
        links = "SELECT old_secid, new_secid, action_date, kind FROM redomiciliations"
        if ch:
            links = (f"SELECT DISTINCT old_secid, new_secid, CAST(action_date AS DATE) AS action_date, "
                     f"'changeover' AS kind FROM {q(ch)} WHERE old_secid IS NOT NULL AND new_secid IS NOT NULL "
                     f"AND old_secid <> new_secid UNION ALL BY NAME " + links)
        self.create("ticker_links", "view", links, ["redomiciliations"],
                    "secid renames (changeover) + manual redomiciliations")
        # follow links forward in time; the depth limit protects against cycles of reused tickers
        self.create("ticker_identity", "view", """
WITH RECURSIVE chain(secid, current_secid, depth, last_date, via_redom) AS (
    SELECT old_secid, new_secid, 1, coalesce(action_date, DATE '1900-01-01'), kind = 'redomiciliation'
    FROM ticker_links
    UNION ALL
    SELECT c.secid, n.new_secid, c.depth + 1, coalesce(n.action_date, c.last_date), c.via_redom OR n.kind = 'redomiciliation'
    FROM chain c JOIN ticker_links n ON n.old_secid = c.current_secid
         AND coalesce(n.action_date, DATE '2999-01-01') >= c.last_date
    WHERE c.depth < 20 AND n.new_secid <> c.secid)
SELECT secid,
       coalesce(arg_max(current_secid, depth) FILTER (WHERE NOT via_redom), secid) AS current_secid,
       arg_max(current_secid, depth) AS current_secid_with_redom,
       max(depth) AS n_links
FROM chain GROUP BY secid""", ["ticker_links"],
                    "latest secid of every renamed secid (current_secid: changeover only; *_with_redom: also "
                    "redomiciliations); a secid absent here was never renamed")

    def stitched_daily(self) -> None:
        if not self.has("history"):
            for n in ("shares_daily_main", "bonds_daily_main", "funds_stitched"):
                self.create(n, "view", "", ["history"])
            return
        h = self.cols("history")
        nt = "coalesce(h.numtrades, 0) > 0" if "numtrades" in h else "true"
        val = "coalesce(h.value, 0)" if "value" in h else "0"
        self.create("shares_daily_main", "view", f"""
SELECT * EXCLUDE (_rk, _prio) FROM (
    SELECT h.*, upper(h.boardid) AS main_boardid,
           CASE WHEN h.tradedate BETWEEN DATE '{T0_T_PLUS_OVERLAP[0]}' AND DATE '{T0_T_PLUS_OVERLAP[1]}'
                     AND upper(h.boardid) LIKE 'EQ%' THEN 0 ELSE bp.priority END AS _prio,
           row_number() OVER (PARTITION BY h.secid, h.tradedate
                              ORDER BY ({nt}) DESC, _prio, {val} DESC) AS _rk
    FROM history h JOIN board_policy bp
      ON bp.engine = 'stock' AND bp.market = 'shares' AND bp.boardid = upper(h.boardid) AND bp.main
    WHERE h.engine = 'stock' AND h.market = 'shares')
WHERE _rk = 1""", ["history", "board_policy"],
                    "one row per (secid, date) of shares/funds: the main board of the day (T0 during the 2013 "
                    "overlap, TQTF/TQIF -> TQBR for funds); currency duplicates and odd-lot boards excluded")
        self.create("bonds_daily_main", "view", f"""
SELECT * EXCLUDE (_rk) FROM (
    SELECT h.*, upper(h.boardid) AS main_boardid,
           row_number() OVER (PARTITION BY h.secid, h.tradedate
                              ORDER BY {val} DESC, {('coalesce(h.numtrades, 0)' if 'numtrades' in h else '0')} DESC,
                                       bp.priority) AS _rk
    FROM history h JOIN board_policy bp
      ON bp.engine = h.engine AND bp.market = 'bonds' AND bp.boardid = upper(h.boardid) AND bp.main
    WHERE h.market = 'bonds' AND h.engine IN ('stock', 'state'))
WHERE _rk = 1""", ["history", "board_policy"],
                    "one row per (secid, date) of bonds: board with max VALUE, then NUMTRADES, then priority "
                    "(ASSET_UNIVERSE §8.3); currency-settled boards excluded")
        fb = ", ".join(lit(b) for b in ("TQTF", "TQIF"))
        src = (f"SELECT DISTINCT secid FROM listing WHERE engine = 'stock' AND market = 'shares' "
               f"AND upper(boardid) IN ({fb})") if self.has("listing") else \
            (f"SELECT DISTINCT secid FROM history WHERE engine = 'stock' AND market = 'shares' "
             f"AND upper(boardid) IN ({fb})")
        self.create("funds_stitched", "view",
                    f"SELECT m.*, m.main_boardid = 'TQBR' AS after_migration FROM shares_daily_main m "
                    f"WHERE m.secid IN ({src})", ["shares_daily_main"],
                    "funds: TQTF/TQIF rows until 2026-06-19 + TQBR from 2026-06-22 as one series")

    def splits(self) -> None:
        sp = self.roles.get("splits")
        if sp:
            self.create("_split_events_iss", "view",
                        f"SELECT DISTINCT secid, CAST(tradedate AS DATE) AS tradedate, "
                        f"CAST({q('before')} AS DOUBLE) AS {q('before')}, CAST({q('after')} AS DOUBLE) AS {q('after')}, "
                        f"'iss' AS source FROM {q(sp)} "
                        f"WHERE secid IS NOT NULL AND tradedate IS NOT NULL AND {q('before')} > 0 AND {q('after')} > 0",
                        note="ISS splits (/iss/statistics/engines/stock/splits, since 2018-12)")
        else:
            self.create("_split_events_iss", "view",
                        "SELECT NULL::VARCHAR AS secid, NULL::DATE AS tradedate, NULL::DOUBLE AS \"before\", "
                        "NULL::DOUBLE AS \"after\", NULL::VARCHAR AS source WHERE false",
                        note="EMPTY: no splits dataset in the lake yet")
        # splits ISS applied to its candles but does not list (before 2018-12): jumps of candle close / raw close
        if self.has("candles") and self.has("shares_daily_main"):
            self.create("split_events_inferred", "table", f"""
WITH c AS (SELECT secid, CAST(begin AS DATE) AS d, close AS cc FROM candles
           WHERE "interval" = 24 AND engine = 'stock' AND market = 'shares' AND board = 'ALL' AND close > 0),
h AS (SELECT secid, tradedate AS d,
             close * CASE WHEN tradedate < DATE '1998-01-01' THEN 0.001 ELSE 1 END AS hc
      FROM shares_daily_main WHERE close > 0 AND coalesce(numtrades, 0) > 0),
j AS (SELECT c.secid, c.d, c.cc / h.hc AS f FROM c JOIN h ON h.secid = c.secid AND h.d = c.d),
w AS (SELECT secid, d, f, lag(f) OVER w AS f1, lag(f, 2) OVER w AS f2, lead(f) OVER w AS n1, lag(d) OVER w AS pd
      FROM j WINDOW w AS (PARTITION BY secid, year(d) ORDER BY d)),
e AS (SELECT secid, d AS tradedate, pd AS last_date_before, f1 / f AS ratio, f1 AS factor_before, f AS factor_after
      FROM w
      WHERE f1 IS NOT NULL AND f2 IS NOT NULL AND n1 IS NOT NULL AND abs(ln(f1 / f)) > ln({SPLIT_MIN_JUMP})
        AND abs(ln(f2 / f1)) < {SPLIT_STABLE} AND abs(ln(n1 / f)) < {SPLIT_STABLE})
SELECT e.*, EXISTS (SELECT 1 FROM _split_events_iss s WHERE s.secid = e.secid
                    AND abs(date_diff('day', s.tradedate, e.tradedate)) <= {SPLIT_ISS_WINDOW}) AS in_iss_table
FROM e ORDER BY secid, tradedate""", ["candles", "shares_daily_main", "_split_events_iss"],
                        "split events seen as a stable jump of (daily candle close / raw history close) inside one "
                        "candle year file; ratio = price factor for earlier dates (candles are adjusted by ISS)")
        else:
            self.create("split_events_inferred", "table", "", ["candles", "shares_daily_main"])
        inferred = ("UNION ALL SELECT secid, tradedate, ratio AS \"before\", 1.0 AS \"after\", 'candles_ratio' AS source "
                    "FROM split_events_inferred WHERE NOT in_iss_table") if self.has("split_events_inferred") else ""
        self.create("split_events", "view", f"SELECT * FROM _split_events_iss {inferred}", ["_split_events_iss"],
                    "splits: ISS table + events inferred from candles (source); price factor = before / after")
        self.create("split_factors", "view", """
WITH s AS (SELECT secid, tradedate, exp(sum(ln("before" / "after"))) AS f FROM split_events GROUP BY ALL),
p AS (SELECT secid, tradedate AS valid_till_excl,
             lag(tradedate) OVER (PARTITION BY secid ORDER BY tradedate) AS prev_split,
             exp(sum(ln(f)) OVER (PARTITION BY secid ORDER BY tradedate DESC
                                  ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)) AS price_factor
      FROM s)
SELECT secid, coalesce(prev_split, DATE '1900-01-01') AS valid_from, valid_till_excl, price_factor,
       1 / price_factor AS volume_factor
FROM p""", ["split_events"],
                    "multiply raw prices on dates in [valid_from, valid_till_excl) by price_factor (volumes by "
                    "volume_factor) to put them on today's share basis; no row = factor 1")
        if not self.has("history"):
            self.create("shares_history_adj", "view", "", ["history"])
        else:
            h = self.cols("history")
            price_cols = [c for c in ("open", "low", "high", "close", "waprice", "legalcloseprice", "marketprice2",
                                      "marketprice3", "admittedquote", "trendclspr") if c in h]
            adj = ", ".join(f"h.{q(c)} * adj_price_factor AS {q(c + '_adj')}" for c in price_cols)
            vol = ", h.volume * adj_volume_factor AS volume_adj" if "volume" in h else ""
            value = ", h.value * adj_value_factor AS value_adj" if "value" in h else ""
            self.create("shares_history_adj", "view", f"""
SELECT h.*,
       coalesce(f.price_factor, 1.0) * CASE WHEN h.tradedate < DATE '1998-01-01' THEN 0.001 ELSE 1.0 END
           AS adj_price_factor,
       coalesce(f.volume_factor, 1.0) AS adj_volume_factor,
       CASE WHEN h.tradedate < DATE '1998-01-01' THEN 0.001 ELSE 1.0 END AS adj_value_factor,
       {adj}{vol}{value}
FROM history h
LEFT JOIN split_factors f ON f.secid = h.secid AND h.tradedate >= f.valid_from AND h.tradedate < f.valid_till_excl
WHERE h.engine = 'stock' AND h.market = 'shares'""", ["history", "split_factors"],
                        "raw share history + *_adj columns: splits and the 1998 redenomination (/1000); prices "
                        "comparable with ISS candles, volume_adj in today's shares")
        self.create("bars_from_ticks_adj", "view", """
SELECT b.*,
       coalesce(f.price_factor, 1.0) * CASE WHEN b.source_date < DATE '1998-01-01' THEN 0.001 ELSE 1.0 END
           AS adj_price_factor,
       coalesce(f.volume_factor, 1.0) AS adj_volume_factor,
       b.open * adj_price_factor AS open_adj, b.high * adj_price_factor AS high_adj,
       b.low * adj_price_factor AS low_adj, b.close * adj_price_factor AS close_adj,
       b.vwap * adj_price_factor AS vwap_adj, b.volume * adj_volume_factor AS volume_adj
FROM bars_from_ticks b
LEFT JOIN split_factors f ON f.secid = b.secid AND b.source_date >= f.valid_from AND b.source_date < f.valid_till_excl
WHERE b.market = 'shares'""", ["bars_from_ticks", "split_factors"], "share bars from ticks, split-adjusted")

    def calendar(self) -> None:
        if not self.has("history"):
            self.create("trading_calendar", "table", "", ["history"])
            return
        h = self.cols("history")
        traded = ("numtrades > 0 OR (numtrades IS NULL AND close > 0)" if "numtrades" in h and "close" in h
                  else ("numtrades > 0" if "numtrades" in h else "close > 0"))
        nts = "sum(numtrades)" if "numtrades" in h else "NULL::DOUBLE"
        vs = "sum(value)" if "value" in h else "NULL::DOUBLE"
        parts = [f"""SELECT engine, market, tradedate, false AS weekend_session, count(*) AS n_rows,
       count(*) FILTER (WHERE {traded}) AS n_traded, {nts} AS numtrades, {vs} AS value
FROM history WHERE tradedate IS NOT NULL GROUP BY ALL"""]
        if self.has("history_weekend"):
            w = self.cols("history_weekend")
            wtr = "numtrades > 0" if "numtrades" in w else "close > 0"
            parts.append(f"""SELECT engine, market, tradedate, true AS weekend_session, count(*) AS n_rows,
       count(*) FILTER (WHERE {wtr}) AS n_traded, {'sum(numtrades)' if 'numtrades' in w else 'NULL::DOUBLE'} AS numtrades,
       {'sum(value)' if 'value' in w else 'NULL::DOUBLE'} AS value
FROM history_weekend WHERE tradedate IS NOT NULL GROUP BY ALL""")
        dtab = self.roles.get("dailytable")
        dj, dc = "", "NULL::INTEGER AS dailytable_is_work_day"
        if dtab:
            dj = (f"LEFT JOIN (SELECT engine, CAST({q('date')} AS DATE) AS d, any_value(is_work_day) AS wd "
                  f"FROM {q(dtab)} GROUP BY ALL) dtab ON dtab.engine = c.engine AND dtab.d = c.tradedate")
            dc = "CAST(dtab.wd AS INTEGER) AS dailytable_is_work_day"
        sql = f"""
WITH u AS ({' UNION ALL BY NAME '.join(parts)}),
c AS (SELECT engine, market, tradedate, bool_or(weekend_session) AS weekend_session, sum(n_rows) AS n_rows,
             sum(n_traded) AS n_traded, sum(numtrades) AS numtrades, sum(value) AS value
      FROM u GROUP BY ALL)
SELECT c.engine, c.market, c.tradedate, isodow(c.tradedate) AS isodow, c.n_traded > 0 AS is_trading,
       c.weekend_session, c.n_rows, c.n_traded, c.numtrades, c.value, {dc}
FROM c {dj}
ORDER BY c.engine, c.market, c.tradedate"""
        self.create("trading_calendar", "table", sql, ["history"],
                    "per market and date: is_trading = at least one instrument with trades (ISS_API §7); "
                    "rows without trades (e.g. 2022-02-28..03-23) kept with is_trading=false; shares weekend "
                    "sessions from history_weekend; engine dailytable overlay since 2018-05-09")
        if dtab:
            self.create("calendar_dailytable", "view",
                        f"SELECT engine, CAST({q('date')} AS DATE) AS date, is_work_day, * EXCLUDE (engine, "
                        f"{q('date')}, is_work_day) FROM {q(dtab)}", [dtab],
                        "ISS engine dailytable (holidays, cancelled weekend sessions, working Saturdays)")

    # -- futures ------------------------------------------------------------------------------------------------------
    def futures(self) -> None:
        if not self.has("history"):
            self.create("futures_contracts", "table", "", ["history"])
            self.create("futures_roll_calendar", "table", "", ["history"])
            return
        ser = self.roles.get("futures_series")
        hc = self.cols("history")
        if {"shortname", "assetcode", "numtrades"} <= hc:
            hsrc = """SELECT upper(secid) AS usecid, any_value(secid) AS secid, min(tradedate) AS first_trade,
                             max(tradedate) AS last_trade, any_value(shortname) AS shortname,
                             any_value(assetcode) AS assetcode, sum(numtrades) AS numtrades
                      FROM history WHERE engine = 'futures' AND market = 'forts' GROUP BY upper(secid)"""
        else:
            hsrc = "SELECT NULL::VARCHAR AS usecid, NULL::VARCHAR AS secid, NULL::DATE AS first_trade, " \
                   "NULL::DATE AS last_trade, NULL::VARCHAR AS shortname, NULL::VARCHAR AS assetcode, " \
                   "NULL::DOUBLE AS numtrades WHERE false"
        if ser:
            scol = self.cols(ser)
            mfilter = "AND coalesce(market, 'forts') = 'forts'" if "market" in scol else ""
            sd = "any_value(start_date)" if "start_date" in scol else "NULL::DATE"
            ssrc = (f"SELECT upper(secid) AS usecid, any_value(secid) AS secid, any_value(name) AS name, "
                    f"{sd} AS start_date, any_value(expiration_date) AS expiration_date, "
                    f"any_value(asset_code) AS asset_code, "
                    f"{'any_value(underlying_asset)' if 'underlying_asset' in scol else 'NULL::VARCHAR'} "
                    f"AS underlying_asset FROM {q(ser)} WHERE secid IS NOT NULL {mfilter} GROUP BY upper(secid)")
        else:
            ssrc = ("SELECT NULL::VARCHAR AS usecid, NULL::VARCHAR AS secid, NULL::VARCHAR AS name, "
                    "NULL::DATE AS start_date, NULL::DATE AS expiration_date, NULL::VARCHAR AS asset_code, "
                    "NULL::VARCHAR AS underlying_asset WHERE false")
        sql = f"""
WITH s AS ({ssrc}), h AS ({hsrc}),
mx AS (SELECT max(last_trade) AS m FROM h),
j AS (
    SELECT coalesce(h.secid, s.secid) AS secid, coalesce(s.name, h.shortname) AS name, s.start_date,
           CAST(s.expiration_date AS DATE) AS series_expiration, s.asset_code, s.underlying_asset,
           h.assetcode AS history_assetcode, h.first_trade, h.last_trade, h.numtrades, s.usecid IS NOT NULL AS in_series
    FROM s FULL OUTER JOIN h ON s.usecid = h.usecid),
k AS (
    SELECT *,
           -- expiration: series; else the last trade of a contract that stopped trading; else from 'Si-12.26' (M.YY) or 'GAZR-17.12' (DD.MM)
           coalesce(series_expiration,
                    CASE WHEN last_trade < (SELECT m FROM mx) - 5 THEN last_trade END,
                    try(
                      CASE
                        WHEN try_cast(regexp_extract(name, '-(\\d{{1,2}})\\.\\d{{2}}$', 1) AS INTEGER) > 12
                             OR (start_date < DATE '2003-01-01' AND try_cast(regexp_extract(name, '-(\\d{{1,2}})\\.\\d{{2}}$', 1) AS INTEGER) > 12)
                        THEN make_date(
                          year(start_date) + (try_cast(regexp_extract(name, '-\\d{{1,2}}\\.(\\d{{2}})$', 1) AS INTEGER) < month(start_date))::INT,
                          try_cast(regexp_extract(name, '-\\d{{1,2}}\\.(\\d{{2}})$', 1) AS INTEGER),
                          try_cast(regexp_extract(name, '-(\\d{{1,2}})\\.\\d{{2}}$', 1) AS INTEGER)
                        )
                        ELSE make_date(
                          2000 + try_cast(regexp_extract(name, '-\\d{{1,2}}\\.(\\d{{2}})$', 1) AS INTEGER),
                          try_cast(regexp_extract(name, '-(\\d{{1,2}})\\.\\d{{2}}$', 1) AS INTEGER),
                          15
                        )
                      END
                    )) AS expiration_date,
           series_expiration IS NULL AS expiration_approx,
           secid LIKE '%\\_CLT' ESCAPE '\\' AS is_clt,
           coalesce(series_expiration >= DATE '2099-01-01', false) AS is_perpetual,
           regexp_matches(secid, '^[A-Za-z0-9]{{2}}[FGHJKMNQUVXZ][0-9][A-Za-z0-9]{{2}}[FGHJKMNQUVXZ][0-9]$')
             OR (name NOT LIKE '%-%' AND series_expiration IS NULL AND secid NOT LIKE '%\\_CLT' ESCAPE '\\'
                 AND in_series) AS is_spread
    FROM j)
SELECT secid, name, start_date, expiration_date, expiration_approx, asset_code, underlying_asset, history_assetcode,
       upper(coalesce(nullif(asset_code, ''), nullif(regexp_extract(name, '^([^-]+)-', 1), ''),
                      CASE WHEN is_perpetual THEN secid END, history_assetcode)) AS asset_key,
       upper(regexp_replace(secid, '_[0-9]{{4}}$', '')) || '@' || coalesce(CAST(expiration_date AS VARCHAR), '?')
           AS contract_key,
       is_clt, is_perpetual, is_spread,
       NOT (is_clt OR is_perpetual OR is_spread) AND expiration_date IS NOT NULL AS is_regular,
       first_trade, last_trade, numtrades, in_series
FROM k"""
        self.create("futures_contracts", "table", sql, ["history"],
                    "every FORTS contract (series + history): asset_key, contract_key = secid without _YYYY + "
                    "expiration (joins archive fragments), spread/_CLT/perpetual flags")
        if self.has("futures_contracts"):
            self.roll_calendar()
        else:
            self.create("futures_roll_calendar", "table", "", ["futures_contracts"])
        hcols = self.cols("history")
        sw = "h.swaprate" if "swaprate" in hcols else "NULL::DOUBLE AS swaprate"
        self.create("futures_continuous_daily", "view", f"""
SELECT r.asset_key, r.asset_code, r.tradedate, r.contract_key, r.secid, r.expiration_date, r.is_perpetual,
       r.days_to_expiry, r.is_roll, r.roll_reason, r.roll_gap, r.roll_ratio, r.adj_add, r.adj_mult,
       h.open, h.high, h.low, h.close, h.settleprice, h.waprice, h.volume, h.value, h.openposition, h.numtrades,
       {sw},
       h.open + r.adj_add AS open_badd, h.high + r.adj_add AS high_badd, h.low + r.adj_add AS low_badd,
       h.close + r.adj_add AS close_badd, h.settleprice + r.adj_add AS settle_badd,
       h.open * r.adj_mult AS open_bmul, h.high * r.adj_mult AS high_bmul, h.low * r.adj_mult AS low_bmul,
       h.close * r.adj_mult AS close_bmul, h.settleprice * r.adj_mult AS settle_bmul,
       h.settleprice / nullif(hp.settleprice, 0) - 1 AS ret_settle
FROM futures_roll_calendar r
JOIN history h ON h.engine = 'futures' AND h.market = 'forts' AND h.secid = r.secid AND h.tradedate = r.tradedate
LEFT JOIN history hp ON hp.engine = 'futures' AND hp.market = 'forts' AND hp.secid = r.secid
                    AND hp.tradedate = r.prev_tradedate""", ["futures_roll_calendar", "history"],
                    "continuous daily futures: front contract per asset (roll rule in futures_roll_calendar), raw "
                    "OHLC/settle/OI + back-adjusted additive (*_badd) and multiplicative (*_bmul); ret_settle = "
                    "same-contract settle return (no roll gap)")
        lake = self.lake.as_posix()
        self.macro("futures_continuous_candles", f"""(iv) AS TABLE
WITH c AS (SELECT * FROM read_parquet({lit(lake + '/candles/interval=')} || iv ||
                    '/engine=futures/market=forts/board=*/secid=*/*.parquet', hive_partitioning=true,
                    union_by_name=true, hive_types={{'secid': 'VARCHAR', 'board': 'VARCHAR'}},
                    hive_types_autocast=false)),
cs AS (SELECT *, CASE WHEN begin < TIMESTAMP '2026-03-23 00:00:00' AND hour(begin) >= 19
                      THEN CAST(begin AS DATE) + 1 ELSE CAST(begin AS DATE) END AS cdate FROM c),
cal AS (SELECT tradedate FROM trading_calendar WHERE engine = 'futures' AND market = 'forts' AND is_trading)
SELECT r.asset_key, r.asset_code, r.contract_key, cs.secid, cal.tradedate AS session_date, cs.begin, cs."end",
       cs.open, cs.high, cs.low, cs.close, cs.volume, r.is_roll, r.adj_add, r.adj_mult,
       cs.open + r.adj_add AS open_badd, cs.high + r.adj_add AS high_badd, cs.low + r.adj_add AS low_badd,
       cs.close + r.adj_add AS close_badd,
       cs.open * r.adj_mult AS open_bmul, cs.high * r.adj_mult AS high_bmul, cs.low * r.adj_mult AS low_bmul,
       cs.close * r.adj_mult AS close_bmul
FROM cs ASOF JOIN cal ON cs.cdate <= cal.tradedate
JOIN futures_roll_calendar r ON r.secid = cs.secid AND r.tradedate = cal.tradedate
WHERE cal.tradedate - cs.cdate <= 10""",
                   ["futures_roll_calendar", "trading_calendar", "candles"],
                   "intraday continuous futures: futures_continuous_candles(1|10|60) -- candles of the front contract "
                   "of each session date (evening >= 19:00 before 2026-03-23 and weekends belong to the next "
                   "trading date), with the daily back-adjustment")

    def roll_calendar(self) -> None:
        """Front contract per asset and trading date (BACKFILL_PLAN §2.4), decided on T-1 data only. Streams the FORTS
        history asset by asset (memory = one asset)."""
        K = self.roll_days
        mdates = [r[0] for r in self.con.execute(
            "SELECT DISTINCT tradedate FROM history WHERE engine = 'futures' AND market = 'forts' "
            "AND tradedate IS NOT NULL ORDER BY 1").fetchall()]
        last_md = mdates[-1] if mdates else None

        def tdays(d: dt.date, e: dt.date) -> int:
            """Trading dates in (d, e] (market calendar; weekdays beyond the last known date)."""
            if e <= d:
                return 0
            hi = min(e, last_md) if last_md else d
            n = bisect.bisect_right(mdates, hi) - bisect.bisect_right(mdates, d) if last_md else 0
            if last_md is None or e > last_md:
                start = max(d, last_md) if last_md else d
                n += int(np.busday_count(start + dt.timedelta(days=1), e + dt.timedelta(days=1)))
            return n

        cur = self.con.execute("""
SELECT CASE WHEN c.is_perpetual THEN c.asset_key || ':' || c.contract_key ELSE c.asset_key END AS series_key,
       c.asset_key, c.asset_code, c.contract_key, c.expiration_date, c.is_perpetual, h.secid, h.tradedate,
       h.openposition, coalesce(nullif(h.settleprice, 0), nullif(h.close, 0)) AS px
FROM history h JOIN futures_contracts c ON upper(c.secid) = upper(h.secid)
WHERE h.engine = 'futures' AND h.market = 'forts' AND (c.is_regular OR c.is_perpetual) AND c.asset_key IS NOT NULL
  AND h.tradedate IS NOT NULL
ORDER BY series_key, h.tradedate""")
        names = ["asset_key", "asset_code", "tradedate", "prev_tradedate", "contract_key", "secid", "expiration_date",
                 "next_contract_key", "next_secid", "is_roll", "roll_reason", "roll_gap", "roll_ratio", "is_perpetual",
                 "days_to_expiry", "adj_add", "adj_mult"]
        out: dict[str, list] = {n: [] for n in names}

        def flush(rows: list) -> None:
            if rows:
                for rec in self._roll_series(rows, K, tdays):
                    for n in names:
                        out[n].append(rec[n])

        key, rows = None, []
        while True:
            chunk = cur.fetchmany(200_000)
            if not chunk:
                break
            for r in chunk:
                if r[0] != key:
                    flush(rows)
                    key, rows = r[0], []
                rows.append(r)
        flush(rows)
        schema = pa.schema([
            ("asset_key", pa.string()), ("asset_code", pa.string()), ("tradedate", pa.date32()),
            ("prev_tradedate", pa.date32()), ("contract_key", pa.string()), ("secid", pa.string()),
            ("expiration_date", pa.date32()), ("next_contract_key", pa.string()), ("next_secid", pa.string()),
            ("is_roll", pa.bool_()), ("roll_reason", pa.string()), ("roll_gap", pa.float64()),
            ("roll_ratio", pa.float64()), ("is_perpetual", pa.bool_()), ("days_to_expiry", pa.int64()),
            ("adj_add", pa.float64()), ("adj_mult", pa.float64())])
        table = pa.Table.from_arrays([pa.array(out[n], type=schema.field(n).type) for n in names], schema=schema)
        self.table_from_arrow("futures_roll_calendar", table,
                              f"front contract per asset and date: roll on the first day whose T-1 open interest of "
                              f"the next contract exceeds the front's, at the latest {K} trading days before "
                              f"expiration; perpetuals never roll; adj_add/adj_mult back-adjust by the T-1 settle gap")

    @staticmethod
    def _roll_series(rows: list, K: int, tdays) -> list[dict]:
        _, asset_key, asset_code, _, _, perpetual, *_ = rows[0]
        perpetual = bool(perpetual)
        exp: dict[str, dt.date | None] = {}
        day: dict[dt.date, dict[str, tuple]] = defaultdict(dict)
        for (_, _, _, ck, e, _, secid, d, oi, px) in rows:
            exp[ck] = e
            prev = day[d].get(ck)
            if prev is None or (oi or 0) >= (prev[1] or 0):     # archive fragments of one contract: keep the live one
                day[d][ck] = (secid, oi, px)
        dates = sorted(day)
        front, prev_front, prev_d = None, None, None
        recs = []
        for d in dates:
            today = day[d]
            alive = sorted((exp[ck] or dt.date.max, ck) for ck in today if exp[ck] is None or exp[ck] >= d)
            if not alive:
                prev_d = d
                continue
            reason = None
            if front is None or front not in today or (exp[front] is not None and exp[front] < d):
                floor = exp[front] if front is not None else None
                choices = [ck for e, ck in alive if floor is None or e >= floor] or [alive[-1][1]]
                # at the start skip contracts already inside the K-day window when a later one exists
                if front is None and not perpetual:
                    far = [ck for ck in choices if exp[ck] is None or tdays(d, exp[ck]) > K]
                    choices = far or choices
                front = choices[0]
                reason = "start" if prev_front is None else "expiry"
            if prev_d is not None and not perpetual and exp[front] is not None:
                prow = day[prev_d]
                later = [ck for e, ck in alive if e > exp[front] and ck in prow]
                if later:
                    nxt = later[0]                              # the next contract (earliest later expiration)
                    f_oi = prow[front][1] if front in prow else None
                    if (prow[nxt][1] or 0) > (f_oi or 0):
                        front, reason = nxt, "oi"
                    elif tdays(d, exp[front]) <= K:
                        front, reason = nxt, "calendar"
            is_roll = prev_front is not None and front != prev_front
            gap, ratio = None, None
            if is_roll and prev_d is not None:
                a = day[prev_d].get(prev_front, (None, None, None))[2]
                b = day[prev_d].get(front, (None, None, None))[2]
                if a and b:
                    gap, ratio = b - a, b / a
                reason = reason or "switch"
            ef = exp[front]
            nxt_all = [ck for e, ck in alive if ef is not None and e > ef]
            recs.append({"asset_key": asset_key if not perpetual else today[front][0].upper(),
                         "asset_code": asset_code, "tradedate": d, "prev_tradedate": prev_d,
                         "contract_key": front, "secid": today[front][0], "expiration_date": ef,
                         "next_contract_key": nxt_all[0] if nxt_all else None,
                         "next_secid": today[nxt_all[0]][0] if nxt_all else None,
                         "is_roll": is_roll, "roll_reason": reason if (is_roll or reason == "start") else None,
                         "roll_gap": gap, "roll_ratio": ratio, "is_perpetual": perpetual,
                         "days_to_expiry": tdays(d, ef) if (ef and not perpetual and ef < dt.date(2099, 1, 1))
                         else None})
            prev_front, prev_d = front, d
        add, mult = 0.0, 1.0
        for r in reversed(recs):          # back-adjust: dates before a roll carry that roll's gap
            r["adj_add"], r["adj_mult"] = add, mult
            if r["is_roll"] and r["roll_gap"] is not None:
                add += r["roll_gap"]
                mult *= r["roll_ratio"]
        return recs

    # -- liquidity tiers ----------------------------------------------------------------------------------------------
    def tiers(self) -> None:
        src = []
        if self.has("totals") and {"boardid", "value", "secid", "tradedate"} <= self.cols("totals"):
            src.append("totals")
        if self.has("history"):
            src.append("history")
        if not src or not self.has("listing"):
            self.create("liquidity_tiers", "table", "", ["listing", "totals|history"])
            self.create("liquidity_tiers_current", "view", "", ["liquidity_tiers"])
            return
        con = self.con
        fb = ", ".join(lit(b) for b in FUND_BOARDS)
        # class of a stock-market secid: listing (all boards ever), plus the history for secids the listing lacks
        hist_boards = ("UNION ALL SELECT DISTINCT secid, market, boardid FROM history WHERE (engine = 'stock' AND "
                       "market IN ('shares', 'bonds')) OR (engine = 'state' AND market = 'bonds')") \
            if self.has("history") else ""
        con.execute(f"""CREATE OR REPLACE TEMP TABLE _cls AS
SELECT secid, CASE WHEN bool_or(market = 'bonds') THEN
                        CASE WHEN secid LIKE 'SU%' THEN 'bond_ofz' ELSE 'bond' END
                   WHEN bool_or(upper(boardid) IN ({fb})) THEN 'fund' ELSE 'share' END AS cls
FROM (SELECT secid, market, boardid FROM listing
      WHERE (engine = 'stock' AND market IN ('shares', 'bonds')) OR (engine = 'state' AND market = 'bonds')
      {hist_boards})
WHERE secid IS NOT NULL
GROUP BY secid""")
        parts = []
        if "totals" in src:
            parts.append("SELECT secid, tradedate, sum(value) AS value FROM totals WHERE boardid = 'MRKT' GROUP BY ALL")
        if "history" in src:
            hist = """SELECT h.secid, h.tradedate, sum(h.value) AS value FROM history h
       LEFT JOIN board_policy bp ON bp.engine = h.engine AND bp.market = h.market AND bp.boardid = upper(h.boardid)
       WHERE ((h.engine = 'stock' AND h.market IN ('shares', 'bonds')) OR (h.engine = 'state' AND h.market = 'bonds'))
         AND coalesce(bp.included, true) AND NOT coalesce(bp.currency_dup, false) GROUP BY ALL"""
            if "totals" in src:
                hist = f"SELECT * FROM ({hist}) WHERE tradedate NOT IN (SELECT DISTINCT tradedate FROM totals)"
            parts.append(hist)
        con.execute(f"""CREATE OR REPLACE TEMP TABLE _v AS
SELECT c.cls, v.secid, v.tradedate,
       v.value * CASE WHEN v.tradedate < DATE '1998-01-01' THEN 0.001 ELSE 1 END AS value
FROM ({' UNION ALL '.join(parts)}) v JOIN _cls c USING (secid)
WHERE v.value IS NOT NULL""")
        con.execute("CREATE OR REPLACE TEMP TABLE _met AS " + self._window_metrics_sql("_v", WINDOW_DAYS, "median"))
        if self.has("futures_contracts"):
            con.execute("""CREATE OR REPLACE TEMP TABLE _fv AS
SELECT 'future_asset' AS cls, c.asset_key AS secid, h.tradedate, sum(h.value) AS value
FROM history h JOIN futures_contracts c ON upper(c.secid) = upper(h.secid)
WHERE h.engine = 'futures' AND h.market = 'forts' AND NOT c.is_spread AND NOT c.is_clt AND c.asset_key IS NOT NULL
GROUP BY ALL""")
            con.execute("INSERT INTO _met " + self._window_metrics_sql("_fv", FUTURES_WINDOW_DAYS, "sum"))
        if "numtrades" in self.cols("history"):
            con.execute("""CREATE OR REPLACE TEMP TABLE _xv AS
SELECT 'fx' AS cls, secid, tradedate, sum(numtrades) AS value FROM history
WHERE engine = 'currency' AND market = 'selt' AND upper(boardid) IN ('CETS', 'CURR') GROUP BY ALL""")
            con.execute("INSERT INTO _met " + self._window_metrics_sql("_xv", WINDOW_DAYS, "median"))
        mem = self._members_sql()
        mem_join = f"LEFT JOIN ({mem}) mem ON mem.secid = m.secid AND mem.review_date = m.review_date" if mem else ""
        cur = con.execute(f"""
SELECT m.cls, m.secid, m.review_date, m.valid_till, m.ws, m.we, m.n, m.metric, m.days_share,
       CASE WHEN m.cls = 'bond_ofz' THEN NULL ELSE row_number() OVER (PARTITION BY m.cls, m.review_date
            ORDER BY m.metric DESC, m.days_share DESC, m.secid) END AS rnk,
       {'mem.secid IS NOT NULL' if mem else 'false'} AS member
FROM _met m {mem_join}
ORDER BY m.cls, m.secid, m.review_date""")
        names = ["asset_class", "secid", "review_date", "valid_till", "window_start", "window_end", "n_days", "metric",
                 "metric_name", "days_share", "rank", "imoex_member", "tier_raw", "tier"]
        out: dict[str, list] = {n: [] for n in names}
        prev_key, prev_tier, prev_valid = None, 3, None
        while True:
            chunk = cur.fetchmany(200_000)
            if not chunk:
                break
            for cls, s, rd, vt, ws, we, n, metric, days, rk, member in chunk:
                if (cls, s) != prev_key:
                    prev_key, prev_tier, prev_valid = (cls, s), 3, None
                p = prev_tier if prev_valid == rd else 3        # a skipped review resets the hysteresis
                member = bool(member) and cls in ("share", "fund")
                raw, tier = self._tier(cls, s, rk, days or 0.0, metric or 0.0, p, member)
                prev_tier, prev_valid = tier, vt
                for k, v in zip(names, ({"bond_ofz": "bond"}.get(cls, cls), s, rd, vt, ws, we, n, float(metric or 0),
                                        METRIC_NAMES.get(cls), float(days or 0), rk, member, raw, tier)):
                    out[k].append(v)
        schema = pa.schema([
            ("asset_class", pa.string()), ("secid", pa.string()), ("review_date", pa.date32()),
            ("valid_till", pa.date32()), ("window_start", pa.date32()), ("window_end", pa.date32()),
            ("n_days", pa.int64()), ("metric", pa.float64()), ("metric_name", pa.string()),
            ("days_share", pa.float64()), ("rank", pa.int64()), ("imoex_member", pa.bool_()),
            ("tier_raw", pa.int64()), ("tier", pa.int64())])
        table = pa.Table.from_arrays([pa.array(out[n], type=schema.field(n).type) for n in names], schema=schema)
        self.table_from_arrow("liquidity_tiers", table,
                              "PIT monthly tiers (ASSET_UNIVERSE §9): review = first trading day of the month, valid "
                              "until the next review; window = previous 60 trading days (futures: 250, turnover by "
                              "asset); hysteresis: keep the better tier while rank <= 1.4 x its threshold")
        self.create("liquidity_tiers_current", "view", """
SELECT * FROM liquidity_tiers QUALIFY row_number() OVER (PARTITION BY asset_class, secid ORDER BY review_date DESC) = 1""",
                    ["liquidity_tiers"], "the latest review of every instrument")

    @staticmethod
    def _window_metrics_sql(table: str, window: int, how: str) -> str:
        """Per class, review date (first trading day of each month) and secid: metric over the previous `window`
        trading days of the class (days = dates with any trade in the class), zero-filled."""
        agg = "median(coalesce(v.value, 0))" if how == "median" else "sum(coalesce(v.value, 0))"
        return f"""
WITH days AS (SELECT cls, tradedate, row_number() OVER (PARTITION BY cls ORDER BY tradedate) AS rn
              FROM (SELECT DISTINCT cls, tradedate FROM {table} WHERE value > 0)),
rev0 AS (SELECT cls, min(tradedate) AS review_date, min(rn) AS rrn FROM days
         GROUP BY cls, year(tradedate), month(tradedate)),
rev AS (SELECT *, lead(review_date) OVER (PARTITION BY cls ORDER BY review_date) AS valid_till FROM rev0),
win AS (SELECT r.cls, r.review_date, d.tradedate FROM rev r JOIN days d
        ON d.cls = r.cls AND d.rn >= r.rrn - {window} AND d.rn < r.rrn),
cand AS (SELECT DISTINCT w.cls, w.review_date, v.secid FROM win w JOIN {table} v
         ON v.cls = w.cls AND v.tradedate = w.tradedate WHERE v.value > 0),
full_ AS (SELECT c.cls, c.review_date, c.secid, w.tradedate, v.value
          FROM cand c JOIN win w ON w.cls = c.cls AND w.review_date = c.review_date
          LEFT JOIN {table} v ON v.cls = c.cls AND v.secid = c.secid AND v.tradedate = w.tradedate)
SELECT v.cls, v.review_date, any_value(r.valid_till) AS valid_till, v.secid, min(v.tradedate) AS ws,
       max(v.tradedate) AS we, count(*) AS n, {agg} AS metric,
       avg(CASE WHEN coalesce(v.value, 0) > 0 THEN 1.0 ELSE 0.0 END) AS days_share
FROM full_ v JOIN rev r ON r.cls = v.cls AND r.review_date = v.review_date
GROUP BY v.cls, v.review_date, v.secid"""

    def _members_sql(self) -> str:
        """(secid, review_date) of IMOEX members at the review, point in time: the last composition snapshot before
        the review (index_weights), else the membership intervals (index_tickers: first/last date, gaps not shown)."""
        iw = self.roles.get("index_weights")
        if iw:
            return f"""
WITH r AS (SELECT DISTINCT review_date FROM _met WHERE cls IN ('share', 'fund')),
s AS (SELECT DISTINCT CAST(tradedate AS DATE) AS tradedate, ticker FROM {q(iw)} WHERE upper(indexid) = 'IMOEX'),
p AS (SELECT r.review_date, max(s.tradedate) AS snap FROM r JOIN (SELECT DISTINCT tradedate FROM s) s
      ON s.tradedate < r.review_date GROUP BY 1)
SELECT DISTINCT s.ticker AS secid, p.review_date FROM p JOIN s ON s.tradedate = p.snap"""
        it = self.roles.get("index_tickers")
        if it:
            return f"""
SELECT DISTINCT m.secid, m.review_date FROM (SELECT DISTINCT secid, review_date FROM _met WHERE cls IN ('share', 'fund')) m
JOIN {q(it)} t ON upper(t.indexid) = 'IMOEX' AND t.ticker = m.secid AND CAST(t."from" AS DATE) < m.review_date
     AND (t.till IS NULL OR CAST(t.till AS DATE) >= m.review_date - 1)"""
        return ""

    @staticmethod
    def _tier(cls: str, secid: str, rank, days: float, metric: float, prev: int, member: bool) -> tuple[int, int]:
        """(tier without hysteresis, tier with hysteresis given the tier at the previous review)."""
        if cls == "bond_ofz":
            return 1, 1
        if cls == "fx":
            t = 1 if secid in FX_T1 else (2 if metric > 0 else 3)
            return t, t
        r = TIER_RULES.get(cls)
        if r is None or rank is None:
            return 3, 3

        def level(stay_mult: float, days_mult: float) -> int:
            if cls == "bond":
                if rank <= r["t1"] * stay_mult and days >= r["t1_days"] * days_mult:
                    return 1
                if rank <= r["t2"] * stay_mult or days >= r["t2_days"] * days_mult:
                    return 2
                return 3
            if rank <= r["t1"] * stay_mult:
                return 1
            if "t2" in r and rank <= r["t2"] * stay_mult:
                return 2
            return 2 if cls == "future_asset" and metric > 0 else 3

        raw = level(1.0, 1.0)
        kept = level(HYST, 2 - HYST)            # widened thresholds: rank x1.4, days share x0.6
        if member and cls == "share":
            raw = kept = 1
        # better or equal -> take it at once; worse -> keep the previous tier while inside the widened thresholds
        tier = raw if raw <= prev else max(prev, kept)
        return raw, tier

    # -- quality ------------------------------------------------------------------------------------------------------
    def quality(self) -> None:
        if not self.has("quality"):
            for n in ("quality_results", "quality_summary", "quality_requeue"):
                self.create(n, "view", "", ["quality"])
            return
        self.create("quality_results", "view", "SELECT * FROM quality", ["quality"],
                    "rows written by the verify checks (lake/quality)")
        self.create("quality_summary", "view",
                    "SELECT check_name, market, status, count(*) AS n, min(\"date\") AS first_date, "
                    "max(\"date\") AS last_date FROM quality GROUP BY ALL ORDER BY ALL", ["quality"])
        self.create("quality_requeue", "view",
                    "SELECT DISTINCT requeue_dataset AS dataset, unnest(requeue_keys) AS key, check_name, market, "
                    "status, \"date\", detail FROM quality WHERE requeue_keys IS NOT NULL AND len(requeue_keys) > 0 "
                    "AND status IN ('fail', 'missing', 'stale_split', 'extra')", ["quality"],
                    "task keys whose re-run should fix a failed check (python -m moexdata.catalog requeue --apply)")

    def finish(self, root: Path, t0: float) -> None:
        objs = pa.Table.from_pylist([o.__dict__ for o in self.objects], schema=pa.schema([
            ("name", pa.string()), ("kind", pa.string()), ("status", pa.string()), ("note", pa.string()),
            ("sql", pa.string()), ("seconds", pa.float64())]))
        self.con.register("_objs", objs)
        self.con.execute("CREATE OR REPLACE TABLE catalog_objects AS SELECT * FROM _objs")
        self.con.unregister("_objs")
        info = pa.table({"built_at_utc": [dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)],
                         "root": [str(root)], "lake": [self.lake.as_posix()], "duckdb": [duckdb.__version__],
                         "roll_days": [self.roll_days], "build_seconds": [round(time.monotonic() - t0, 1)]})
        self.con.register("_info", info)
        self.con.execute("CREATE OR REPLACE TABLE catalog_info AS SELECT * FROM _info")
        self.con.unregister("_info")


def build(root=None, roll_days: int = 5, role_override: dict | None = None, threads: int = 4,
          memory_limit: str = "6GB") -> dict:
    """Build <root>/catalog/moex.duckdb (into a temp file, then replace the old catalog)."""
    t0 = time.monotonic()
    p = get_paths(root)
    final = p.catalog / CATALOG_FILE
    tmp = p.catalog / f"{CATALOG_FILE}.tmp{os.getpid()}"
    for f in (tmp, Path(str(tmp) + ".wal")):
        if f.exists():
            f.unlink()
    _SCHEMA_CACHE.clear()
    con = duckdb.connect(str(tmp))
    b = Builder(con, p.lake, roll_days, role_override or {})
    try:
        con.execute(f"SET threads={int(threads)}")
        con.execute(f"SET memory_limit='{memory_limit}'")
        con.execute(f"SET temp_directory='{(p.catalog / 'duckdb_tmp').as_posix()}'")
        con.execute("SET TimeZone='Europe/Moscow'")
        con.execute("SET parquet_metadata_cache=true")     # views over 100k+ files are bound several times
        b.dataset_views()
        b.detect_roles()
        b.static_tables()
        b.macros()
        b.ts_views()
        b.history_boards()
        b.index_daily()
        b.instruments()
        b.identity()
        b.stitched_daily()
        b.splits()
        b.calendar()
        b.futures()
        b.tiers()
        b.quality()
        b.finish(p.root, t0)
        con.execute("CHECKPOINT")
    finally:
        con.close()
    try:
        os.replace(tmp, final)
    except PermissionError as e:
        raise RuntimeError(f"catalog {final} is open in another process; close it and re-run build "
                           f"(new catalog left at {tmp})") from e
    st = defaultdict(int)
    for o in b.objects:
        st[o.status] += 1
    return {"catalog": str(final), "lake_views": len(b.datasets), "objects": dict(st), "roles": b.roles,
            "seconds": round(time.monotonic() - t0, 1),
            "problems": [f"{o.name}: {o.status} {o.note}" for o in b.objects if o.status == "error"]}


def connect(root=None, read_only: bool = True) -> duckdb.DuckDBPyConnection:
    """Open the catalog (read-only by default: several readers may use it while the collector runs). Parquet footers
    are cached per connection (views over 100k+ files bind much faster on the second query)."""
    p = get_paths(root)
    con = duckdb.connect(str(p.catalog / CATALOG_FILE), read_only=read_only)
    con.execute("SET parquet_metadata_cache=true")
    con.execute("SET TimeZone='Europe/Moscow'")
    return con


# ── requeue from quality results ────────────────────────────────────────────────────────────────────────────────────
def requeue_keys(root=None, datasets: list[str] | None = None) -> dict[str, list[str]]:
    p = get_paths(root)
    base = p.lake / "quality"
    if not base.exists():
        return {}
    glob = base.as_posix() + "/check_name=*/market=*/year=*/*.parquet"
    con = duckdb.connect()
    try:
        rows = con.execute(f"""SELECT DISTINCT requeue_dataset, unnest(requeue_keys) FROM read_parquet({lit(glob)},
            hive_partitioning=true, union_by_name=true, hive_types_autocast=false)
            WHERE requeue_keys IS NOT NULL AND status IN ('fail', 'missing', 'stale_split', 'extra')""").fetchall()
    finally:
        con.close()
    out: dict[str, list[str]] = defaultdict(list)
    for ds, key in rows:
        if ds and key and (not datasets or ds in datasets):
            out[ds].append(key)
    return {k: sorted(v) for k, v in out.items()}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m moexdata.catalog")
    ap.add_argument("--root", default=None, help="data root (default MOEX_DATA_ROOT or D:\\moex_data)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build")
    b.add_argument("--roll-days", type=int, default=5, help="futures: latest roll K trading days before expiration")
    b.add_argument("--threads", type=int, default=4)
    b.add_argument("--memory-limit", default="6GB")
    b.add_argument("--role", action="append", default=[], help="role=view override, e.g. splits=refdata__splits")
    sub.add_parser("info")
    v = sub.add_parser("verify")
    v.add_argument("--checks", default="ticks_vs_history,candles_vs_history")
    v.add_argument("--markets", default=None, help="tick markets for ticks_vs_history (default all)")
    v.add_argument("--since", default=None, help="YYYY-MM-DD: only months/years from this date")
    v.add_argument("--force", action="store_true")
    v.add_argument("--workers", type=int, default=2)
    r = sub.add_parser("requeue")
    r.add_argument("--apply", action="store_true", help="send the tasks back to pending in state/tasks.sqlite")
    r.add_argument("--datasets", default=None)
    qq = sub.add_parser("query")
    qq.add_argument("sql")
    ap.add_argument("--normal-priority", action="store_true",
                    help="build/verify: do not lower the process CPU priority (default: below normal)")
    a = ap.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if a.cmd in ("build", "verify") and not a.normal_priority:
        from .derived import lower_priority
        lower_priority()
    if a.cmd == "build":
        ov = dict(x.split("=", 1) for x in a.role)
        res = build(a.root, a.roll_days, ov, a.threads, a.memory_limit)
        print(json.dumps(res, indent=1, default=str))
        return 0
    if a.cmd == "info":
        con = connect(a.root)
        for title, sql in [("objects", "SELECT kind, status, name, seconds, left(note, 100) FROM catalog_objects "
                                       "WHERE name NOT LIKE '\\_%' ESCAPE '\\' ORDER BY 2, 1, 3"),
                           ("roles", "SELECT role, view, matched_by FROM catalog_roles"),
                           ("inventory", "SELECT view, layout, files, mb FROM lake_inventory ORDER BY view"),
                           ("info", "SELECT * FROM catalog_info")]:
            print(f"== {title}")
            for row in con.execute(sql).fetchall():
                print("  ", " | ".join("" if x is None else str(x) for x in row))
        return 0
    if a.cmd == "verify":
        from .datasets.verify import run_standalone
        st = run_standalone(a.root, tuple(a.checks.split(",")), a.markets.split(",") if a.markets else None,
                            a.force, dt.date.fromisoformat(a.since) if a.since else None, a.workers)
        print(json.dumps(st, indent=1, default=str))
        return 1 if st["errors"] else 0
    if a.cmd == "requeue":
        keys = requeue_keys(a.root, a.datasets.split(",") if a.datasets else None)
        for ds, ks in keys.items():
            print(f"{ds}: {len(ks)} keys: {', '.join(ks[:20])}{' ...' if len(ks) > 20 else ''}")
        if a.apply and keys:
            from .state import State
            p = get_paths(a.root)
            st = State(p.state / "tasks.sqlite")
            try:
                for ds, ks in keys.items():
                    n = 0
                    for i in range(0, len(ks), 500):
                        n += st.requeue(ds, ks[i:i + 500])
                    print(f"requeued {ds}: {n} tasks (done/failed -> pending)")
            finally:
                st.close()
        return 0
    if a.cmd == "query":
        con = connect(a.root)
        rel = con.sql(a.sql)
        print(" | ".join(rel.columns))
        for row in rel.fetchmany(200):
            print(" | ".join("" if x is None else str(x) for x in row))
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
