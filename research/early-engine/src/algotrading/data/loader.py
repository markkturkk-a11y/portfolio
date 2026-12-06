from __future__ import annotations

import pandas as pd
from pathlib import Path


def load_csv(file_path: str | Path) -> pd.DataFrame:
    """Load OHLC CSV, parse dates, lowercase columns, strip timezone."""
    df = pd.read_csv(file_path, parse_dates=["Date"], index_col="Date")
    df.columns = [c.lower() for c in df.columns]
    if df.index.tz is not None:
        df.index = df.index.tz_localize(None)
    return df


def load_asset_data(base_path: str | Path, timeframes: dict[str, str]) -> dict[str, pd.DataFrame]:
    """Load all timeframes for a single asset.

    Args:
        base_path: directory containing CSV files.
        timeframes: mapping of timeframe label to filename, e.g. {"h1": "EURUSD_H1.csv"}.

    Returns:
        dict mapping timeframe label to DataFrame.
    """
    base = Path(base_path)
    result: dict[str, pd.DataFrame] = {}
    for tf_label, filename in timeframes.items():
        path = base / filename
        if not path.exists():
            raise FileNotFoundError(f"Data file not found: {path}")
        result[tf_label] = load_csv(path)
    return result
