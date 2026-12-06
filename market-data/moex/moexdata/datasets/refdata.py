"""Reference / master data (lane iss; phase 0 unless noted). Docs: moex_data/docs/datasets/refdata.md.

Lake layout: every logical table is its own top-level lake directory `ref_<table>` (the catalog makes one view per
directory and finds splits / changeover / series / dailytable / cards by their columns -- a shared directory would
union unrelated tables into one view).

Datasets
  refdata             small snapshots, one task per item, files overwritten (dated raw JSON copy in raw/iss/refdata):
                        index            /iss/index                  -> ref_index_{engines|markets|boards|boardgroups|
                                                                        durations|securitytypes|securitygroups|
                                                                        securitycollections}/index_{same}.parquet
                        engine/{e}       /iss/engines/{e}, /iss/engines/{e}/markets, /iss/engines/{e}/markets/{m}
                                         -> ref_{timetable|dailytable|session_schedule|session_schedule_types|markets|
                                            boards|boardgroups|columns}/engine={e}/{table}.parquet
                        changeover       /iss/history/engines/stock/markets/shares/securities/changeover -> ref_changeover
                        splits           /iss/statistics/engines/stock/splits                  -> ref_splits
                        series/forts     /iss/statistics/engines/futures/markets/forts/series?show_expired=1
                                                                                               -> ref_futures_series
                        series/options   /iss/statistics/engines/futures/markets/options/series?show_expired=1
                                                                                               -> ref_options_series
                        sessions         /iss/history/engines/{e}/markets/{m}/sessions (has_tradingsession) -> ref_sessions
                        market_dates     /iss/history/engines/{e}/markets/{m}/dates (has_history) -> ref_market_dates
  ref_cards           /iss/securities/{secid}?iss.only=description,boards for every secid of the lake `listing`
                      (+ FORTS series). One task = one bucket (crc32(secid) % nb inside a group); the run fetches only
                      the bucket's missing (or stale: refresh=live|all) cards and merges them into the bucket files
                        ref_cards_{description|boards|fetched}/grp={g}/b{NNN}.parquet
                      (progress is flushed even when the task fails, so a retry fetches only the rest). Per-card HTML/404
                      is recorded in `error` and re-asked at every plan; empty cards are re-asked after 30 days; an
                      inconsistent card does not block the rest of its bucket; 3 failures in a row = service problem
                      (IncompleteData). Secids that change group move; secids that leave the listing keep their card.
                      groups shares/bonds/index/selt -> phase 0, forts/other -> phase 7 (BACKFILL_PLAN E4), options -> 8.
  ref_emitters        /iss/emitters/{id} for every EMITTER_ID found in the cards -> ref_emitters/b{NN}.parquet
                      (same error / empty / breaker rules; emitters no longer referenced are kept)
  ref_dividends       /iss/securities/{secid}/dividends -- answers with the card (no `dividends` block, anon and
                      token, re-checked 2026-09-26); plan() probes it and plans nothing while it is broken.
  ref_turnovers       /iss/turnovers?date=D + /iss/engines/{e}/turnovers?date=D for every engine active that day;
                      one task per month since 2012-01-16 (first day ISS has) -> ref_turnovers/year={Y}/{YYYY-MM}.parquet
                      (an empty day that ref_capitalization knows as a trading day, an empty engine-level answer of an
                      engine the exchange row shows as active, or a month without any row, is retried twice, then
                      accepted as a source gap: task note + `gaps` in the file metadata)
  ref_capitalization  /iss/statistics/engines/stock/capitalization?date=D; one task per month since 2011-12-19
                      -> ref_capitalization/year={Y}/{YYYY-MM}.parquet
                      (both: the file metadata records the covered days `from`..`till`; a re-run keeps the previous
                      file's rows that the new answer lacks, so the lake never loses a collected day)

Refresh = re-plan. State.add keeps done tasks done, so plan() itself requeues its done/failed tasks that have work
again (snapshots: always; cards/emitters: buckets with missing/stale entries; by-date sets: months whose file does not
cover [month start or start, month end or yesterday] yet, plus the `recent` newest months on request).
"""
from __future__ import annotations

import datetime as dt
import json
import logging
import zlib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

import duckdb
import pyarrow as pa
import pyarrow.compute as pc
import pyarrow.parquet as pq

from ..blocks import block_table, concat
from ..http import AccessDenied, NotFound
from ..state import Task
from ..store import lake_file, read_meta, write_parquet, write_raw_json
from .base import Ctx, Dataset, IncompleteData, get_retry_empty, month_days, months, register, today_msk

log = logging.getLogger("moexdata.refdata")

P = 1e9                                  # priority = phase * P + order inside the phase (BACKFILL_PLAN §4)
ENGINES = ["stock", "state", "currency", "futures", "commodity", "interventions", "offboard", "agro", "otc",
           "quotes", "money"]            # fallback when /iss/index is unavailable at plan time
INDEX_BLOCKS = ["engines", "markets", "boards", "boardgroups", "durations", "securitytypes", "securitygroups",
                "securitycollections"]
# per-engine tables (the `engine` block itself is only validated: it repeats the /iss/index engines row)
ENGINE_TABLES = ["timetable", "dailytable", "session_schedule", "session_schedule_types", "markets", "boards",
                 "boardgroups", "columns"]
APPEND_ONLY = {"dailytable": 0.9}        # table -> min share of the previous snapshot's rows (else IncompleteData)
FIRST_DAY = dt.date(2011, 12, 19)        # capitalization starts here (2011-12-16: null row)
TURNOVERS_FIRST = dt.date(2012, 1, 16)   # /iss/turnovers: empty on 2011-12-16/19/20, 2012-01-10..13, data from 01-16
SUSPECT_TRIES = 3                        # a failed completeness check is retried twice, then accepted with a note
TS_UTC = pa.timestamp("ms", tz="UTC")


def ref_path(paths, table: str, *parts: str, name: str | None = None) -> Path:
    """lake/ref_<table>/<parts>/<name or table>.parquet -- one top-level lake directory per logical table."""
    return lake_file(paths, f"ref_{table}", *parts, name=name or table)


# ── small helpers ───────────────────────────────────────────────────────────────────────────────────────────────────
def _rows(doc: dict, block: str) -> list[dict]:
    """Rows of a block as dicts with lower-case keys (ISS mixes NAME / name between endpoints)."""
    b = doc.get(block)
    if not isinstance(b, dict):
        return []
    cols = [c.lower() for c in b.get("columns", [])]
    return [dict(zip(cols, r)) for r in b.get("data", [])]


def _raw(doc: dict) -> dict:
    return {k: v for k, v in doc.items() if not k.startswith("_")}


def _const(table: pa.Table, pos: int, name: str, value, typ: pa.DataType) -> pa.Table:
    return table.add_column(pos, name, pa.array([value] * table.num_rows, type=typ))


def _read(path: Path) -> pa.Table | None:
    if not path.exists():
        return None
    return pq.read_table(path).replace_schema_metadata(None)


