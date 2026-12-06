# feature_lab/feature_lab/verdict.py
from __future__ import annotations
from dataclasses import dataclass

@dataclass
class Verdict:
    level: str
    reasons: list[str]

def sign_consistency(fold_ics: list[float]) -> float:
    if not fold_ics:
        return 0.0
    pos = sum(1 for x in fold_ics if x > 0)
    neg = sum(1 for x in fold_ics if x < 0)
    return max(pos, neg) / len(fold_ics)

def regime_consistency(regime_ics: dict, ic_min: float) -> float:
    """Fraction of by_year regime buckets whose IC is strong (|ic|>=ic_min) AND shares the
    majority sign. 1.0 if not assessable (no regime data); 0.0 if no strong bucket."""
    vals = [v for v in regime_ics.get("by_year", {}).values() if v is not None]
    if not vals:
        return 1.0
    strong = [v for v in vals if abs(v) >= ic_min]
    if not strong:
        return 0.0
    pos = sum(1 for v in strong if v > 0)
    neg = sum(1 for v in strong if v < 0)
    return max(pos, neg) / len(vals)

def decide(metrics: dict, thresholds: dict) -> Verdict:
    reasons: list[str] = []
    # --- hard FAIL conditions ---
    if not metrics["leakage_passed"]:
        return Verdict("FAIL", ["leakage proof failed (feature uses future data)"])
    if metrics["degenerate"] or metrics["nan_frac"] > thresholds["max_nan_frac"]:
        return Verdict("FAIL", [f"degenerate or too many NaN ({metrics['nan_frac']:.2f})"])
    if not metrics["fdr_passed"]:
        return Verdict("FAIL", ["IC not significant after FDR"])
    sc = sign_consistency(metrics["fold_ics"])
    if sc < thresholds["sign_consistency_min"]:
        return Verdict("FAIL", [f"IC sign not consistent across folds ({sc:.2f})"])
    # --- WARN conditions ---
    if metrics["redundancy_max"] >= thresholds["redundancy_max"]:
        reasons.append(f"redundant with reference set (|corr|={metrics['redundancy_max']:.2f})")
    if abs(metrics["ic_mean"]) < thresholds["ic_min"]:
        reasons.append(f"IC significant but small (|mean|={abs(metrics['ic_mean']):.3f})")
    rc = regime_consistency(metrics.get("regime_ics") or {}, thresholds["ic_min"])
    if (metrics.get("regime_ics")) and rc < thresholds["regime_min"]:
        reasons.append(f"IC concentrated in few regimes (consistency {rc:.2f})")
    return Verdict("WARN" if reasons else "PASS", reasons)
