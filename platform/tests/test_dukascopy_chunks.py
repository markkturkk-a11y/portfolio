"""Test the weekly-chunk -> monthly-parquet consolidation logic. No network."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from algotrading_platform.data.dukascopy import (
    _consolidate_month,
    _week_ranges_in_month,
)


def test_week_ranges_split_month():
    m_start = datetime(2025, 1, 1, tzinfo=UTC)
    m_end = datetime(2025, 1, 31, 23, 59, 59, tzinfo=UTC)
    weeks = list(_week_ranges_in_month(m_start, m_end))
    # 31 days / 7 = 5 weekly slices
    assert len(weeks) == 5
    assert weeks[0][0] == m_start
    # last week clamped
    assert weeks[-1][1] == m_end
    # contiguous
    for (_a_s, a_e), (b_s, _b_e) in zip(weeks, weeks[1:], strict=False):
        # next start ~ this end + 1 second
        assert b_s > a_e


def test_consolidate_merges_chunks(tmp_path: Path):
    out_dir = tmp_path / "ticks"
    out_dir.mkdir()
    m_start = datetime(2025, 1, 1, tzinfo=UTC)
    chunk_dir = out_dir / "_chunks" / "2025-01"
    chunk_dir.mkdir(parents=True)

    # write 3 chunks with overlapping rows to test dedup
    for i, day in enumerate([1, 8, 15]):
        df = pd.DataFrame({
            "ts": pd.to_datetime([f"2025-01-{day:02d} 00:00:01", f"2025-01-{day:02d} 00:00:02"], utc=True),
            "bid": [1.08 + i * 0.01, 1.085 + i * 0.01],
            "ask": [1.0801, 1.0851],
            "symbol": ["EURUSD", "EURUSD"],
        })
        df.to_parquet(chunk_dir / f"2025-01-{day:02d}.parquet", index=False)

    fname = out_dir / "2025-01.parquet"
    ok = _consolidate_month(out_dir, m_start, fname, expected_chunks=3)
    assert ok is True
    assert fname.exists()

    merged = pd.read_parquet(fname)
    assert len(merged) == 6  # 3 chunks × 2 rows, no dups
    # chunks dir cleaned up
    assert not chunk_dir.exists()


def test_consolidate_waits_when_chunks_missing(tmp_path: Path):
    """If only 2 of 4 expected chunks are present, do nothing."""
    out_dir = tmp_path / "ticks"
    out_dir.mkdir()
    m_start = datetime(2025, 2, 1, tzinfo=UTC)
    chunk_dir = out_dir / "_chunks" / "2025-02"
    chunk_dir.mkdir(parents=True)

    for day in [1, 8]:
        df = pd.DataFrame({"ts": pd.to_datetime([f"2025-02-{day:02d} 00:00:01"], utc=True),
                           "bid": [1.08], "ask": [1.0801], "symbol": ["EURUSD"]})
        df.to_parquet(chunk_dir / f"2025-02-{day:02d}.parquet", index=False)

    fname = out_dir / "2025-02.parquet"
    ok = _consolidate_month(out_dir, m_start, fname, expected_chunks=4)
    assert ok is False
    assert not fname.exists()
    # chunks left in place for next run
    assert chunk_dir.exists()
    assert len(list(chunk_dir.glob("*.parquet"))) == 2


def test_consolidate_idempotent_when_month_exists(tmp_path: Path):
    out_dir = tmp_path / "ticks"
    out_dir.mkdir()
    m_start = datetime(2025, 3, 1, tzinfo=UTC)
    fname = out_dir / "2025-03.parquet"
    df = pd.DataFrame({"ts": pd.to_datetime(["2025-03-01 00:00:01"], utc=True),
                       "bid": [1.08], "ask": [1.0801], "symbol": ["EURUSD"]})
    df.to_parquet(fname, index=False)
    ok = _consolidate_month(out_dir, m_start, fname, expected_chunks=4)
    assert ok is True
    assert fname.exists()
