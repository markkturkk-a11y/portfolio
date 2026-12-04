"""Walk-forward splits (PROTOCOL.md section 3): expanding window, refit each January, embargo between the end of the
last training LABEL and the first test day."""
from __future__ import annotations

import numpy as np
import pandas as pd


def yearly_splits(dates, first_test_year: int, embargo: int = 20, max_h: int = 20):
    """Yield (year, train_idx, test_idx) as integer row positions.

    A training row j has a label that reads rows up to j + max_h. Train rows satisfy
    j + max_h + embargo < first test row, i.e. j <= test_start − 1 − embargo − max_h."""
    years = pd.DatetimeIndex(dates).year.to_numpy()
    out = []
    for y in range(first_test_year, int(years.max()) + 1):
        test = np.flatnonzero(years == y)
        if not len(test):
            continue
        last_train = test[0] - 1 - embargo - max_h
        if last_train < 0:
            continue
        out.append((y, np.arange(0, last_train + 1), test))
    return out
