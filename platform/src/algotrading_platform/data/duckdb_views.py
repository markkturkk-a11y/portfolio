"""DuckDB views over raw parquet for ad-hoc SQL.

Usage::

    from algotrading_platform.data.duckdb_views import open_views
    con = open_views(catalog)
    con.execute("SELECT date_trunc('day', ts) d, count(*) FROM ticks_eurusd GROUP BY 1").df()
"""

from __future__ import annotations

import duckdb

from algotrading_platform.data.catalog import CatalogManager


def open_views(catalog: CatalogManager, *, symbols: list[str] | None = None) -> duckdb.DuckDBPyConnection:
    """Return a DuckDB connection with one view per symbol (``ticks_<symbol>``)."""
    con = duckdb.connect(database=":memory:")
    if symbols is None:
        symbols = [p.name for p in catalog.raw_dir.iterdir() if p.is_dir()]
    for sym in symbols:
        files = catalog.list_raw_ticks(sym)
        if not files:
            continue
        view_name = f"ticks_{sym.lower()}"
        glob = str(catalog.raw_ticks_dir(sym) / "*.parquet")
        con.execute(f"CREATE VIEW {view_name} AS SELECT * FROM read_parquet('{glob}')")
    return con
