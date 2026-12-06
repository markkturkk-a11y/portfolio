"""ISS JSON blocks -> typed Arrow tables.

Every ISS block is {"columns": [...], "data": [[...], ...], "metadata": {col: {"type": ...}}} (iss.meta=on).
Types seen: string, date, datetime, time, double, int32, int64. Mapping (lossless, stable across files):
    string -> string            date -> date32 (invalid/zero dates -> null)
    datetime -> timestamp[ms]   (naive Moscow time, as ISS sends it)
    time -> string              (kept verbatim: 'HH:MM:SS' or 'HH:MM:SS.mmm')
    double -> float64           int32/int64 -> int64 (FORTS TRADENO > 2^53: never through float)
Column names are lower-cased in the lake (ISS mixes cases between endpoint families).
Without metadata, types are inferred per column from the values.
"""
from __future__ import annotations

import datetime as dt

import pyarrow as pa
import pyarrow.compute as pc

_BAD_DATES = {"0000-00-00", "", None}


def _dates(values: list) -> pa.Array:
    out = []
    for v in values:
        if v in _BAD_DATES:
            out.append(None)
            continue
        try:
            out.append(dt.date.fromisoformat(v[:10]))
        except (TypeError, ValueError):
            out.append(None)
    return pa.array(out, type=pa.date32())


def _datetimes(values: list) -> pa.Array:
    s = pa.array([None if (v is None or str(v).startswith("0000")) else str(v) for v in values], type=pa.string())
    try:
        return pc.cast(s, pa.timestamp("ms"))
    except (pa.ArrowInvalid, pa.ArrowNotImplementedError):
        out = []
        for v in s.to_pylist():
            try:
                out.append(None if v is None else dt.datetime.fromisoformat(v))
            except ValueError:
                out.append(None)
        return pa.array(out, type=pa.timestamp("ms"))


def _numbers(values: list, typ: pa.DataType) -> pa.Array:
    # For int columns, check for fractional values before letting pyarrow truncate them silently
    if typ in (pa.int32(), pa.int64()):
        out = []
        has_error = False
        for v in values:
            if v is None or v == "":
                out.append(None)
            else:
                try:
                    num = float(v)
                    if num == int(num):
                        out.append(int(num))
                    else:
                        out.append(None)  # fractional value in int column: don't truncate
                except (TypeError, ValueError):
                    out.append(None)
                    has_error = True
        if has_error or any(x is None for x in out):
            return pa.array(out, type=typ)
    try:
        return pa.array(values, type=typ)
    except (pa.ArrowInvalid, pa.ArrowTypeError, OverflowError):
        # stray strings / decimals in a numeric column: coerce value by value
        out = []
        for v in values:
            try:
                if v is None or v == "":
                    out.append(None)
                elif typ == pa.float64():
                    out.append(float(v))
                else:  # int column (redundant, but kept for safety)
                    num = float(v)
                    if num == int(num):
                        out.append(int(num))
                    else:
                        out.append(None)
            except (TypeError, ValueError):
                out.append(None)
        return pa.array(out, type=typ)


def _strings(values: list) -> pa.Array:
    return pa.array([None if v is None else str(v) for v in values], type=pa.string())


def _infer(values: list) -> pa.Array:
    sample = [v for v in values if v is not None]
    if sample and all(isinstance(v, bool) for v in sample):
        return pa.array(values, type=pa.bool_())
    if sample and all(isinstance(v, int) and not isinstance(v, bool) for v in sample):
        return _numbers(values, pa.int64())
    if sample and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in sample):
        return _numbers(values, pa.float64())
    return _strings(values)


CONVERT = {
    "string": _strings,
    "date": _dates,
    "datetime": _datetimes,
    "time": _strings,
    "double": lambda v: _numbers(v, pa.float64()),
    "int32": lambda v: _numbers(v, pa.int64()),
    "int64": lambda v: _numbers(v, pa.int64()),
}


def arrow_type(iss_type: str | None) -> pa.DataType:
    return {"string": pa.string(), "date": pa.date32(), "datetime": pa.timestamp("ms"), "time": pa.string(),
            "double": pa.float64(), "int32": pa.int64(), "int64": pa.int64()}.get(iss_type or "", pa.string())


def block_table(doc: dict, name: str, lower: bool = True) -> pa.Table:
    """Arrow table of block `name` of an ISS document (empty table if the block is empty/missing)."""
    b = doc.get(name)
    if not isinstance(b, dict):
        return pa.table({})
    cols = b.get("columns", [])
    data = b.get("data", [])
    meta = b.get("metadata") or {}
    arrays = []
    for i, c in enumerate(cols):
        values = [row[i] for row in data]
        conv = CONVERT.get((meta.get(c) or {}).get("type"))
        arrays.append(conv(values) if conv else _infer(values))
    names = [c.lower() for c in cols] if lower else list(cols)
    return pa.table(arrays, names=names) if cols else pa.table({})


def cursor(doc: dict, name: str) -> dict | None:
    """The `<name>.cursor` block as a dict (INDEX, TOTAL, PAGESIZE, ...), or None."""
    b = doc.get(f"{name}.cursor")
    if not isinstance(b, dict) or not b.get("data"):
        return None
    return {c.upper(): v for c, v in zip(b["columns"], b["data"][0])}


def rows(doc: dict, name: str) -> list[dict]:
    b = doc.get(name)
    if not isinstance(b, dict):
        return []
    return [dict(zip(b["columns"], r)) for r in b.get("data", [])]


def concat(tables: list[pa.Table]) -> pa.Table:
    """Concatenate page tables; columns missing in some pages become null; types unified (promote)."""
    tables = [t for t in tables if t.num_columns]
    if not tables:
        return pa.table({})
    if len(tables) == 1:
        return tables[0]
    return pa.concat_tables(tables, promote_options="permissive")
