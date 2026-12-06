# feature_lab/feature_lab/check.py
from __future__ import annotations
from dataclasses import dataclass
import numpy as np, pandas as pd
from .contract import Feature, validate_output
from .leakage import LeakageResult, leakage_check
from .target import forward_return
from .ic import information_coefficient
from .validation import fold_ics
from .stats import block_permutation_pvalue
from .robustness import regime_ics
from .redundancy import redundancy
from .verdict import Verdict, decide
from .data import market_of

@dataclass
class FeatureReport:
    name: str
    kind: str
    mode: str
    leakage: LeakageResult
    per_horizon: dict
    verdict: Verdict
    ic_primary: float

def check_feature(feature: Feature, df: pd.DataFrame, mode: str, config: dict,
                  reference: pd.DataFrame | None = None,
                  fdr_passed_by_horizon: dict | None = None) -> FeatureReport:
    seed = feature.seed if feature.seed is not None else 0
    values = feature.compute(df)
    validate_output(df, values)
    leak = leakage_check(feature.compute, df, feature.warmup,
                         config["leak_samples"], seed)
    market = market_of(df["symbol"].iloc[0])
    per_horizon: dict = {}
    horizons = config["horizons"]
    for h in horizons:
        tgt = forward_return(df, h)
        ic_mean = information_coefficient(values, tgt, feature.kind)
        ics = fold_ics(values, tgt, feature.kind, config["folds"],
                       config["embargo"], h)
        pval = block_permutation_pvalue(values, tgt, feature.kind, config["block"],
                                        config["permutation_n"], seed)
        per_horizon[h] = {
            "ic_mean": None if np.isnan(ic_mean) else round(float(ic_mean), 4),
            "fold_ics": [round(x, 4) for x in ics],
            "pvalue": None if np.isnan(pval) else round(float(pval), 4),
            "regime_ics": regime_ics(values, tgt, feature.kind, df["ts"], market)
                          if mode == "full" else {},
            "redundancy": redundancy(values, reference) if mode == "full"
                          else {"max_abs_corr": 0.0, "most_correlated": None},
            "nan_frac": round(float(values.isna().mean()), 4),
        }
    # feature-level (shared across horizons) FAIL signals
    try:
        degenerate = float(np.nanstd(values.to_numpy())) == 0
    except (TypeError, ValueError):
        degenerate = values.nunique(dropna=True) < 2

    # per-horizon verdicts: decide() still operates on ONE horizon's metrics
    for h in horizons:
        ph = per_horizon[h]
        # significance: batch FDR result if provided, else per-feature p<alpha
        if fdr_passed_by_horizon is not None:
            fdr_passed = fdr_passed_by_horizon.get(h, False)
        elif config["permutation_n"] <= 0:
            fdr_passed = True                       # fast tier: not authoritative
        else:
            fdr_passed = (ph["pvalue"] is not None) and ph["pvalue"] < config["alpha"]
        metrics_h = {
            "leakage_passed": leak.passed,
            "nan_frac": ph["nan_frac"],
            "degenerate": degenerate,
            "ic_mean": ph["ic_mean"] if ph["ic_mean"] is not None else 0.0,
            "fold_ics": ph["fold_ics"],
            "fdr_passed": fdr_passed,
            "redundancy_max": ph["redundancy"]["max_abs_corr"],
            "regime_ics": ph["regime_ics"],
        }
        vh = decide(metrics_h, config)
        ph["verdict"] = vh.level
        ph["reasons"] = vh.reasons

    # overall verdict: best across horizons, precedence PASS > WARN > FAIL
    levels = {h: per_horizon[h]["verdict"] for h in horizons}
    if "PASS" in levels.values():
        overall_level = "PASS"
    elif "WARN" in levels.values():
        overall_level = "WARN"
    else:
        overall_level = "FAIL"
    driving = [h for h in horizons if levels[h] == overall_level]
    overall_reasons = [f"{overall_level} at horizon(s) {driving}"]
    detail: list[str] = []
    for h in driving:
        detail.extend(per_horizon[h]["reasons"])
    overall_reasons += list(dict.fromkeys(detail))  # de-duplicate, keep order

    primary = horizons[0]
    ic_primary = per_horizon[primary]["ic_mean"]
    ic_primary = 0.0 if ic_primary is None else ic_primary
    return FeatureReport(feature.name, feature.kind, mode, leak, per_horizon,
                         Verdict(overall_level, overall_reasons), ic_primary)
