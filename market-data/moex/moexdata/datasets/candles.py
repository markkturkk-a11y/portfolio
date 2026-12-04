"""Official ISS candles (OHLC + value + volume) per security, interval and calendar year.

    /iss/engines/{e}/markets/{m}[/boards/{b}]/securities/{secid}/candles?interval=I&from=Y-01-01&till=Y-12-31
    500 rows per page, no cursor: page with start= until a short page (ISS_API §4, §8.3, §9.2).
Intervals: 1, 10, 60 (intraday since 2011-11/12), 24 (day), 7 (week), 31 (month), 4 (quarter).
Share prices in candles are split-adjusted retroactively by ISS (volumes are not) -- history keeps raw prices.
Output: lake/candles/interval={I}/engine={e}/market={m}/board={b|ALL}/secid={s}/{Y}.parquet

Universes (`plan(universe=...)`), built from the `listing` and `totals` datasets already in the lake:
  shares_all      every share/fund ever on engine stock / market shares (board-less path: stitches T0->T+,
                  TQTF->TQBR, SBER03->SBER)
  shares_t1       liquid shares: union over years of the top-N by order-book value (totals, board MRKT)
  bonds_all       every bond board (board path from listing)
  index_all, index_core, selt_all, selt_t1, forts_all, forts_t1   (see UNIVERSES)
"""
from __future__ import annotations

import datetime as dt

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from ..blocks import concat
from ..state import Task
from ..store import lake_file, read_meta, write_parquet
from .base import Ctx, Dataset, IncompleteData, pages_short, register, today_msk

PAGE = 500
# a re-run of a year whose file exists re-fetches only the tail (daily job); params full=true = whole year
TAIL_REFRESH = True
INTRADAY_FROM = {1: 2011, 10: 2011, 60: 2011}

# universe -> (engine, market, use board in path, queue base = phase * 1e9 + order in phase; BACKFILL_PLAN §4)
P = 1e9
UNIVERSES = {
    "shares_t1": ("stock", "shares", False, 1 * P + 5e8),    # phase 1, after the daily history
    "shares_all": ("stock", "shares", False, 2 * P),         # phase 2: 60-min / daily candles of everything
    # board-less paths everywhere: a board in the path selects a stitched board GROUP, not the board itself, so
    # per-board requests would duplicate the same series (checked 2026-09-26: bonds TQOB == board-less, CETS too)
    "bonds_all": ("stock", "bonds", False, 2 * P + 2e8),
    # the board-less path serves only the CURRENT stitched board group of a security (D-031): boards outside it
    # (EQOB bonds before 2020-05, TQTE/TQTD funds, TQDE/TQPI/SMAL shares ...) get their own per-board tasks
    "bonds_boards": ("stock", "bonds", True, 2 * P + 3e8),
    "shares_boards": ("stock", "shares", True, 2 * P + 4e8),
    "index_all": ("stock", "index", False, 3 * P),
    "index_core": ("stock", "index", False, 3 * P + 2e8),
    "selt_all": ("currency", "selt", False, 4 * P),
    "selt_t1": ("currency", "selt", False, 4 * P + 2e8),
    "forts_all": ("futures", "forts", False, 5 * P),
    "forts_t1": ("futures", "forts", False, 5 * P + 2e8),
    # GC repo / money market: the board is mandatory in the path (ISS_API §8.8 #88); OHLC == 1 before 2021-02-15
    "gcc_all": ("stock", "gcc", True, 1 * P + 6e6),
}

# boards NOT covered by the board-less path (TQCB/TQOB bonds, TQBR/TQTF and their stitched predecessors are)
BOARD_SETS = {
    "bonds_boards": {"EQOB", "EQDB", "TQDB", "TQOD", "TQRD", "TQIR", "TQOY", "TQOE", "TQUD", "TQIU", "TQIY", "TQDU",
                     "EQEU", "EQEO", "SPOB", "AUCT", "PACT", "AUBB", "EQNB", "EQNO", "EQOV", "EQOS", "EQUS"},
    "shares_boards": {"TQTE", "TQTD", "EQTD", "TQDE", "EQDE", "TQPI", "SMAL", "TQFD", "TQFE", "TQTY", "SPEQ", "EQDP",
                      "TQDP"},
}

