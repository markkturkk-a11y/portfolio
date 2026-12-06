import numpy as np, pandas as pd, textwrap
from pathlib import Path
from feature_lab.data import resample_m1_to_h1
from feature_lab.cli import run_check
from feature_lab.config import load_config

def _seed_data(root: Path):
    rng = np.random.default_rng(0)
    n_h1 = 6000
    n = 60 * n_h1
    ts = pd.date_range("2024-01-01", periods=n, freq="1min", tz="UTC")
    # A slow, autocorrelated drift regime (one value per H1 bar) layered
    # under fine-grained per-minute noise, so that recent momentum is a
    # genuine, causal predictor of near-future returns (real momentum,
    # not a spurious artifact of resampling): drift_t = phi*drift_{t-1} + eta_t.
    phi, eta_std = 0.95, 0.05
    drift_h1 = np.zeros(n_h1)
    shocks = rng.normal(0, eta_std, n_h1)
    for i in range(1, n_h1):
        drift_h1[i] = phi * drift_h1[i - 1] + shocks[i]
    drift_m1 = np.repeat(drift_h1, 60) / 60.0
    increments = drift_m1 + rng.normal(0, 0.02, n)
    # Build close GEOMETRICALLY (interpreting the increments as log-returns)
    # rather than additively: real prices are strictly positive, and an
    # additive random walk over ~360k minutes can drift negative, which
    # makes forward_return's np.log(close) emit RuntimeWarnings. The AR(1)
    # drift structure (and thus the mom4 momentum edge) is preserved exactly
    # up to a monotonic rescaling, since Spearman-based IC/permutation tests
    # only depend on ranks -- the 0.001 multiplier just keeps the simulated
    # price path in a realistic range around 100 over the ~360k-minute span.
    close = 100.0 * np.exp(np.cumsum(increments * 0.001))
    m1 = pd.DataFrame({"ts": ts, "open": close, "high": close + 0.1,
                       "low": close - 0.1, "close": close, "volume": 1.0,
                       "symbol": "EURUSD"})
    d = root / "h1" / "EURUSD"; d.mkdir(parents=True)
    resample_m1_to_h1(m1).to_parquet(d / "2024.parquet", index=False)

def test_run_check_fast(tmp_path):
    _seed_data(tmp_path)
    feat = tmp_path / "mom.py"
    feat.write_text(textwrap.dedent('''
        META = {"name": "mom4", "kind": "continuous", "warmup": 4, "seed": 0}
        def compute(df):
            return df["close"].pct_change(4)
    '''))
    reps = run_check("fast", [str(feat)], "EURUSD", "h1", data_dir=str(tmp_path))
    assert len(reps) == 1 and reps[0].mode == "fast"

def test_run_check_full_writes_runs(tmp_path):
    _seed_data(tmp_path)
    feat = tmp_path / "mom.py"
    feat.write_text(textwrap.dedent('''
        META = {"name": "mom4", "kind": "continuous", "warmup": 4, "seed": 0}
        def compute(df):
            return df["close"].pct_change(4)
    '''))
    runs = tmp_path / "runs"
    reps = run_check("full", [str(feat)], "EURUSD", "h1",
                     data_dir=str(tmp_path), runs_dir=str(runs))
    assert reps[0].verdict.level in {"PASS", "WARN", "FAIL"}
    assert any(runs.glob("*/results.json"))

