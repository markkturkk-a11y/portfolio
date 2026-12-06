import pytest
from feature_lab.config import load_config

def test_fast_profile_overrides_horizons():
    c = load_config("fast")
    assert c["horizons"] == [4]
    assert c["folds"] == 3
    assert c["permutation_n"] == 0
    assert c["alpha"] == 0.05          # inherited from shared

def test_full_profile():
    c = load_config("full")
    assert c["horizons"] == [1, 4, 24]
    assert c["folds"] == 8
    assert c["permutation_n"] == 500

def test_bad_mode():
    with pytest.raises(ValueError):
        load_config("medium")