INDEX_CORE = ["IMOEX", "IMOEX2", "RTSI", "MOEXBC", "MOEX10", "MCXSM", "RGBI", "RGBITR", "RUCBITR", "RUCBICP",
              "RUGBICP", "RVI", "MOEXREPO", "MOEXREPO1W", "RUSFAR", "RUSFAR1W", "RUSFARCNY", "MOEXOG", "MOEXEU",
              "MOEXTL", "MOEXMM", "MOEXFN", "MOEXCN", "MOEXCH", "MOEXTN", "MOEXIT", "MOEXRE", "MCFTR", "MCFTRR",
              "MESMTR", "RTSOG", "RTSFN", "MREDC", "MOEXINN", "MRBC", "RUCBTRNS", "RUGBITR1Y", "RUGBITR10Y",
              "RUABITR", "CREI"]
SELT_T1 = ["USD000UTSTOM", "USD000000TOD", "EUR_RUB__TOM", "EUR_RUB__TOD", "CNYRUB_TOM", "CNY000000TOD",
           "EURUSD000TOM", "GLDRUB_TOM", "SLVRUB_TOM", "HKDRUB_TOM", "KZTRUB_TOM", "TRYRUB_TOM", "BYNRUB_TOM"]
FORTS_T1_ASSETS = ["Si", "CR", "CNY", "BR", "MIX", "MX", "GOLD", "GD", "NG", "RTS", "RI", "MXI", "MM", "SILV", "SV",
                   "Eu", "ED", "USDRUBF", "CNYRUBF", "IMOEXF", "GLDRUBF", "EURRUBF", "GAZR", "GZ", "SBRF", "SR",
                   "RGBI", "LKOH", "LK", "VTBR", "VB", "ROSN", "RN", "GMKN", "GK", "MGNT", "MN", "PLZL", "PZ"]


def _listing(ctx: Ctx, engine: str, market: str):
    f = ctx.paths.lake / "listing" / f"engine={engine}" / f"market={market}" / "listing.parquet"
    if not f.exists():
        raise RuntimeError(f"listing {engine}/{market} not collected yet (run dataset 'listing' first)")
    return duckdb.sql(f"SELECT * FROM read_parquet('{f.as_posix()}')").pl()


def shares_liquid(ctx: Ctx, top_n: int = 150) -> list[tuple[str, int]]:
    """(secid, best rank) for the union over years of the top-N shares by order-book value (totals, MRKT)."""
    glob = (ctx.paths.lake / "totals").as_posix() + "/**/*.parquet"
    shares = (ctx.paths.lake / "listing" / "engine=stock" / "market=shares" / "listing.parquet").as_posix()
    # totals cover the whole stock market (bonds too): keep securities of the shares market only
    q = f"""
        WITH s AS (SELECT DISTINCT secid FROM read_parquet('{shares}')),
             v AS (SELECT secid, year(tradedate) y, sum(value) val FROM read_parquet('{glob}')
                   WHERE boardid = 'MRKT' AND secid IN (SELECT secid FROM s) GROUP BY 1, 2),
             r AS (SELECT secid, y, row_number() OVER (PARTITION BY y ORDER BY val DESC) rk FROM v)
        SELECT secid, min(rk) best FROM r WHERE rk <= {top_n} GROUP BY 1 ORDER BY best, secid"""
    return [(s, int(b)) for s, b in duckdb.sql(q).fetchall()]


