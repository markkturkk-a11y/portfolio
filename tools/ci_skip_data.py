"""Pytest plugin for CI: skip bench tests that need data which is not in the repository.

Load with:  PYTHONPATH=tools python -m pytest -p ci_skip_data bench/tests

Why: bench/tests/fixtures/dev_xauusd_D1.parquet is broker data and is gitignored, so it does not exist on
GitHub Actions. Since F3 (bench/post/PREREG_followups_2026-11-30.md) conftest.dev_gold falls back to the committed
synthetic fixture bench/tests/fixtures/synthetic_d1.csv, so these tests are skipped only if neither file exists.
"""
from pathlib import Path

import pytest

_FIX = Path(__file__).resolve().parents[1] / "bench" / "tests" / "fixtures"

# Fixtures that read the gitignored development parquet (directly or through another fixture).
DATA_FIXTURES = {"dev_gold", "fl_gold"}


def pytest_collection_modifyitems(config, items):
    if (_FIX / "dev_xauusd_D1.parquet").exists() or (_FIX / "synthetic_d1.csv").exists():
        return
    skipped = 0
    for item in items:
        if DATA_FIXTURES & set(item.fixturenames):
            reason = "needs bench/tests/fixtures/dev_xauusd_D1.parquet or synthetic_d1.csv; neither is present"
        else:
            continue
        item.add_marker(pytest.mark.skip(reason=reason))
        skipped += 1
    if skipped:
        print(f"\nci_skip_data: skipped {skipped} data-dependent test(s)")