def test_run_check_full_multi_feature_fdr(tmp_path):
    _seed_data(tmp_path)
    # Feature A: a real, causal signal (strong forward-return correlation on the seeded trend)
    fa = tmp_path / "mom.py"
    fa.write_text(textwrap.dedent('''
        META = {"name": "mom4", "kind": "continuous", "warmup": 4, "seed": 0}
        def compute(df):
            return df["close"].pct_change(4)
    '''))
    # Feature B: a causal but non-degenerate weak feature (bar range), unlikely to be significant
    fb = tmp_path / "rng.py"
    fb.write_text(textwrap.dedent('''
        META = {"name": "bar_range", "kind": "continuous", "warmup": 1, "seed": 0}
        def compute(df):
            return (df["high"] - df["low"])
    '''))
    runs = tmp_path / "runs"
    reps = run_check("full", [str(fa), str(fb)], "EURUSD", "h1",
                     data_dir=str(tmp_path), runs_dir=str(runs))
    # both features ran, each mapped to its own name (reshape didn't drop/swap)
    assert len(reps) == 2
    assert {r.name for r in reps} == {"mom4", "bar_range"}
    # each produced a run folder
    assert any(runs.glob("mom4_*/results.json"))
    assert any(runs.glob("bar_range_*/results.json"))
    # the strong signal must have received ITS OWN significant flag (a swap would FAIL it)
    a = next(r for r in reps if r.name == "mom4")
    assert a.verdict.level in {"PASS", "WARN"}

def test_run_check_full_flags_redundant_feature(tmp_path):
    _seed_data(tmp_path)
    # reference set: a 4-bar momentum reference
    refdir = tmp_path / "refs"; refdir.mkdir()
    (refdir / "mom_ref.py").write_text(textwrap.dedent('''
        META = {"name": "mom_ref", "kind": "continuous", "warmup": 4, "seed": 0}
        def compute(df):
            return df["close"].pct_change(4)
    '''))
    # submitted feature: essentially the same signal (should be significant AND redundant)
    feat = tmp_path / "mom.py"
    feat.write_text(textwrap.dedent('''
        META = {"name": "mom4", "kind": "continuous", "warmup": 4, "seed": 0}
        def compute(df):
            return df["close"].pct_change(4)
    '''))
    reps = run_check("full", [str(feat)], "EURUSD", "h1",
                     data_dir=str(tmp_path), runs_dir=str(tmp_path / "runs"),
                     reference_dir=str(refdir))
    assert len(reps) == 1
    rep = reps[0]
    # redundancy is recorded in per_horizon and the verdict reasons mention it
    prim = load_config("full")["horizons"][0]
    assert rep.per_horizon[prim]["redundancy"]["max_abs_corr"] > 0.9
    assert any("redundant" in r.lower() for r in rep.verdict.reasons)


def test_demo_runs_on_bundled_data_and_flags_the_planted_leak(capsys):
    from feature_lab.cli import main
    assert main(["demo"]) == 0
    out = capsys.readouterr().out
    lines = {l.split()[0]: l for l in out.splitlines() if l and not l.startswith("demo:")}
    assert "leak:ok" in lines["dist_from_ema20"]
    assert "leak:LEAK" in lines["leaky_next_return"]


def test_missing_data_gives_one_line_error_not_traceback(tmp_path, capsys):
    from feature_lab.cli import main
    feat = tmp_path / "mom.py"
    feat.write_text('META = {"name": "m", "kind": "continuous", "warmup": 4, "seed": 0}\n'
                    'def compute(df):\n    return df["close"].pct_change(4)\n')
    rc = main(["fast", str(feat), "--symbol", "NOPE", "--data-root", str(tmp_path)])
    err = capsys.readouterr().err.strip().splitlines()
    assert rc == 2
    assert len(err) == 1 and err[0].startswith("featurecheck: error: no parquet for h1/NOPE")


def test_data_root_flag_is_used(tmp_path, capsys):
    from feature_lab.cli import main
    _seed_data(tmp_path)
    feat = tmp_path / "mom.py"
    feat.write_text('META = {"name": "mom4", "kind": "continuous", "warmup": 4, "seed": 0}\n'
                    'def compute(df):\n    return df["close"].pct_change(4)\n')
    assert main(["fast", str(feat), "--symbol", "EURUSD", "--data-root", str(tmp_path)]) == 0
    assert "mom4" in capsys.readouterr().out


def test_missing_feature_file_and_missing_symbol(tmp_path, capsys):
    import pytest
    from feature_lab.cli import main
    assert main(["fast", str(tmp_path / "none.py"), "--symbol", "X"]) == 2
    assert "no feature file matches" in capsys.readouterr().err
    with pytest.raises(SystemExit) as e:
        main(["fast", str(tmp_path / "none.py")])
    assert e.value.code == 2
