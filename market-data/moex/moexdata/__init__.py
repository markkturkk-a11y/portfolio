"""moexdata: collect and store MOEX ISS / AlgoPack market data (Parquet + DuckDB).

Layout (MOEX_DATA_ROOT, default D:\\moex_data):
    lake/<dataset>/...      Parquet, one file per completed task (idempotent, resumable)
    raw/<source>/...        raw payloads where kept (archives, reference snapshots)
    state/tasks.sqlite      task queue + watermarks (shared by all collector processes)
    catalog/moex.duckdb     DuckDB views over the lake
    logs/
See moex_data/docs (ASSET_UNIVERSE, ISS_API, BACKFILL_PLAN, DECISIONS).
"""
__version__ = "0.1.0"