@register
class Candles(Dataset):
    name = "candles"
    lane = "iss"
    description = "official ISS candles per security, interval and year"

    async def plan(self, ctx: Ctx, universe: str = "shares_t1", intervals: list[int] | None = None,
                   top_n: int = 150, only: list[str] | None = None, **_) -> list[Task]:
        """only: keep a security only if its secid or 'board:secid' is listed (e.g. RUSFAR*RT 1-min candles)."""
        engine, market, by_board, band = UNIVERSES[universe]
        only_set = set(only or [])
        intervals = intervals or ([1] if universe.endswith(("t1", "core")) else [60, 24])
        lst = _listing(ctx, engine, market)
        rank: dict[str, int] = {}
        if universe == "shares_t1":
            rank = dict(shares_liquid(ctx, top_n))
        elif universe == "index_core":
            rank = {s: i for i, s in enumerate(INDEX_CORE)}
        elif universe == "selt_t1":
            rank = {s: i for i, s in enumerate(SELT_T1)}
        rows = lst.to_dicts()
        # one range per (secid[, board]): union of the boards' history ranges
        spans: dict[tuple[str, str], list[dt.date]] = {}
        for r in rows:
            secid, board = r.get("secid"), (r.get("boardid") if by_board else "ALL")
            if not secid or r.get("history_from") is None:
                continue
            if rank and secid not in rank:
                continue
            if universe in BOARD_SETS and r.get("boardid") not in BOARD_SETS[universe]:
                continue
            if only_set and secid not in only_set and f"{r.get('boardid')}:{secid}" not in only_set:
                continue
            if universe == "forts_t1" and not any(secid.startswith(a) for a in FORTS_T1_ASSETS):
                continue
            lo, hi = r["history_from"], r.get("history_till") or today_msk()
            k = (secid, board)
            if k in spans:
                spans[k] = [min(spans[k][0], lo), max(spans[k][1], hi)]
            else:
                spans[k] = [lo, hi]
        out = []
        today = today_msk()
        for (secid, board), (lo, hi) in spans.items():
            for iv in intervals:
                y0 = max(lo.year, INTRADAY_FROM.get(iv, 1990))
                for y in range(min(hi.year, today.year), y0 - 1, -1):
                    pr = band + rank.get(secid, 50000) * 1e3 + (2100 - y) * 10 + {1: 0, 10: 1, 60: 2}.get(iv, 3)
                    out.append(self.task(f"{engine}/{market}/{board}/{secid}/{iv}/{y}", pr, engine=engine,
                                         market=market, board=None if board == "ALL" else board, secid=secid,
                                         interval=iv, year=y))
        return out

    async def run(self, ctx: Ctx, task: Task) -> int:
        p = task.p
        board = f"/boards/{p['board']}" if p.get("board") else ""
        path = f"/engines/{p['engine']}/markets/{p['market']}{board}/securities/{p['secid']}/candles"
        y = p["year"]
        out_file = lake_file(ctx.paths, "candles", f"interval={p['interval']}", f"engine={p['engine']}",
                             f"market={p['market']}", f"board={p.get('board') or 'ALL'}", f"secid={p['secid']}",
                             name=str(y))
        start, keep = dt.date(y, 1, 1), None
        # full_fetched_at = when the whole year was last fetched (a tail refresh keeps it): the split check must
        # compare split dates with THIS, not with fetched_at, which every tail refresh renews
        full_fetched_at = dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds")
        if TAIL_REFRESH and out_file.exists() and not p.get("full") and p["interval"] in (1, 10, 60, 24):
            prev_meta = read_meta(out_file)
            full_fetched_at = prev_meta.get("full_fetched_at") or prev_meta.get("fetched_at") or full_fetched_at
            # tail refresh: keep stored bars before (last stored bar - 3 days), re-fetch the rest of the year.
            # full=true re-fetches the year (needed after a split: ISS rewrites past candles)
            stored = pq.read_table(out_file, partitioning=None)   # no hive columns from the path
            begins = [v for v in stored.column("begin").to_pylist() if v is not None]
            if begins:
                start = max(start, (max(begins) - dt.timedelta(days=3)).date())
                keep = stored.filter(pc.less(stored.column("begin"),
                                             pa.scalar(dt.datetime.combine(start, dt.time()), pa.timestamp("ms"))))
        t = await pages_short(ctx, "iss", path, {"interval": p["interval"], "from": start.isoformat(),
                                                 "till": f"{y}-12-31"}, "candles", PAGE)
        if t.num_rows and "begin" in t.column_names:
            years = {v.year for v in t.column("begin").to_pylist() if v is not None}
            if years - {y, y - 1}:          # weekly/quarterly bars may start in the previous year
                raise IncompleteData(f"{path} year {y}: bars from years {sorted(years)}")
        if keep is not None and keep.num_rows:
            t = concat([keep.replace_schema_metadata(None), t])
        if not t.num_rows:
            return 0
        write_parquet(out_file, t, {"dataset": self.name, "key": task.key, "src": path, "interval": p["interval"],
                                    "full_fetched_at": full_fetched_at})
        return t.num_rows