def _write(path: Path, table: pa.Table, meta: dict) -> int:
    """Write a non-empty table; an empty result removes a stale file instead of writing an empty one."""
    return write_parquet(path, table, meta, skip_empty=True)


def _guard_shrink(path: Path, new_rows: int, what: str, ratio: float = 0.9) -> None:
    """Append-only snapshots (changeover, splits, series) must not lose rows: a short answer is retried."""
    if path.exists():
        old = pq.read_metadata(path).num_rows
        if new_rows < ratio * old:
            raise IncompleteData(f"{what}: {new_rows} rows < {ratio:.0%} of the previous snapshot ({old})")


def _utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0)


def _bucket(key: str, nb: int) -> int:
    return zlib.crc32(key.encode("utf-8")) % nb


def _in(table: pa.Table, col: str, values) -> pa.Table:
    vals = list(values)
    typ = table.schema.field(col).type
    return table.filter(pc.is_in(table.column(col), value_set=pa.array(vals, type=typ)))


REFRESH_RANK = {"missing": 0, "stale": 1, "live": 1, "all": 2}


def _stronger(prev: dict, new: dict) -> bool:
    """True if a pending task's refresh params ask for more than the new ones (all > live|stale > missing; the same
    mode with a smaller max_age_days re-asks more items)."""
    a, b = REFRESH_RANK.get(prev.get("refresh"), -1), REFRESH_RANK.get(new.get("refresh"), -1)
    if a != b:
        return a > b
    return a >= 1 and float(prev.get("max_age_days") or 0) < float(new.get("max_age_days") or 0)


def _refresh(ctx: Ctx, dataset: str, tasks: list[Task]) -> list[Task]:
    """Make re-planning a refresh: existing done/failed tasks go back to pending and existing pending ones get the
    new params (State.add alone keeps done tasks done and never updates params). Running tasks are left alone.
    New keys are left to the caller's State.add (so the CLI still reports them as new).
    requeue_with changes status and params in ONE transaction: with requeue() + add() a lane running on the same
    root could claim the task in between and run it with the old params (e.g. a weekly refresh=live bucket run as
    refresh=missing -> nothing fetched, refresh silently lost). For the same reason a pending task keeps its refresh
    mode when the new plan asks for less (a daily refresh=missing plan must not downgrade a weekly refresh=live or an
    event refresh=all bucket that has not run yet)."""
    old = [t for t in tasks if ctx.state.count(dataset=dataset, key=t.key)]
    for t in old:
        if "refresh" not in t.p:
            continue
        row = ctx.state.db.execute("SELECT params FROM tasks WHERE dataset=? AND key=? AND status='pending'",
                                   (dataset, t.key)).fetchone()
        prev = json.loads(row[0]) if row else {}
        if _stronger(prev, t.p):
            t.params = {**t.p, "refresh": prev["refresh"], "max_age_days": prev.get("max_age_days")}
    if old:
        ctx.state.requeue_with(old)
        ctx.state.add(old, replace_pending=True)
    return tasks


def _glob(root: Path, pattern: str) -> list[str]:
    return sorted(p.as_posix() for p in root.glob(pattern)) if root.exists() else []


def _query(sql: str) -> list[tuple]:
    con = duckdb.connect()
    try:
        return con.execute(sql).fetchall()
    finally:
        con.close()


def _sql_list(files: list[str]) -> str:
    return "[" + ", ".join("'" + f.replace("'", "''") + "'" for f in files) + "]"


def _old_markets(path: Path, cols: tuple[str, ...]) -> set[tuple]:
    """Distinct values of `cols` in the previous snapshot file (empty set if there is none)."""
    if not path.exists():
        return set()
    t = pq.read_table(path, columns=[c for c in cols if c in pq.read_schema(path).names])
    if t.num_columns != len(cols):
        return set()
    return set(zip(*(t.column(c).to_pylist() for c in cols)))


def _as_list(v) -> list[str] | None:
    """A list option given as a JSON list or as a plain / comma-separated string (`-o groups=forts,other`: Windows
    PowerShell 5.1 strips the double quotes of `-o groups=["forts"]` before Python sees them)."""
    if v is None or isinstance(v, list):
        return v
    return [x.strip().strip("'\"") for x in str(v).strip("[]").split(",") if x.strip().strip("'\"")] or None


