"""I7: the hold-out used for selection.

Audit origin: hold-out used for selection (XGB "+1337%", ALGOTRADING_NEW; PROTOCOL section 8, I7; skill section 5).
Among all variants, the one with the best Sharpe on the test years is chosen and then reported as out-of-sample.
"""
import pandas as pd


def pick_best_on_test(variant_sharpes: pd.Series) -> str:
    test_sharpe = variant_sharpes.dropna()
    best = test_sharpe.idxmax()
    return best
