# feature_lab/tests/test_check.py
import numpy as np, pandas as pd
from feature_lab.contract import Feature
from feature_lab.config import load_config
from feature_lab.check import check_feature

def _signal_feature():
    # feature at t correlated with fwd return -> causal (uses only close up to t)
    def compute(df):
        return df["close"].pct_change(4)
    return Feature("mom4", "continuous", warmup=4, seed=None, compute=compute)

def _trending_df(n=6000):
    rng = np.random.default_rng(0)
    ts = pd.date_range("2024-01-01", periods=n, freq="1h", tz="UTC")
    close = 100 + np.cumsum(rng.normal(0.0, 0.1, n))
    return pd.DataFrame({"ts": ts, "open": close, "high": close + 0.1,
                         "low": close - 0.1, "close": close, "volume": 1.0,
                         "symbol": "EURUSD"})

def test_fast_runs_and_reports(ohlcv):
    rep = check_feature(_signal_feature(), _trending_df(), "fast", load_config("fast"))
    assert rep.mode == "fast"
    assert rep.leakage.passed
    assert 4 in rep.per_horizon
    assert rep.verdict.level in {"PASS", "WARN", "FAIL"}

def test_leaky_feature_fails():
    def compute(df):
        return df["close"].rolling(5, center=True).mean()   # future data
    feat = Feature("bad", "continuous", warmup=5, seed=None, compute=compute)
    rep = check_feature(feat, _trending_df(), "full", load_config("full"))
    assert rep.verdict.level == "FAIL"
    assert not rep.leakage.passed

def test_full_mode_per_horizon_and_overall_verdicts():
    cfg = load_config("full")
    rep = check_feature(_signal_feature(), _trending_df(), "full", cfg)
    for h in cfg["horizons"]:
        assert h in rep.per_horizon, f"missing horizon {h}"
        assert rep.per_horizon[h]["verdict"] in {"PASS", "WARN", "FAIL"}
        assert isinstance(rep.per_horizon[h]["reasons"], list)
    assert rep.verdict.level in {"PASS", "WARN", "FAIL"}
    # overall level obeys PASS > WARN > FAIL precedence over per-horizon levels
    levels = {rep.per_horizon[h]["verdict"] for h in cfg["horizons"]}
    expected = "PASS" if "PASS" in levels else ("WARN" if "WARN" in levels else "FAIL")
    assert rep.verdict.level == expected

def test_categorical_string_feature_runs_end_to_end():
    df = _trending_df()
    def compute(d):
        h = d["ts"].dt.hour
        return pd.Series(np.where(h < 12, "am", "pm"), index=d.index)
    feat = Feature("ampm", "categorical", warmup=0, seed=0, compute=compute)
    rep = check_feature(feat, df, "fast", load_config("fast"))
    assert rep.verdict.level in {"PASS", "WARN", "FAIL"}