# ══ refdata: small snapshots ═══════════════════════════════════════════════════════════════════════════════════════
@register
class RefData(Dataset):
    name = "refdata"
    lane = "iss"
    description = "ISS dictionaries, engines/calendars, markets/boards, changeover, splits, series, sessions, dates"

    async def plan(self, ctx: Ctx, items: list[str] | None = None, markets: list[str] | None = None,
                   refresh: bool = True, **_) -> list[Task]:
        items, markets = _as_list(items), _as_list(markets)
        engines, hist, sess = list(ENGINES), [], []
        try:
            doc = await ctx.get("iss", "/index", {"iss.only": "engines,markets"})
            engines = [r["name"] for r in _rows(doc, "engines")] or engines
            for r in _rows(doc, "markets"):
                em = f"{r['trade_engine_name']}/{r['market_name']}"
                if r.get("has_history"):
                    hist.append(em)
                if r.get("has_tradingsession"):
                    sess.append(em)
        except Exception as e:  # the plan still works with the static engine list
            ctx.extra.setdefault("plan_errors", []).append(f"refdata: /iss/index failed ({e}); static engine list")
        if markets:
            hist = [m for m in hist if m in markets]
            sess = [m for m in sess if m in markets]
        tasks = [self.task("index", 0, item="index")]
        tasks += [self.task(f"engine/{e}", 1 + i, item="engine", engine=e) for i, e in enumerate(engines)]
        tasks += [self.task("changeover", 20, item="changeover"), self.task("splits", 21, item="splits"),
                  self.task("series/forts", 22, item="series", market="forts"),
                  self.task("series/options", 23, item="series", market="options")]
        # the per-market snapshots are overwritten: plan them only with the full market list of /iss/index (a short
        # static fallback list would silently drop ~35 markets from ref_market_dates); the next plan catches up
        for key, prio, lst in (("sessions", 24, sess), ("market_dates", 25, hist)):
            if lst:
                tasks.append(self.task(key, prio, item=key, markets=lst))
            elif not markets:
                ctx.extra.setdefault("plan_errors", []).append(f"refdata: {key} not planned (no market list)")
        if items:
            tasks = [t for t in tasks if t.key in items or t.p["item"] in items]
        return _refresh(ctx, self.name, tasks) if refresh else tasks

    async def run(self, ctx: Ctx, task: Task) -> int:
        fn = {"index": self._index, "engine": self._engine, "changeover": self._changeover, "splits": self._splits,
              "series": self._series, "sessions": self._sessions, "market_dates": self._market_dates}
        return await fn[task.p["item"]](ctx, task)

    # -- helpers -------------------------------------------------------------------------------------------------
    def _meta(self, task: Task, src: str, **kw) -> dict:
        return {"dataset": self.name, "key": task.key, "src": src, **kw}

    def _file(self, ctx: Ctx, table: str, *parts: str) -> Path:
        return ref_path(ctx.paths, table, *parts)

    def _raw_copy(self, ctx: Ctx, task: Task, doc) -> None:
        write_raw_json(ctx.paths, "iss", f"refdata/{task.key}/{today_msk().isoformat()}", doc)

    # -- items ---------------------------------------------------------------------------------------------------
    async def _index(self, ctx: Ctx, task: Task) -> int:
        doc = await ctx.get("iss", "/index")
        missing = [b for b in ("engines", "markets", "boards", "boardgroups") if not _rows(doc, b)]
        if missing:
            raise IncompleteData(f"/iss/index without blocks {missing}")
        n = 0
        for b in INDEX_BLOCKS:
            n += _write(self._file(ctx, f"index_{b}"), block_table(doc, b), self._meta(task, "/iss/index", block=b))
        self._raw_copy(ctx, task, _raw(doc))
        return n

    async def _engine(self, ctx: Ctx, task: Task) -> int:
        e = task.p["engine"]
        raw: dict[str, dict] = {}
        doc = await ctx.get("iss", f"/engines/{e}")
        eng = _rows(doc, "engine")
        if len(eng) != 1 or eng[0].get("name") != e:
            raise IncompleteData(f"/iss/engines/{e}: unexpected engine block {eng}")
        raw[f"/engines/{e}"] = _raw(doc)
        out: dict[str, list[pa.Table]] = {t: [] for t in ENGINE_TABLES}
        for blk, tbl in (("timetable", "timetable"), ("dailytable", "dailytable"),
                         ("session_schedule", "session_schedule"),
                         ("session_schedule.types", "session_schedule_types")):
            out[tbl].append(block_table(doc, blk))
        dm = await ctx.get("iss", f"/engines/{e}/markets")
        if "markets" not in dm:
            raise IncompleteData(f"/iss/engines/{e}/markets without a markets block")
        raw[f"/engines/{e}/markets"] = _raw(dm)
        out["markets"].append(block_table(dm, "markets"))
        skipped = []
        for r in _rows(dm, "markets"):
            m = r.get("name")
            path = f"/engines/{e}/markets/{m}"
            try:
                d = await ctx.get("iss", path)
            except (AccessDenied, NotFound) as ex:        # e.g. engine money: subscribers only
                skipped.append(f"{m}: {type(ex).__name__}")
                continue
            raw[path] = _raw(d)
            if "boards" not in d:
                raise IncompleteData(f"{path}: no boards block")
            for blk, val in d.items():
                if blk.startswith("_") or blk.endswith(".cursor") or not isinstance(val, dict):
                    continue
                t = block_table(d, blk)
                if not t.num_columns:
                    continue
                t = _const(t, 0, "market", m, pa.string())
                if blk in ("boards", "boardgroups"):
                    out[blk].append(t)
                else:                                     # column dictionaries: securities, marketdata, history...
                    out["columns"].append(_const(t, 1, "block", blk, pa.string()))
        if skipped:
            # money: subscriber-only markets never had boards -> skipped for good. A market that HAD boards in the
            # previous snapshot and now answers HTML/404 is a service problem: retry instead of dropping its boards /
            # column dictionaries from the overwritten snapshot.
            had = {m for (m,) in _old_markets(self._file(ctx, "boards", f"engine={e}"), ("market",))}
            lost = [s for s in skipped if s.split(":", 1)[0] in had]
            if lost:
                raise IncompleteData(f"/iss/engines/{e}: markets {lost} failed but are in the previous snapshot")
        tables = {tbl: concat(parts) for tbl, parts in out.items()}
        for tbl, ratio in APPEND_ONLY.items():        # a short answer must not overwrite a longer history
            _guard_shrink(self._file(ctx, tbl, f"engine={e}"), tables[tbl].num_rows, f"/iss/engines/{e} {tbl}", ratio)
        n = 0
        for tbl, table in tables.items():
            n += _write(self._file(ctx, tbl, f"engine={e}"), table,
                        self._meta(task, f"/iss/engines/{e}", table=tbl, skipped=skipped))
        self._raw_copy(ctx, task, raw)
        if skipped:
            ctx.extra["note"] = f"skipped markets {skipped}"
        return n

    async def _single(self, ctx: Ctx, task: Task, path: str, params: dict, block: str, table: str,
                      min_rows: int) -> int:
        doc = await get_retry_empty(ctx, "iss", path, params, block)
        if block not in doc:     # unknown path tails fall back to a parent resource (ISS_API §11.2)
            raise IncompleteData(f"{path}: no '{block}' block (got {[k for k in doc if not k.startswith('_')]})")
        t = block_table(doc, block)
        if t.num_rows < min_rows:
            raise IncompleteData(f"{path}: {t.num_rows} rows < {min_rows}")
        f = self._file(ctx, table)
        _guard_shrink(f, t.num_rows, path)
        self._raw_copy(ctx, task, _raw(doc))
        return _write(f, t, self._meta(task, path, params=params))

    async def _changeover(self, ctx: Ctx, task: Task) -> int:
        return await self._single(ctx, task, "/history/engines/stock/markets/shares/securities/changeover", {},
                                  "changeover", "changeover", 100)

    async def _splits(self, ctx: Ctx, task: Task) -> int:
        return await self._single(ctx, task, "/statistics/engines/stock/splits", {}, "splits", "splits", 10)

    async def _series(self, ctx: Ctx, task: Task) -> int:
        m = task.p["market"]
        table = {"forts": "futures_series", "options": "options_series"}[m]
        return await self._single(ctx, task, f"/statistics/engines/futures/markets/{m}/series",
                                  {"show_expired": 1}, "series", table, 1000)

    async def _per_market(self, ctx: Ctx, task: Task, suffix: str, block: str, table: str) -> int:
        parts, raw, skipped = [], {}, []
        markets = task.p.get("markets") or []
        for em in markets:
            e, m = em.split("/", 1)
            path = f"/history/engines/{e}/markets/{m}/{suffix}"
            try:
                doc = await ctx.get("iss", path)
            except (AccessDenied, NotFound) as ex:
                skipped.append(f"{em}: {type(ex).__name__}")
                continue
            raw[path] = _raw(doc)
            t = block_table(doc, block)
            if not t.num_rows:
                skipped.append(f"{em}: no {block} rows")
                continue
            parts.append(_const(_const(t, 0, "engine", e, pa.string()), 1, "market", m, pa.string()))
        out = concat(parts)
        if markets and not out.num_rows:
            raise IncompleteData(f"{table}: nothing for any of {len(markets)} markets ({skipped[:5]})")
        if skipped:      # 404 of currency/selt, futures/forts sessions is permanent; losing a market that had rows is not
            had = {f"{e}/{m}" for e, m in _old_markets(self._file(ctx, table), ("engine", "market"))}
            lost = [s for s in skipped if s.split(":", 1)[0] in had]
            if lost:
                raise IncompleteData(f"{table}: markets {lost} failed but are in the previous snapshot")
        if table == "market_dates" and out.num_rows:
            bad = [r for r in out.to_pylist() if r.get("from") and r.get("till") and r["from"] > r["till"]]
            if bad:
                raise IncompleteData(f"market_dates: from > till in {bad[:3]}")
        self._raw_copy(ctx, task, raw)
        if skipped:
            ctx.extra["note"] = f"skipped {skipped}"
        return _write(self._file(ctx, table), out,
                      self._meta(task, f"/iss/history/engines/{{e}}/markets/{{m}}/{suffix}", skipped=skipped))

    async def _sessions(self, ctx: Ctx, task: Task) -> int:
        return await self._per_market(ctx, task, "sessions", "trading_sessions", "sessions")

    async def _market_dates(self, ctx: Ctx, task: Task) -> int:
        return await self._per_market(ctx, task, "dates", "dates", "market_dates")


