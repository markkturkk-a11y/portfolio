"""I1: dropna().reset_index() followed by a positional join of features to targets.

Audit origin: CatBoost EURUSD (ALGOTRADING_NEW). The feature frame was cleaned with dropna() and its index was reset,
then the targets were attached by position. The warm-up rows that dropna() removed were never removed from the
targets, so target row k received the features of raw row k + D, where D is the number of dropped rows. The features
come from later bars than the label they are paired with.
"""
import pandas as pd


def join_features_to_targets(features: pd.DataFrame, target: pd.Series) -> pd.DataFrame:
    X = features.dropna().reset_index(drop=True)
    y = target.reset_index(drop=True).rename("target")
    joined = pd.concat([X, y], axis=1)
    return joined
