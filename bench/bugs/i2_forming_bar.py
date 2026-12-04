"""I2: features of the next bar used to decide on the current bar.

Audit origin: forming-bar read (PROTOCOL section 8, I2). The decision at the close of day t is made from the features
of day t+1 (shift(-1)), while the position is still filled at the open of t+1. The bar t+1 has already printed its
close when the signal is supposed to exist.
"""
import pandas as pd


def features_for_forming_bar(features: pd.DataFrame) -> pd.DataFrame:
    aligned = features.shift(-1)
    return aligned