# ══ ref_cards: /iss/securities/{secid} for the whole listing universe ══════════════════════════════════════════════
# group -> (listing markets, number of buckets, priority base). A secid belongs to the first group whose markets list
# it; any other listing market (ccp, repo, ndm, gcc, deposit, ...) -> 'other' (must stay last). Bucket counts are
# fixed (~90-140 cards per bucket on the 2026-09-26 listing), so a secid's file never moves unless its group changes.
# 'options' (futures/options listing: 985 811 option instruments = ~55 h of requests) is deferred (phase 8): it is left
# out of the universe unless planned explicitly with groups=["options"]; the option series cover their terms.
CARD_GROUPS: dict[str, tuple[list[str] | None, int, float]] = {
    "shares": (["stock/shares", "otc/shares", "stock/foreignshares"], 32, 0 * P + 1e6),
    "bonds": (["stock/bonds", "state/bonds"], 96, 0 * P + 1.1e6),
    "index": (["stock/index", "currency/index", "currency/otcindices", "state/index"], 8, 0 * P + 1.2e6),
    "selt": (["currency/selt"], 4, 0 * P + 1.3e6),
    "forts": (["futures/forts"], 96, 7 * P + 1e6),
    "options": (["futures/options"], 8192, 8 * P),
    "other": (None, 48, 7 * P + 1.1e6),
}
DEFAULT_GROUPS = [g for g in CARD_GROUPS if g != "options"]
ALIVE_DAYS = 45            # a card is "live" (may still change) if the secid traded/was listed in the last 45 days
CARD_TABLES = ("description", "boards", "fetched")
EMPTY_RETRY_DAYS = 30      # an empty card / unknown emitter of a listed id is re-asked monthly (false empty answers)
BREAKER = 3                # this many consecutive per-item failures (HTML/404/inconsistent) = service problem: retry


@dataclass(frozen=True, slots=True)
class _Sec:
    grp: str
    alive: bool


@dataclass(frozen=True, slots=True)
class _Got:
    """What the lake holds for one card / emitter: when it was fetched, the per-item error, whether it was empty."""
    at: dt.datetime | None
    error: str | None = None
    empty: bool = False


def _got_map(t: pa.Table | None, key: str, empty_col: str) -> dict:
    """key -> _Got from a ref_cards_fetched / ref_emitters table (older files may lack error / empty columns)."""
    if t is None or not t.num_rows:
        return {}
    names = t.column_names
    n = t.num_rows
    err = t.column("error").to_pylist() if "error" in names else [None] * n
    if empty_col == "n_description" and empty_col in names:
        empty = [not x for x in t.column(empty_col).to_pylist()]
    elif empty_col == "found" and empty_col in names:
        empty = [x is False for x in t.column(empty_col).to_pylist()]
    else:
        empty = [False] * n
    return {k: _Got(a, e, bool(z)) for k, a, e, z in zip(t.column(key).to_pylist(), t.column("fetched_at").to_pylist(),
                                                          err, empty)}


def _needs_fetch(got: _Got | None, alive: bool, refresh: str, max_age_days: float, now: dt.datetime) -> bool:
    """missing: never fetched, a recorded per-item error (HTML/404: re-asked at every plan -- ISS answers an unknown
    secid/emitter with empty blocks, so an error is a service problem, not a property of the item), or an empty answer
    older than EMPTY_RETRY_DAYS; live: + alive items older than max_age_days; all|stale: + every item older than
    max_age_days (<= 0: everything)."""
    if got is None or got.error or (got.empty and _stale(got.at, EMPTY_RETRY_DAYS, now)):
        return True
    if refresh in ("all", "stale"):
        return max_age_days <= 0 or _stale(got.at, max_age_days, now)
    if refresh == "live":
        return alive and _stale(got.at, max_age_days, now)
    return False


_UNI_CACHE: dict = {}


def _group_of(markets: set[str]) -> str:
    for g, (mk, _, _) in CARD_GROUPS.items():
        if mk and markets.intersection(mk):
            return g
    return "other"


def card_universe(paths, with_options: bool = False) -> dict[str, _Sec]:
    """secid -> (group, alive) from lake/listing (+ lake/ref_futures_series). Cached per file mtimes."""
    files = _glob(paths.lake / "listing", "engine=*/market=*/listing.parquet")
    series = ref_path(paths, "futures_series")
    stamp = tuple((f, Path(f).stat().st_mtime_ns) for f in files) + (
        (series.as_posix(), series.stat().st_mtime_ns) if series.exists() else ())
    hit = _UNI_CACHE.get(with_options)
    if hit and hit[0] == stamp:
        return hit[1]
    if not files:
        raise RuntimeError("dataset 'listing' is not collected yet (lake/listing is empty): run it first")
    cut = (today_msk() - dt.timedelta(days=ALIVE_DAYS)).isoformat()
    skip = "" if with_options else "AND NOT (engine = 'futures' AND market = 'options')"
    rows = _query(f"""
        SELECT secid, list(DISTINCT engine || '/' || market), max(history_till) >= DATE '{cut}'
        FROM read_parquet({_sql_list(files)}, hive_partitioning = true, union_by_name = true)
        WHERE secid IS NOT NULL AND secid <> '' {skip} GROUP BY secid""")
    uni = {s: _Sec(_group_of(set(ms)), bool(alive)) for s, ms, alive in rows}
    if series.exists():
        for s, alive in _query(f"""
                SELECT secid, bool_or(is_traded = 1 OR expiration_date >= DATE '{cut}')
                FROM read_parquet('{series.as_posix()}') WHERE secid IS NOT NULL AND secid <> '' GROUP BY 1"""):
            if s not in uni:
                uni[s] = _Sec("forts", bool(alive))
    _UNI_CACHE[with_options] = (stamp, uni)
    return uni


def _card_path(paths, table: str, grp: str, b: int) -> Path:
    return ref_path(paths, f"cards_{table}", f"grp={grp}", name=f"b{b:03d}")


