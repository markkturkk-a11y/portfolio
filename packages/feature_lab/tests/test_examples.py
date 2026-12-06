import numpy as np, pandas as pd, glob
from pathlib import Path
from feature_lab.contract import load_feature, validate_output
from feature_lab.leakage import leakage_check

def _df(n=500):
    rng = np.random.default_rng(0)
    ts = pd.date_range("2024-01-01", periods=n, freq="1h", tz="UTC")
    close = 100 + np.cumsum(rng.normal(0, 0.1, n))
    return pd.DataFrame({"ts": ts, "open": close, "high": close + 0.2,
                         "low": close - 0.2, "close": close, "volume": 1.0,
                         "symbol": "EURUSD"})

def test_example_and_reference_features_are_causal():
    root = Path(__file__).resolve().parent.parent
    paths = glob.glob(str(root / "features" / "*.py")) + \
            glob.glob(str(root / "reference_features" / "*.py"))
    assert paths
    df = _df()
    for p in paths:
        feat = load_feature(p)
        out = feat.compute(df)
        validate_output(df, out)
        r = leakage_check(feat.compute, df, feat.warmup, 100, seed=0)
        assert r.passed, f"{p} leaks"
