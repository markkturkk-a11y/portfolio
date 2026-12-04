import json, numpy as np, pandas as pd
from feature_lab.contract import Feature
from feature_lab.config import load_config
from feature_lab.check import check_feature
from feature_lab.report import write_run, dataset_manifest

def _df(n=6000):
    rng = np.random.default_rng(0)
    ts = pd.date_range("2024-01-01", periods=n, freq="1h", tz="UTC")
    close = 100 + np.cumsum(rng.normal(0, 0.1, n))
    return pd.DataFrame({"ts": ts, "open": close, "high": close + 0.1,
                         "low": close - 0.1, "close": close, "volume": 1.0,
                         "symbol": "EURUSD"})

def test_write_run_creates_artifacts(tmp_path):
    df = _df()
    feat = Feature("mom4", "continuous", 4, None, lambda d: d["close"].pct_change(4))
    rep = check_feature(feat, df, "full", load_config("full"))
    man = dataset_manifest(df, "EURUSD", "h1")
    write_run(str(tmp_path), rep, load_config("full"), man)
    for f in ["config.yaml", "data_manifest.json", "results.json", "report.md"]:
        assert (tmp_path / f).exists()
    assert (tmp_path / "plots" / "ic_by_fold.png").exists()
    results = json.loads((tmp_path / "results.json").read_text())
    assert results["verdict"] in {"PASS", "WARN", "FAIL"}
    assert "VERDICT" in (tmp_path / "report.md").read_text()

    # results.json round-trips the full structure
    for key in ["name", "kind", "mode", "verdict", "reasons", "ic_primary", "leakage", "per_horizon"]:
        assert key in results, f"results.json missing {key}"
    assert set(results["leakage"]) == {"passed", "n_checked", "n_mismatch", "first_mismatch"}
    assert isinstance(results["reasons"], list)
    # every configured horizon appears (JSON dict keys are strings)
    cfg = load_config("full")
    for h in cfg["horizons"]:
        assert str(h) in results["per_horizon"], f"per_horizon missing horizon {h}"
    # report.md shows the actual verdict level, not just the word 'VERDICT'
    md = (tmp_path / "report.md").read_text()
    assert results["verdict"] in md
    # regime-robustness section is rendered and its plot exists (full mode)
    assert "Regime robustness" in md
    assert (tmp_path / "plots" / "ic_by_regime.png").exists()
    # each per-horizon entry now carries its own verdict
    for h, r in results["per_horizon"].items():
        assert "verdict" in r, f"per_horizon[{h}] missing verdict"
        assert r["verdict"] in {"PASS", "WARN", "FAIL"}

def test_manifest_fields():
    m = dataset_manifest(_df(100), "EURUSD", "h1")
    assert m["rows"] == 100 and m["symbol"] == "EURUSD" and len(m["sha1"]) == 40