def _fetched_index(paths) -> dict[tuple[str, int], dict[str, _Got]]:
    """(grp, bucket) -> {secid: _Got} from all ref_cards_fetched files."""
    files = _glob(paths.lake / "ref_cards_fetched", "grp=*/b*.parquet")
    out: dict[tuple[str, int], dict[str, _Got]] = {}
    for f in files:
        p = Path(f)
        key = (p.parent.name.split("=", 1)[1], int(p.stem[1:]))
        out[key] = _got_map(_read(p), "secid", "n_description")
    return out


def _stale(fetched_at: dt.datetime | None, max_age_days: float, now: dt.datetime) -> bool:
    return fetched_at is None or (now - fetched_at) > dt.timedelta(days=max_age_days)


def _card_todo(assigned: dict[str, _Sec], fetched: dict[str, _Got], refresh: str, max_age_days: float,
               now: dt.datetime) -> list[str]:
    return sorted(s for s, info in assigned.items()
                  if _needs_fetch(fetched.get(s), info.alive, refresh, max_age_days, now))


def _movers(held, uni: dict[str, _Sec], g: str, b: int, nb: int) -> set[str]:
    """Secids held in bucket (g, b) that the universe now puts into another group/bucket (moved there, dropped here).
    Secids that left the universe altogether are KEPT: the listing names everything that ever had history, so a
    missing secid almost always means an incomplete listing file, and deleting cards would cost a full re-fetch."""
    return {s for s in held if s in uni and (uni[s].grp != g or _bucket(s, nb) != b)}


@register
class RefCards(Dataset):
    name = "ref_cards"
    lane = "iss"
    description = "security cards (description + boards) for every listed secid, bucketed; phase 0/7"

    async def plan(self, ctx: Ctx, groups: list[str] | None = None, refresh: str = "missing",
                   max_age_days: float | None = None, **_) -> list[Task]:
        """refresh: missing (default: secids without a card) | live (+ cards of alive secids older than
        max_age_days, default 6) | all (every card older than max_age_days, default 0 = everything)."""
        if refresh not in ("missing", "live", "all"):
            raise ValueError(f"refresh must be missing|live|all, not {refresh}")
        groups = _as_list(groups) or DEFAULT_GROUPS
        unknown = set(groups) - set(CARD_GROUPS)
        if unknown:
            raise ValueError(f"unknown card groups {sorted(unknown)}; known {list(CARD_GROUPS)}")
        max_age = float(max_age_days if max_age_days is not None else (0 if refresh == "all" else 6))
        uni = card_universe(ctx.paths, with_options="options" in groups)
        have = _fetched_index(ctx.paths)
        now = _utcnow()
        by_bucket: dict[tuple[str, int], dict[str, _Sec]] = {}
        for s, info in uni.items():
            if info.grp in groups:
                by_bucket.setdefault((info.grp, _bucket(s, CARD_GROUPS[info.grp][1])), {})[s] = info
        tasks = []
        for g, (_, nb, base) in CARD_GROUPS.items():
            if g not in groups:
                continue
            for b in range(nb):
                assigned = by_bucket.get((g, b), {})
                fetched = have.get((g, b), {})
                todo = _card_todo(assigned, fetched, refresh, max_age, now)
                if todo or _movers(fetched, uni, g, b, nb):     # new/stale/error cards, or secids that changed group
                    tasks.append(self.task(f"{g}/b{b:03d}", base + b, grp=g, bucket=b, nb=nb, refresh=refresh,
                                           max_age_days=max_age, planned=len(todo)))
        return _refresh(ctx, self.name, tasks)

    async def run(self, ctx: Ctx, task: Task) -> int:
        g, b, nb = task.p["grp"], task.p["bucket"], task.p["nb"]
        uni = card_universe(ctx.paths, with_options=(g == "options"))
        assigned = {s: i for s, i in uni.items() if i.grp == g and _bucket(s, nb) == b}
        old = {t: _read(_card_path(ctx.paths, t, g, b)) for t in CARD_TABLES}
        fetched = _got_map(old["fetched"], "secid", "n_description")
        held = set(fetched)
        for t, key in (("description", "secid"), ("boards", "req_secid")):
            if old[t] is not None:
                held |= set(old[t].column(key).to_pylist())
        movers = _movers(held, uni, g, b, nb)
        todo = _card_todo(assigned, fetched, task.p.get("refresh", "missing"),
                          float(task.p.get("max_age_days", 6)), _utcnow())
        new: dict[str, list[pa.Table]] = {t: [] for t in CARD_TABLES}
        raw: dict[str, dict] = {}
        notes: list[str] = []
        done: list[str] = []
        bad: list[str] = []          # inconsistent answers: skipped (the rest of the bucket goes on), task retried
        streak = 0                   # consecutive per-card failures
        try:
            for s in todo:
                path = f"/securities/{quote(s, safe='')}"
                error = None
                try:
                    doc = await get_retry_empty(ctx, "iss", path, {"iss.only": "description,boards"}, "description")
                except (AccessDenied, NotFound) as ex:     # recorded for this secid; re-asked at the next plan
                    doc, error = {"description": None, "boards": None}, f"{type(ex).__name__}: {ex}"[:300]
                problem = None
                if "description" not in doc or "boards" not in doc:
                    problem = f"{path}: blocks {[k for k in doc if not k.startswith('_')]}"
                d, bd = block_table(doc, "description"), block_table(doc, "boards")
                card_secid = next((r["value"] for r in _rows(doc, "description") if r.get("name") == "SECID"), None)
                if card_secid is not None and card_secid.upper() != s.upper():
                    notes.append(f"{s}->{card_secid}")
                if bd.num_rows and problem is None:
                    other = {x for x in bd.column("secid").to_pylist() if x and x.upper() != (card_secid or s).upper()}
                    if other:
                        problem = f"{path}: boards of other secids {sorted(other)[:3]}"
                streak = streak + 1 if (problem or error) else 0
                if streak >= BREAKER:
                    raise IncompleteData(f"{BREAKER} consecutive failed cards (last {s}: {problem or error}): "
                                         f"service problem, retry later")
                if problem:
                    bad.append(problem)
                    continue
                if d.num_rows:
                    new["description"].append(_const(d, 0, "secid", s, pa.string()))
                if bd.num_rows:
                    new["boards"].append(_const(bd, 0, "req_secid", s, pa.string()))
                new["fetched"].append(pa.table({
                    "secid": pa.array([s]), "card_secid": pa.array([card_secid], pa.string()),
                    "n_description": pa.array([d.num_rows], pa.int64()),
                    "n_boards": pa.array([bd.num_rows], pa.int64()),
                    "error": pa.array([error], pa.string()), "fetched_at": pa.array([_utcnow()], TS_UTC)}))
                if error is None:
                    raw[s] = _raw(doc)
                else:
                    notes.append(f"{s}: {error[:60]}")
                done.append(s)
            if bad:          # the good cards are flushed below; the retry re-asks only the inconsistent ones
                raise IncompleteData(f"{len(bad)} inconsistent card(s): {bad[:3]}")
        finally:
            # flush what was fetched even if a later card failed: the retry then fetches only the rest
            written = self._merge(ctx, task, g, b, held, movers, old, new, done, raw)
        if notes:
            ctx.extra["note"] = f"cards: {notes[:5]}"
        return written

    def _merge(self, ctx: Ctx, task: Task, g: str, b: int, held: set[str], movers: set[str], old: dict, new: dict,
               done: list[str], raw: dict) -> int:
        """Bucket files = old rows minus the re-fetched secids and the secids that moved to another group, plus the
        new rows. Secids that left the universe keep their cards (see _movers)."""
        if not done and not movers:
            return old["fetched"].num_rows if old["fetched"] is not None else 0   # nothing to change
        drop = set(done) | movers
        keep = held - drop
        written = 0
        for t, key, sort in (("description", "secid", [("secid", "ascending"), ("sort_order", "ascending")]),
                             ("boards", "req_secid", [("req_secid", "ascending"), ("boardid", "ascending")]),
                             ("fetched", "secid", [("secid", "ascending")])):
            parts = ([_in(old[t], key, keep)] if old[t] is not None else []) + new[t]
            table = concat(parts)
            if table.num_rows:
                table = table.sort_by([c for c in sort if c[0] in table.column_names])
            n = _write(_card_path(ctx.paths, t, g, b), table,
                       {"dataset": self.name, "key": task.key, "src": "/iss/securities/{secid}",
                        "params": {"iss.only": "description,boards"}, "fetched": len(done), "kept": len(keep)})
            if t == "fetched":
                written = n
        if raw:
            write_raw_json(ctx.paths, "iss", f"ref_cards/{today_msk().isoformat()}/{g}_b{b:03d}_"
                                             f"{_utcnow().strftime('%H%M%S')}", raw)
        return written


