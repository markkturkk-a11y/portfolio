# feature_lab/tests/test_verdict.py
from feature_lab.verdict import decide, sign_consistency, regime_consistency

THRESH = {"ic_min": 0.02, "sign_consistency_min": 0.66,
          "max_nan_frac": 0.30, "redundancy_max": 0.95, "regime_min": 0.5}

def base(**over):
    m = {"leakage_passed": True, "nan_frac": 0.05, "degenerate": False,
         "ic_mean": 0.05, "fold_ics": [0.04, 0.05, 0.06, 0.05],
         "fdr_passed": True, "redundancy_max": 0.1, "regime_ics": {}}
    m.update(over)
    return m

def test_sign_consistency():
    assert sign_consistency([0.1, 0.2, -0.1]) == 2 / 3
    assert sign_consistency([]) == 0.0

def test_fail_on_leak():
    assert decide(base(leakage_passed=False), THRESH).level == "FAIL"

def test_fail_on_not_significant():
    assert decide(base(fdr_passed=False), THRESH).level == "FAIL"

def test_fail_on_sign_flip():
    assert decide(base(fold_ics=[0.1, -0.1, 0.1, -0.1]), THRESH).level == "FAIL"

def test_warn_on_redundant():
    assert decide(base(redundancy_max=0.97), THRESH).level == "WARN"

def test_pass():
    assert decide(base(), THRESH).level == "PASS"

def test_regime_consistency_concentrated_is_low():
    # one strong same-sign bucket among several -> low fraction
    r = {"by_year": {"2020": 0.05, "2021": 0.001, "2022": -0.001, "2023": 0.0}}
    assert regime_consistency(r, ic_min=0.02) == 0.25

def test_regime_consistency_spread_is_high():
    r = {"by_year": {"2020": 0.05, "2021": 0.06, "2022": 0.04, "2023": 0.05}}
    assert regime_consistency(r, ic_min=0.02) == 1.0

def test_regime_consistency_empty_is_one():
    assert regime_consistency({}, ic_min=0.02) == 1.0
    assert regime_consistency({"by_year": {}}, ic_min=0.02) == 1.0

def test_regime_consistency_no_strong_bucket_is_zero():
    r = {"by_year": {"2020": 0.001, "2021": -0.001}}
    assert regime_consistency(r, ic_min=0.02) == 0.0

def test_warn_on_concentrated_regime():
    # all FAIL conditions pass; IC concentrated in a single strong year -> WARN
    r = {"by_year": {"2020": 0.05, "2021": 0.001, "2022": -0.001, "2023": 0.0}}
    v = decide(base(regime_ics=r), THRESH)
    assert v.level == "WARN"
    assert any("concentrated" in reason for reason in v.reasons)

def test_no_regime_warn_when_regime_data_empty():
    # fast mode passes regime_ics={} -> no regime warn, otherwise-clean -> PASS
    v = decide(base(regime_ics={}), THRESH)
    assert v.level == "PASS"
    assert not any("concentrated" in reason for reason in v.reasons)