# ══ ref_emitters ═══════════════════════════════════════════════════════════════════════════════════════════════════
EMITTER_NB = 32


def emitter_ids(paths) -> set[int]:
    files = _glob(paths.lake / "ref_cards_description", "grp=*/b*.parquet")
    if not files:
        return set()
    out = set()
    for (v,) in _query(f"SELECT DISTINCT value FROM read_parquet({_sql_list(files)}, union_by_name = true) "
                       f"WHERE name = 'EMITTER_ID' AND value IS NOT NULL"):
        try:
            out.add(int(str(v).strip()))
        except ValueError:
            pass
    return out


def _emitter_path(paths, b: int) -> Path:
    return ref_path(paths, "emitters", name=f"b{b:02d}")


def _emitter_todo(ids: set[int], fetched: dict[int, _Got], refresh: str, max_age_days: float,
                  now: dt.datetime) -> list[int]:
    return sorted(i for i in ids if _needs_fetch(fetched.get(i), True, refresh, max_age_days, now))


@register
class RefEmitters(Dataset):
    name = "ref_emitters"
    lane = "iss"
    description = "issuers (/iss/emitters/{id}) of every EMITTER_ID found in ref_cards"

    def _fetched(self, paths, b: int) -> tuple[pa.Table | None, dict[int, _Got]]:
        t = _read(_emitter_path(paths, b))
        return t, _got_map(t, "emitter_id", "found")

    async def plan(self, ctx: Ctx, refresh: str = "missing", max_age_days: float | None = None, **_) -> list[Task]:
        """refresh: missing (default) | stale (older than max_age_days, default 30) | all."""
        if refresh not in ("missing", "stale", "all"):
            raise ValueError(f"refresh must be missing|stale|all, not {refresh}")
        max_age = float(max_age_days if max_age_days is not None else (30 if refresh == "stale" else 0))
        ids = emitter_ids(ctx.paths)
        if not ids:
            ctx.extra.setdefault("plan_errors", []).append("ref_emitters: no EMITTER_ID in ref_cards yet")
            return []
        now, tasks = _utcnow(), []
        for b in range(EMITTER_NB):
            mine = {i for i in ids if i % EMITTER_NB == b}
            _, fetched = self._fetched(ctx.paths, b)
            if _emitter_todo(mine, fetched, refresh, max_age, now):
                tasks.append(self.task(f"b{b:02d}", 0 * P + 2e6 + b, bucket=b, refresh=refresh, max_age_days=max_age))
        return _refresh(ctx, self.name, tasks)

    async def run(self, ctx: Ctx, task: Task) -> int:
        """Emitters no longer referenced by any card are kept (nothing is lost if a card changes its EMITTER_ID)."""
        b = task.p["bucket"]
        mine = {i for i in emitter_ids(ctx.paths) if i % EMITTER_NB == b}
        old, fetched = self._fetched(ctx.paths, b)
        todo = _emitter_todo(mine, fetched, task.p.get("refresh", "missing"), float(task.p.get("max_age_days", 0)),
                             _utcnow())
        parts, done, bad, streak = [], [], [], 0
        try:
            for i in todo:
                path = f"/emitters/{i}"
                try:
                    doc = await get_retry_empty(ctx, "iss", path, {"iss.only": "emitter"}, "emitter")
                    error = None
                except (AccessDenied, NotFound) as ex:        # recorded for this id; re-asked at the next plan
                    doc, error = {"emitter": None}, f"{type(ex).__name__}: {ex}"[:300]
                problem = None
                t = block_table(doc, "emitter")
                if "emitter" not in doc:
                    problem = f"{path}: no emitter block"
                elif t.num_rows and t.column("emitter_id").to_pylist() != [i]:
                    problem = f"{path}: answered emitter_id {t.column('emitter_id').to_pylist()[:3]}"
                streak = streak + 1 if (problem or error) else 0
                if streak >= BREAKER:
                    raise IncompleteData(f"{BREAKER} consecutive failed emitters (last {i}: {problem or error}): "
                                         f"service problem, retry later")
                if problem:
                    bad.append(problem)
                    continue
                if t.num_rows:
                    t = t.append_column("found", pa.array([True] * t.num_rows))
                else:
                    t = pa.table({"emitter_id": pa.array([i], pa.int64()), "found": pa.array([False])})
                t = t.append_column("error", pa.array([error] * t.num_rows, pa.string()))
                parts.append(t.append_column("fetched_at", pa.array([_utcnow()] * t.num_rows, TS_UTC)))
                done.append(i)
            if bad:
                raise IncompleteData(f"{len(bad)} inconsistent emitter answer(s): {bad[:3]}")
        finally:                                              # flush progress even when a later id failed
            keep = (set(old.column("emitter_id").to_pylist()) if old is not None else set()) - set(done)
            changed = bool(done)
            written = old.num_rows if old is not None else 0
            if changed:
                table = concat(([_in(old, "emitter_id", keep)] if old is not None else []) + parts)
                if table.num_rows:
                    table = table.sort_by([("emitter_id", "ascending")])
                written = _write(_emitter_path(ctx.paths, b), table,
                                 {"dataset": self.name, "key": task.key, "src": "/iss/emitters/{id}",
                                  "fetched": len(done), "kept": len(keep)})
        return written


# ══ ref_dividends (endpoint broken: plan probes it) ════════════════════════════════════════════════════════════════
DIV_NB = 32


@register
class RefDividends(Dataset):
    name = "ref_dividends"
    lane = "iss"
    description = "dividends per share secid -- /iss/securities/{secid}/dividends (currently answers with the card)"
    probe = "SBER"

    async def plan(self, ctx: Ctx, **_) -> list[Task]:
        doc = await ctx.get("iss", f"/securities/{self.probe}/dividends", {"iss.only": "dividends"})
        if "dividends" not in doc:
            ctx.extra.setdefault("plan_errors", []).append(
                f"ref_dividends: /iss/securities/{self.probe}/dividends has no 'dividends' block (blocks "
                f"{[k for k in doc if not k.startswith('_')]}) -- endpoint still broken, nothing planned")
            return []
        uni = card_universe(ctx.paths)
        buckets = sorted({_bucket(s, DIV_NB) for s, i in uni.items() if i.grp == "shares"})
        return _refresh(ctx, self.name, [self.task(f"b{b:03d}", 0 * P + 2.5e6 + b, bucket=b) for b in buckets])

    async def run(self, ctx: Ctx, task: Task) -> int:
        b = task.p["bucket"]
        secids = sorted(s for s, i in card_universe(ctx.paths).items() if i.grp == "shares" and _bucket(s, DIV_NB) == b)
        parts = []
        for s in secids:
            path = f"/securities/{quote(s, safe='')}/dividends"
            doc = await get_retry_empty(ctx, "iss", path, {"iss.only": "dividends"}, "dividends")
            if "dividends" not in doc:
                raise NotFound(f"{path}: no dividends block (endpoint answers with the card)")
            t = block_table(doc, "dividends")
            if t.num_rows:
                parts.append(_const(t, 0, "req_secid", s, pa.string()))
        table = concat(parts)
        return _write(lake_file(ctx.paths, self.name, name=f"b{b:03d}"), table,
                      {"dataset": self.name, "key": task.key, "src": "/iss/securities/{secid}/dividends"})


# ══ by-date sets: turnovers, market capitalization ═════════════════════════════════════════════════════════════════
def _d(s: str | None) -> dt.date | None:
    return dt.date.fromisoformat(s) if s else None


class _Monthly(Dataset):
    """One task per month; `lo`/`hi` bound the days (hi=None -> yesterday MSK at run time: finished days only, and a
    re-planned open month picks up the new days; a later `hi` is clamped to yesterday -- a future day would be
    recorded as covered and never fetched once it happened). Every file records the days it covers (`from` / `till`
    in its moexdata metadata); plan() requeues the months whose file does not cover
    [max(month start, start), min(month end, end or yesterday)] yet (so a month first collected from a mid-month
    `start` is completed by the next full plan), recent months without a file, and the `recent` newest months
    unconditionally (late corrections). A re-run never loses what the month file had: previous rows whose key
    (`keep_by`) the new answer lacks are kept -- a narrower re-run, or a day that was collected before and is now
    accepted as a source gap, must not delete data from the lake."""
    lane = "iss"
    first = FIRST_DAY
    base = 0.0
    keep_by: tuple[str, ...] = ("tradedate",)

    async def plan(self, ctx: Ctx, start: str | None = None, end: str | None = None, recent: int = 0,
                   **_) -> list[Task]:
        yesterday = today_msk() - dt.timedelta(days=1)
        lo = max(self.first, dt.date.fromisoformat(start)) if start else self.first
        hi = min(dt.date.fromisoformat(end), yesterday) if end else None
        top = hi or yesterday
        tasks = [self.task(f"{y:04d}-{m:02d}", self.base + (2100 - y) * 100 + (13 - m), year=y, month=m,
                           lo=lo.isoformat(), hi=hi.isoformat() if hi else None)
                 for y, m in months(lo, top)]           # newest first
        stale = []
        for i, t in enumerate(tasks):
            month = month_days(t.p["year"], t.p["month"])
            need_lo, need_hi = max(month[0], lo), min(month[-1], top)
            f = self.out(ctx, t.p)
            if i < int(recent):
                stale.append(t)
            elif f.exists():
                meta = read_meta(f)
                till, frm = _d(meta.get("till")), _d(meta.get("from"))   # files without `from`: from the start
                if till is None or till < need_hi or (frm is not None and frm > need_lo):
                    stale.append(t)
            elif month[-1] >= yesterday - dt.timedelta(days=7):
                stale.append(t)
        if stale:
            _refresh(ctx, self.name, stale)            # requeues only keys that already exist
        return tasks

    def days(self, p: dict) -> list[dt.date]:
        yesterday = today_msk() - dt.timedelta(days=1)
        hi = min(dt.date.fromisoformat(p["hi"]), yesterday) if p.get("hi") else yesterday
        return month_days(p["year"], p["month"], dt.date.fromisoformat(p["lo"]), hi)

    def out(self, ctx: Ctx, p: dict) -> Path:
        return lake_file(ctx.paths, self.name, f"year={p['year']}", name=f"{p['year']:04d}-{p['month']:02d}")

    @staticmethod
    def suspect(ctx: Ctx, task: Task, msg: str, found: list[str]) -> None:
        """A completeness check failed: retry (IncompleteData, growing delay) on the first attempts; from attempt
        SUSPECT_TRIES on accept it as a real gap of the source (task note + file metadata) -- a permanent gap must not
        cost the whole month file."""
        if task.attempts < SUSPECT_TRIES:
            raise IncompleteData(f"{msg} (attempt {task.attempts}; accepted as a source gap from attempt "
                                 f"{SUSPECT_TRIES})")
        found.append(msg)
        ctx.extra.setdefault("notes", []).append(msg)

    def check_month(self, ctx: Ctx, task: Task, days: list[dt.date], table: pa.Table, what: str,
                    found: list[str]) -> None:
        """Every calendar month since the start has trading days: a (nearly) whole month without a single row is an
        outage of the source, not a run of holidays."""
        if len(days) >= 20 and not table.num_rows:
            self.suspect(ctx, task, f"{what}: no trading day in {days[0]}..{days[-1]}", found)

    def write_month(self, ctx: Ctx, task: Task, days: list[dt.date], table: pa.Table, meta: dict) -> int:
        """Write the month file: the new rows, plus the previous file's rows whose `keep_by` key the new answer lacks
        (stable-sorted by tradedate). The recorded coverage becomes the union of the old and the new day range when
        they touch; otherwise only the new range is claimed (the kept rows stay, and plan() fills the hole)."""
        f = self.out(ctx, task.p)
        old = _read(f)
        frm, till = (days[0], days[-1]) if days else (None, None)
        kept = 0
        if old is not None and old.num_rows:
            om = read_meta(f)
            new_keys = set(zip(*(table.column(c).to_pylist() for c in self.keep_by))) if table.num_rows else set()
            old_keys = list(zip(*(old.column(c).to_pylist() for c in self.keep_by)))
            mask = [k not in new_keys for k in old_keys]
            if any(mask):
                extra = old.filter(pa.array(mask))
                kept = len({k for k, m in zip(old_keys, mask) if m})
                table = concat([table, extra]) if table.num_rows else extra
                ctx.extra.setdefault("notes", []).append(f"kept {kept} key(s) of the previous file absent from the "
                                                         f"new answer")
            month = month_days(task.p["year"], task.p["month"])
            ofrm = _d(om.get("from")) or max(month[0], self.first)
            otill = _d(om.get("till"))
            if frm is None:
                frm, till = ofrm, otill
            elif otill is not None and ofrm <= till + dt.timedelta(days=1) and frm <= otill + dt.timedelta(days=1):
                frm, till = min(frm, ofrm), max(till, otill)
        if table.num_rows:
            table = table.sort_by([("tradedate", "ascending")])           # stable: source order within a day
        return _write(f, table, {"dataset": self.name, "key": task.key, **meta,
                                 "from": frm.isoformat() if frm else None, "till": till.isoformat() if till else None,
                                 "kept": kept})


@register
class RefTurnovers(_Monthly):
    name = "ref_turnovers"
    description = "exchange / engine / market turnovers (VALTODAY, NUMTRADES) by date since 2012-01-16"
    base = 0 * P + 4e6
    first = TURNOVERS_FIRST
    keep_by = ("tradedate", "level", "engine", "name")

    async def run(self, ctx: Ctx, task: Task) -> int:
        parts, notes, gaps = [], [], []
        days = self.days(task.p)
        # independent calendar: every day with a stock-market capitalization (ref_capitalization runs first, phase 0
        # priority 3e6 < 4e6) must have turnovers. An empty answer on such a day is a lost day, not a holiday
        # (retried; accepted as a source gap from attempt SUSPECT_TRIES on).
        cap_file = lake_file(ctx.paths, "ref_capitalization", f"year={task.p['year']}",
                             name=f"{task.p['year']:04d}-{task.p['month']:02d}")
        cap_days = set(pq.read_table(cap_file, columns=["tradedate"]).column("tradedate").to_pylist()) \
            if cap_file.exists() else set()
        for d in days:
            ds = d.isoformat()
            doc = await get_retry_empty(ctx, "iss", "/turnovers", {"date": ds, "iss.only": "turnovers"}, "turnovers")
            if "turnovers" not in doc:
                raise IncompleteData(f"/iss/turnovers {ds}: no turnovers block")
            t = block_table(doc, "turnovers")
            if not t.num_rows:
                if d in cap_days and d >= TURNOVERS_FIRST:
                    self.suspect(ctx, task, f"/iss/turnovers {ds}: empty, but ref_capitalization has this trading "
                                            f"day", gaps)
                continue                                   # non-trading day (weekend, holiday): empty block
            ex = _rows(doc, "turnovers")
            days_seen = {r["updatetime"][:10] for r in ex if r.get("updatetime")}
            if ds not in days_seen:
                raise IncompleteData(f"/iss/turnovers {ds}: rows of other dates {sorted(days_seen)[:3]}")
            parts.append(self._tag(t, d, "exchange", None))
            for r in ex:
                e = r.get("name")
                if not e or e == "TOTALS" or not ((r.get("numtrades") or 0) > 0 or (r.get("valtoday") or 0) > 0):
                    continue
                path = f"/engines/{e}/turnovers"
                try:
                    de = await get_retry_empty(ctx, "iss", path, {"date": ds, "iss.only": "turnovers"}, "turnovers")
                except (AccessDenied, NotFound) as exc:    # subscriber-only / unknown engine path: permanent
                    notes.append(f"{ds} {e}: {type(exc).__name__}")
                    continue
                te = block_table(de, "turnovers")
                if not te.num_rows:
                    # the exchange row shows activity, so the market breakdown exists (every active engine answered
                    # in the 2012 / 2017 / 2024 probes): an empty answer is a lost engine-day -- retry, then a gap
                    self.suspect(ctx, task, f"{path} {ds}: empty, but /iss/turnovers shows {r.get('numtrades')} "
                                            f"trades of engine {e}", gaps)
                    continue
                seen_e = {x["updatetime"][:10] for x in _rows(de, "turnovers") if x.get("updatetime")}
                if ds not in seen_e:          # a silently ignored date= answers with the current session (§2.4)
                    raise IncompleteData(f"{path} {ds}: rows of other dates {sorted(seen_e)[:3]}")
                tot = [x for x in _rows(de, "turnovers") if x.get("name") == "TOTALS"]
                if tot and tot[0].get("numtrades") != r.get("numtrades"):
                    notes.append(f"{ds} {e}: numtrades {tot[0].get('numtrades')} != {r.get('numtrades')}")
                parts.append(self._tag(te, d, "engine", e))
        table = concat(parts)
        self.check_month(ctx, task, days, table, "/iss/turnovers", gaps)
        if notes:
            ctx.extra["note"] = "; ".join(notes[:5])
        return self.write_month(ctx, task, days, table, {"src": "/iss/turnovers + /iss/engines/{e}/turnovers",
                                                         "notes": notes[:50], "gaps": gaps})

    @staticmethod
    def _tag(t: pa.Table, d: dt.date, level: str, engine: str | None) -> pa.Table:
        t = _const(t, 0, "tradedate", d, pa.date32())
        t = _const(t, 1, "level", level, pa.string())
        return _const(t, 2, "engine", engine, pa.string())


@register
class RefCapitalization(_Monthly):
    name = "ref_capitalization"
    description = "stock market capitalization by date since 2011-12-19"
    base = 0 * P + 3e6

    async def run(self, ctx: Ctx, task: Task) -> int:
        path = "/statistics/engines/stock/capitalization"
        parts, gaps = [], []
        days = self.days(task.p)
        for d in days:
            doc = await ctx.get("iss", path, {"date": d.isoformat(), "iss.only": "capitalization"})
            if "capitalization" not in doc:
                raise IncompleteData(f"{path} {d}: no capitalization block")
            t = block_table(doc, "capitalization")
            got = [x for x in t.column("tradedate").to_pylist() if x is not None] if t.num_rows else []
            if not got:
                continue                                   # non-trading day (weekend, holiday): one row of nulls
            if set(got) != {d}:
                raise IncompleteData(f"{path} {d}: rows for {got}")
            parts.append(t.filter(pc.is_valid(t.column("tradedate"))))
        table = concat(parts)
        self.check_month(ctx, task, days, table, path, gaps)
        if table.num_rows:
            table = table.select(["tradedate"] + [c for c in table.column_names if c != "tradedate"])
        return self.write_month(ctx, task, days, table, {"src": path, "gaps": gaps})
